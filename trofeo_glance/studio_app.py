"""Trofeo Glance native Desktop GUI Studio (pywebview + Edge WebView2)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen

from .config import ConfigManager


def _daemon_alive(host: str, port: int) -> bool:
    try:
        with urlopen(f"http://{host}:{port}/api/state", timeout=0.8) as r:
            return r.status == 200
    except Exception:
        return False


def _ensure_daemon_running(host: str, port: int) -> None:
    if _daemon_alive(host, port):
        return
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            d_bin = Path(sys.executable).resolve().parent.parent.parent / "TrofeoGlanceDaemon"
            if d_bin.exists():
                subprocess.Popen([str(d_bin)])
        else:
            daemon_exe = Path(sys.executable).parent / "TrofeoGlanceDaemon.exe"
            if daemon_exe.exists():
                subprocess.Popen(
                    [str(daemon_exe)],
                    creationflags=0x08000000,
                )
    else:
        root = Path(__file__).resolve().parent.parent
        pyw = Path(sys.executable).with_name("pythonw.exe")
        py = pyw if pyw.exists() else Path(sys.executable)
        subprocess.Popen(
            [str(py), str(root / "run_daemon.py")],
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    for _ in range(25):
        if _daemon_alive(host, port):
            break
        time.sleep(0.25)


def launch_studio() -> int:
    cfg = ConfigManager().get()
    _ensure_daemon_running(cfg.http_host, cfg.http_port)

    import webview  # type: ignore

    url = f"http://{cfg.http_host}:{cfg.http_port}/"
    webview.create_window(
        "Trofeo Glance Studio · 利民 9.16 纵横视界设计工坊",
        url=url,
        width=1360,
        height=880,
        min_size=(980, 680),
        background_color="#E9EAE6",
    )
    webview.start()
    return 0
