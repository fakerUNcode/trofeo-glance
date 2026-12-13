"""Cross-platform GitHub Releases self-updater for Trofeo Glance."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.request import Request, urlopen
import zipfile

from . import __version__
from .config import ConfigManager, get_app_data_dir

log = logging.getLogger(__name__)

GITHUB_REPO = "fakerUNcode/trofeo-glance"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def parse_version(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    a = list(parse_version(latest))
    b = list(parse_version(current))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def _ssl_context() -> Optional[ssl.SSLContext]:
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def _http_get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    req = Request(
        url,
        headers={
            "User-Agent": f"TrofeoGlance/{__version__}",
            "Accept": "application/vnd.github+json",
        },
    )
    ctx = _ssl_context()
    try:
        with urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        if sys.platform in ("darwin", "linux") or os.name != "nt":
            try:
                curl_bin = "/usr/bin/curl" if os.path.exists("/usr/bin/curl") else "curl"
                out = subprocess.check_output(
                    [
                        curl_bin,
                        "-sSL",
                        "--max-time",
                        str(max(2, int(round(timeout)))),
                        "-H",
                        f"User-Agent: TrofeoGlance/{__version__}",
                        "-H",
                        "Accept: application/vnd.github+json",
                        url,
                    ],
                    text=True,
                    timeout=timeout + 2.0,
                )
                return json.loads(out)
            except Exception:
                pass
        raise exc


def select_platform_asset(assets: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Pick matching win64 or macos-arm64 release zip asset."""
    if not isinstance(assets, list):
        return None
    suffix = "macos-arm64.zip" if sys.platform == "darwin" else "win64.zip"
    for a in assets:
        if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(suffix):
            return a
    for a in assets:
        if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".zip"):
            return a
    return None


