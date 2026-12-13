"""Context-aware Scene Auto-Switching Rules Engine & Urgent AI Banner Tracker."""
from __future__ import annotations

import ctypes
from datetime import datetime
import os
import subprocess
import sys
import threading
import time
from typing import Any, Optional

import psutil

from .models import AgentState, WeatherInfo

_IGNORED_FULLSCREEN_PROCS = {
    "explorer.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "dwm.exe",
    "lockapp.exe",
    "applicationframehost.exe",
}


class ContextWatcher:
    """Polls active foreground window, fullscreen state, and user idle duration."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._data: dict[str, Any] = {
            "fg_process": "",
            "fg_title": "",
            "is_fullscreen": False,
            "idle_s": 0.0,
            "updated_at": 0.0,
        }

    def start(self) -> None:
        self.sample_once()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="context-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def get(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample_once()
            except Exception:
                pass
            self._stop.wait(1.0)

    def sample_once(self) -> dict[str, Any]:
        fg_proc = ""
        fg_title = ""
        is_fs = False
        idle_s = 0.0

        if os.name == "nt":
            try:
                from ctypes import wintypes

                user32 = ctypes.WinDLL("user32", use_last_error=True)
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

                user32.GetForegroundWindow.restype = wintypes.HWND
                user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
                user32.GetWindowTextW.restype = ctypes.c_int
                user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
                user32.GetWindowThreadProcessId.restype = wintypes.DWORD
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.GetWindowRect.restype = wintypes.BOOL
                user32.GetSystemMetrics.argtypes = [ctypes.c_int]
                user32.GetSystemMetrics.restype = ctypes.c_int

                hwnd = user32.GetForegroundWindow()
                if hwnd:
                    buf = ctypes.create_unicode_buffer(256)
                    user32.GetWindowTextW(hwnd, buf, 256)
                    fg_title = buf.value.strip()

                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value:
                        try:
                            fg_proc = psutil.Process(int(pid.value)).name().lower()
                        except Exception:
                            fg_proc = ""

                    if fg_proc and fg_proc not in _IGNORED_FULLSCREEN_PROCS:
                        rect = wintypes.RECT()
                        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                            sw = user32.GetSystemMetrics(0)
                            sh = user32.GetSystemMetrics(1)
                            rw = rect.right - rect.left
                            rh = rect.bottom - rect.top
                            if sw > 0 and sh > 0 and rw >= sw - 4 and rh >= sh - 4 and rect.left <= 4 and rect.top <= 4:
                                is_fs = True

                class _LASTINPUTINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

                lii = _LASTINPUTINFO()
                lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
                user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
                user32.GetLastInputInfo.restype = wintypes.BOOL
                kernel32.GetTickCount.restype = wintypes.DWORD
                if user32.GetLastInputInfo(ctypes.byref(lii)):
                    tick = kernel32.GetTickCount()
                    elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
                    idle_s = elapsed_ms / 1000.0
            except Exception:
                pass
        elif sys.platform == "darwin":
            try:
                out = subprocess.check_output(
                    [
                        "osascript",
                        "-e",
                        'tell application "System Events" to get name of first application process whose frontmost is true',
                    ],
                    text=True,
                    timeout=1.5,
                ).strip()
                fg_proc = out.lower()
            except Exception:
                pass

        snap = {
            "fg_process": fg_proc,
            "fg_title": fg_title,
            "is_fullscreen": is_fs,
            "idle_s": round(idle_s, 1),
            "updated_at": time.time(),
        }
        with self._lock:
            self._data = snap
        return snap


def _match_time_range(spec: str, now_ts: float) -> bool:
    s = (spec or "").strip()
    if "-" not in s:
        return False
    try:
        a_s, b_s = s.split("-", 1)
        ah, am = [int(x) for x in a_s.strip().split(":", 1)]
        bh, bm = [int(x) for x in b_s.strip().split(":", 1)]
        cur_dt = datetime.fromtimestamp(now_ts)
        cur_m = cur_dt.hour * 60 + cur_dt.minute
        start_m = ah * 60 + am
        end_m = bh * 60 + bm
        if start_m <= end_m:
            return start_m <= cur_m <= end_m
        return cur_m >= start_m or cur_m <= end_m
    except Exception:
        return False


def rule_matches(
    rule: dict[str, Any],
    context: dict[str, Any],
    media_state: dict[str, Any],
    weather: Optional[WeatherInfo],
    now_ts: float,
) -> bool:
    if not rule.get("enabled", True):
        return False
    mtype = str(rule.get("match_type") or "").lower()
    val = str(rule.get("value") or "").strip().lower()

    if mtype == "process":
        proc = str(context.get("fg_process") or "").lower()
        tokens = [t.strip() for t in val.split(",") if t.strip()]
        return bool(proc and any(t in proc for t in tokens))
    if mtype == "title":
        title = str(context.get("fg_title") or "").lower()
        tokens = [t.strip() for t in val.split(",") if t.strip()]
        return bool(title and any(t in title for t in tokens))
    if mtype == "fullscreen":
        if not bool(context.get("is_fullscreen")):
            return False
        if val:
            proc = str(context.get("fg_process") or "").lower()
            excludes = [t.strip() for t in val.split(",") if t.strip()]
            if any(ex in proc for ex in excludes):
                return False
        return True
    if mtype == "media_playing":
        app_nm = str(media_state.get("app_name") or "").lower()
        if bool(media_state.get("is_playing")):
            if val:
                tokens = [t.strip() for t in val.split(",") if t.strip()]
                return any(t in app_nm for t in tokens)
            return True
        # Fallback for desktop music players without SMTC: running music app + active audio signal
        if not val and bool(media_state.get("music_app_active")) and float(media_state.get("rms") or 0.0) >= 0.015:
            return True
        return False
    if mtype == "idle":
        try:
            thresh = float(val or 300.0)
        except ValueError:
            thresh = 300.0
        return float(context.get("idle_s") or 0.0) >= thresh
    if mtype == "weather":
        if weather is None:
            return False
        icon_k = str(weather.icon_key or "").lower()
        tokens = [t.strip() for t in val.split(",") if t.strip()]
        return bool(icon_k and any(t in icon_k for t in tokens))
    if mtype == "time_range":
        return _match_time_range(val, now_ts)
    return False


class SceneEngine:
    """Debounced rule evaluator resolving the active Scene dict."""

    def __init__(self) -> None:
        self._pending_rule_id: Optional[str] = None
        self._pending_since: float = 0.0
        self._effective_rule_id: Optional[str] = None
        self._effective_scene_id: Optional[str] = None

    def evaluate(
        self,
        scenes: list[dict[str, Any]],
        rules: list[dict[str, Any]],
        active_scene_id: str,
        auto_enabled: bool,
        locked: bool,
        context: dict[str, Any],
        media_state: dict[str, Any],
        weather: Optional[WeatherInfo],
        now_ts: Optional[float] = None,
    ) -> tuple[dict[str, Any], Optional[str], str]:
        t = now_ts if now_ts is not None else time.time()
        by_id = {str(sc.get("scene_id") or ""): sc for sc in scenes if isinstance(sc, dict) and sc.get("scene_id")}
        if not by_id:
            return {"scene_id": "default_work", "name": "默认工作台"}, None, "default"

        manual_scene = by_id.get(active_scene_id) or next(iter(by_id.values()))
        if locked or not auto_enabled:
            self._pending_rule_id = None
            self._effective_rule_id = None
            self._effective_scene_id = manual_scene["scene_id"]
            return manual_scene, None, ("locked" if locked else "manual")

        matched_rule: Optional[dict[str, Any]] = None
        for r in rules:
            if not isinstance(r, dict):
                continue
            target_sid = str(r.get("target_scene_id") or "")
            if target_sid not in by_id:
                continue
            if rule_matches(r, context, media_state, weather, t):
                matched_rule = r
                break

        if matched_rule is None:
            self._pending_rule_id = None
            self._effective_rule_id = None
            self._effective_scene_id = manual_scene["scene_id"]
            return manual_scene, None, "manual"

        rid = str(matched_rule.get("rule_id") or matched_rule.get("name") or matched_rule.get("match_type"))
        debounce_s = max(0.0, float(matched_rule.get("debounce_s") if matched_rule.get("debounce_s") is not None else 2.0))

        if self._effective_rule_id == rid and self._effective_scene_id in by_id:
            return by_id[self._effective_scene_id], rid, f"rule:{matched_rule.get('name') or rid}"

        if self._pending_rule_id != rid:
            self._pending_rule_id = rid
            self._pending_since = t

        if (t - self._pending_since) >= debounce_s:
            target_sid = str(matched_rule["target_scene_id"])
            self._effective_rule_id = rid
            self._effective_scene_id = target_sid
            return by_id[target_sid], rid, f"rule:{matched_rule.get('name') or rid}"

        # Keep previous effective or manual scene while debouncing
        prev = by_id.get(self._effective_scene_id or "") or manual_scene
        return prev, self._effective_rule_id, "debouncing"


class UrgentBannerTracker:
    """Triggers a temporary 5-second top banner when urgent AI events happen off-stage."""

    def __init__(self) -> None:
        self._prev_urgent: set[str] = set()
        self._banner: Optional[dict[str, Any]] = None

    def update(
        self,
        agents: list[AgentState],
        scene_has_agent_stage: bool,
        enabled: bool,
        duration_s: float = 5.0,
        now_ts: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        t = now_ts if now_ts is not None else time.time()
        urgent_agents = [a for a in agents if a.status.is_urgent]
        urgent_ids = {a.agent_id for a in urgent_agents}
        newly = urgent_ids - self._prev_urgent
        self._prev_urgent = urgent_ids

        if scene_has_agent_stage or not enabled:
            if scene_has_agent_stage:
                self._banner = None
            return None

        if newly:
            top = next((a for a in urgent_agents if a.agent_id in newly), urgent_agents[0])
            self._banner = {
                "agent_id": top.agent_id,
                "provider": top.provider,
                "display_name": top.display_name,
                "status": top.status.value,
                "status_label": top.status.zh_label,
                "glance_phrase": top.status.glance_phrase,
                "task_title": top.task_title,
                "prompt": top.important_prompt,
                "started_at": t,
                "expires_at": t + max(1.5, float(duration_s or 5.0)),
            }

        if self._banner is not None:
            if t >= float(self._banner["expires_at"]):
                self._banner = None
            else:
                dur = max(0.5, float(self._banner["expires_at"]) - float(self._banner["started_at"]))
                b = dict(self._banner)
                b["elapsed"] = max(0.0, t - float(b["started_at"]))
                b["remaining"] = max(0.0, float(b["expires_at"]) - t)
                b["duration"] = dur
                return b
        return None
