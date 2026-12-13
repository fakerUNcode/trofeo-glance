"""Trofeo Glance native Desktop GUI Studio (pywebview + Edge WebView2)."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
from urllib.request import urlopen

from .config import ConfigManager, get_app_data_dir

WINDOW_TITLE = "Trofeo Glance Studio · 利民 9.16 纵横视界设计工坊"
WINDOW_TITLE_PREFIX = "Trofeo Glance Studio"
_STUDIO_MUTEX_NAME = "Local\\TrofeoGlanceStudio_SingleInstance_v1"
_ERROR_ALREADY_EXISTS = 183


def focus_existing_studio_window() -> bool:
    """Bring an existing Studio window to the foreground on Windows."""
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        found_hwnd: list[int] = []

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value.startswith(WINDOW_TITLE_PREFIX):
                found_hwnd.append(hwnd)
                return False
            return True

        user32.EnumWindows(EnumWindowsProc(_enum_cb), 0)
        if not found_hwnd:
            return False
        hwnd = found_hwnd[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _acquire_named_mutex(name: str) -> tuple[bool, Any]:
    """Acquire a cross-process single-instance lock; returns (acquired, handle)."""
    if os.name == "nt":
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateMutexW(None, False, name)
            if not handle:
                return True, None
            if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False, None
            return True, handle
        except Exception:
            return True, None

    try:
        import fcntl

        safe_name = name.replace("\\", "_").replace("/", "_")
        lock_path = get_app_data_dir() / f"{safe_name}.lock"
        fp = open(lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.write(str(os.getpid()))
            fp.flush()
            return True, fp
        except OSError:
            fp.close()
            return False, None
    except Exception:
        return True, None


def _release_named_mutex(handle: Any) -> None:
    if handle is None:
        return
    if os.name == "nt":
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(handle)
        except Exception:
            pass
    else:
        try:
            handle.close()
        except Exception:
            pass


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
    acquired, lock_handle = _acquire_named_mutex(_STUDIO_MUTEX_NAME)
    if not acquired:
        for _ in range(4):
            if focus_existing_studio_window():
                break
            time.sleep(0.15)
        return 0

    try:
        cfg = ConfigManager().get()
        _ensure_daemon_running(cfg.http_host, cfg.http_port)

        import webview  # type: ignore

        url = f"http://{cfg.http_host}:{cfg.http_port}/"
        webview.create_window(
            WINDOW_TITLE,
            url=url,
            width=1360,
            height=880,
            min_size=(980, 680),
            background_color="#E9EAE6",
        )
        storage_dir = get_app_data_dir() / "studio_webview"
        storage_dir.mkdir(parents=True, exist_ok=True)
        webview.start(private_mode=False, storage_path=str(storage_dir))
        return 0
    finally:
        _release_named_mutex(lock_handle)