class UpdateService:
    """Checks GitHub Releases, remembers ignored versions, and performs one-click install."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        on_request_shutdown: Optional[Callable[[], None]] = None,
        check_interval_s: float = 21600.0,
    ) -> None:
        self._cfg = config_mgr
        self._on_shutdown = on_request_shutdown
        self._interval = check_interval_s
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._install_thread: Optional[threading.Thread] = None

        self._state: dict[str, Any] = {
            "current_version": __version__,
            "latest_version": __version__,
            "has_update": False,
            "should_prompt": False,
            "ignored_version": config_mgr.get().ignored_update_version,
            "release_name": "",
            "release_notes": "",
            "release_url": f"https://github.com/{GITHUB_REPO}/releases",
            "asset_name": "",
            "asset_url": "",
            "asset_size": 0,
            "status": "idle",  # idle | checking | available | downloading | installing | ready | error
            "status_text": "已是最新版本",
            "progress_pct": 0,
            "last_checked_ts": 0.0,
            "error": "",
            "is_frozen": bool(getattr(sys, "frozen", False)),
        }

    def start(self) -> None:
        self._stop.clear()
        if not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run_loop, name="auto-updater", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run_loop(self) -> None:
        if self._stop.wait(12.0):
            return
        while not self._stop.is_set():
            try:
                if self._cfg.get().auto_check_updates:
                    self.check_now(manual=False)
            except Exception as exc:
                log.debug("Auto update check error: %s", exc)
            self._stop.wait(self._interval)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            out = dict(self._state)
            ignored = self._cfg.get().ignored_update_version
            out["ignored_version"] = ignored
            out["should_prompt"] = bool(
                out["has_update"]
                and out["latest_version"]
                and out["latest_version"] != ignored
                and out["status"] in ("available", "downloading", "installing", "ready", "error")
            )
            return out

    def check_now(self, manual: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] in ("downloading", "installing"):
                return self.get_status()
            self._state["status"] = "checking"
            self._state["status_text"] = "正在检查 GitHub 最新版本…"
            self._state["error"] = ""

        try:
            rel = _http_get_json(LATEST_RELEASE_API, timeout=8.0)
            tag = str(rel.get("tag_name") or "").strip()
            latest = tag.lstrip("vV") or __version__
            newer = is_newer_version(latest, __version__)
            asset = select_platform_asset(rel.get("assets") or [])
            ignored = self._cfg.get().ignored_update_version
            with self._lock:
                self._state.update(
                    {
                        "latest_version": latest,
                        "has_update": newer,
                        "release_name": str(rel.get("name") or f"Trofeo Glance v{latest}"),
                        "release_notes": str(rel.get("body") or "")[:1200],
                        "release_url": str(rel.get("html_url") or self._state["release_url"]),
                        "asset_name": str(asset.get("name") or "") if asset else "",
                        "asset_url": str(asset.get("browser_download_url") or "") if asset else "",
                        "asset_size": int(asset.get("size") or 0) if asset else 0,
                        "status": "available" if newer else "idle",
                        "status_text": (
                            f"发现新版本 v{latest}"
                            if newer
                            else f"当前已是最新版本 v{__version__}"
                        ),
                        "last_checked_ts": time.time(),
                        "ignored_version": ignored,
                        "error": "",
                    }
                )
        except Exception as exc:
            with self._lock:
                self._state["status"] = "error" if manual else "idle"
                self._state["error"] = str(exc)
                self._state["status_text"] = f"检查更新失败: {exc}" if manual else self._state["status_text"]
        return self.get_status()

    def ignore_version(self, version: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            ver = str(version or self._state.get("latest_version") or "").lstrip("vV").strip()
        if ver:
            self._cfg.update({"ignored_update_version": ver})
        return self.get_status()

    def start_install(self) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] in ("downloading", "installing"):
                return self.get_status()
            if not self._state.get("asset_url"):
                self.check_now(manual=True)
            if not self._state.get("asset_url"):
                self._state["status"] = "error"
                self._state["error"] = "未找到适配当前系统的安装包"
                self._state["status_text"] = "未找到适配当前系统的安装包"
                return self.get_status()
            self._state["status"] = "downloading"
            self._state["progress_pct"] = 0
            self._state["error"] = ""
            self._state["status_text"] = f"正在下载 {self._state['asset_name']}..."

        self._install_thread = threading.Thread(target=self._install_worker, name="update-installer", daemon=True)
        self._install_thread.start()
        return self.get_status()

    def _download_with_fallback(self, url: str, dest: Path) -> None:
        candidates = [url, f"https://ghfast.top/{url}", f"https://mirror.ghproxy.com/{url}"]
        ctx = _ssl_context()
        last_exc: Optional[Exception] = None
        for idx, cand in enumerate(candidates):
            try:
                req = Request(cand, headers={"User-Agent": f"TrofeoGlance/{__version__}"})
                with urlopen(req, timeout=20.0, context=ctx) as resp:
                    total = int(resp.headers.get("Content-Length") or self._state.get("asset_size") or 0)
                    done = 0
                    with open(dest, "wb") as fp:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            fp.write(chunk)
                            done += len(chunk)
                            if total > 0:
                                pct = max(1, min(95, int(done * 95 / total)))
                                with self._lock:
                                    self._state["progress_pct"] = pct
                return
            except Exception as exc:
                last_exc = exc
                if sys.platform in ("darwin", "linux") and idx == 0:
                    try:
                        curl_bin = "/usr/bin/curl" if os.path.exists("/usr/bin/curl") else "curl"
                        subprocess.check_call([curl_bin, "-sSL", "-o", str(dest), cand], timeout=180)
                        if dest.exists() and dest.stat().st_size > 100_000:
                            return
                    except Exception as c_exc:
                        last_exc = c_exc
        if last_exc:
            raise last_exc

    def _install_worker(self) -> None:
        with self._lock:
            url = str(self._state.get("asset_url") or "")
            name = str(self._state.get("asset_name") or "update.zip")
            latest = str(self._state.get("latest_version") or "new")

        upd_dir = get_app_data_dir() / "updates"
        upd_dir.mkdir(parents=True, exist_ok=True)
        zip_path = upd_dir / name
        stage_dir = upd_dir / f"stage_{latest}"

        try:
            self._download_with_fallback(url, zip_path)
            with self._lock:
                self._state["status"] = "installing"
                self._state["progress_pct"] = 96
                self._state["status_text"] = "正在解压校验安装包…"

            if stage_dir.exists():
                import shutil

                shutil.rmtree(stage_dir, ignore_errors=True)
            stage_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(stage_dir)

            if not getattr(sys, "frozen", False):
                with self._lock:
                    self._state["status"] = "ready"
                    self._state["progress_pct"] = 100
                    self._state["status_text"] = f"源码模式已下载并解压至: {stage_dir}"
                return

            if os.name == "nt":
                install_dir = Path(sys.executable).resolve().parent
                src_root = stage_dir
                if not (src_root / "TrofeoGlanceDaemon.exe").exists():
                    subs = [d for d in stage_dir.iterdir() if d.is_dir()]
                    if len(subs) == 1:
                        src_root = subs[0]
                bat_path = upd_dir / "apply_update.bat"
                bat_content = (
                    "@echo off\r\n"
                    "timeout /t 2 /nobreak > nul\r\n"
                    "taskkill /F /IM TrofeoGlanceStudio.exe > nul 2>&1\r\n"
                    "taskkill /F /IM TrofeoGlanceDaemon.exe > nul 2>&1\r\n"
                    "timeout /t 1 /nobreak > nul\r\n"
                    f'xcopy /E /Y /I /Q "{src_root}\\*" "{install_dir}\\" > nul\r\n'
                    f'start "" "{install_dir / "TrofeoGlanceDaemon.exe"}"\r\n'
                    f'if exist "{install_dir / "TrofeoGlanceStudio.exe"}" start "" "{install_dir / "TrofeoGlanceStudio.exe"}"\r\n'
                    "del \"%~f0\"\r\n"
                )
                bat_path.write_text(bat_content, encoding="utf-8")
                with self._lock:
                    self._state["status"] = "installing"
                    self._state["progress_pct"] = 100
                    self._state["status_text"] = f"即将自动重启完成 v{latest} 更新…"
                subprocess.Popen(
                    ["cmd.exe", "/c", str(bat_path)],
                    creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                    close_fds=True,
                )
            elif sys.platform == "darwin":
                exe_path = Path(sys.executable).resolve()
                install_dir = Path("/Applications/TrofeoGlance")
                if not install_dir.exists():
                    install_dir = exe_path.parent
                src_root = stage_dir
                if not (src_root / "TrofeoGlanceDaemon").exists():
                    subs = [d for d in stage_dir.iterdir() if d.is_dir()]
                    if len(subs) == 1:
                        src_root = subs[0]
                sh_path = upd_dir / "apply_update.sh"
                sh_content = (
                    "#!/usr/bin/env bash\n"
                    "sleep 2\n"
                    "pkill -x TrofeoGlanceStudio || true\n"
                    "pkill -x TrofeoGlanceDaemon || true\n"
                    "sleep 1\n"
                    f'mkdir -p "{install_dir}"\n'
                    f'cp -Rf "{src_root}/"* "{install_dir}/"\n'
                    f'chmod +x "{install_dir}/TrofeoGlanceDaemon"\n'
                    f'nohup "{install_dir}/TrofeoGlanceDaemon" >/dev/null 2>&1 &\n'
                    f'if [ -d "{install_dir}/TrofeoGlanceStudio.app" ]; then open "{install_dir}/TrofeoGlanceStudio.app"; fi\n'
                    'rm -f "$0"\n'
                )
                sh_path.write_text(sh_content, encoding="utf-8")
                os.chmod(sh_path, 0o755)
                with self._lock:
                    self._state["status"] = "installing"
                    self._state["progress_pct"] = 100
                    self._state["status_text"] = f"即将自动重启完成 v{latest} 更新…"
                subprocess.Popen(["/bin/bash", str(sh_path)], start_new_session=True)

            if self._on_shutdown is not None:
                threading.Timer(0.6, self._on_shutdown).start()
        except Exception as exc:
            log.warning("Update install failed: %s", exc)
            with self._lock:
                self._state["status"] = "error"
                self._state["error"] = str(exc)
                self._state["status_text"] = f"更新失败: {exc}"
