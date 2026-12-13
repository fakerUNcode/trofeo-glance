"""Trofeo Glance silent background daemon (keeps 0416:5408 LCD lit & serves Studio)."""
from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from PIL import Image, ImageDraw

from . import __version__
from .backdrop_engine import BackdropEngine
from .collectors import AgentAggregator
from .config import ConfigManager, MAX_DISPLAY_FPS, get_app_data_dir
from .media_audio import MediaAudioService
from .models import DisplaySnapshot
from .pet_engine import PetEngine
from .quota_engine import configure_budgets
from .renderer import render_frame
from .scene_engine import ContextWatcher, SceneEngine, UrgentBannerTracker
from .studio_app import _acquire_named_mutex, _release_named_mutex, focus_existing_studio_window
from .updater import UpdateService
from .usb_ly_driver import PANEL_REFRESH_HZ, WinUsbLyDisplay, encode_jpeg_for_ly
from .weather import WeatherService
from .web_server import FrameBuffer, start_web_server
from .web_widget_engine import WebWidgetEngine
from .widgets import SystemTelemetry

log = logging.getLogger("trofeo_daemon")


def _encode_preview_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=86, subsampling=2, progressive=False)
    return buf.getvalue()


class _AsyncUsbPusher:
    """Single-owner USB controller + 1-slot latest-frame encoder/sender."""

    def __init__(self, usb: WinUsbLyDisplay, stop_event: threading.Event) -> None:
        self._usb = usb
        self._stop = stop_event
        self._cond = threading.Condition()
        self._usb_lock = threading.RLock()
        self._pending: Optional[tuple[Image.Image, int, int, int]] = None
        self._busy_sending = False
        self._probe_active = False
        self._usb_enabled = True
        self._soft_reconnect_pending = False
        self._last_usb_attempt = 0.0
        self._thread: Optional[threading.Thread] = None

        self.usb_fps_ema: float = 0.0
        self.usb_max_fps: float = float(PANEL_REFRESH_HZ)
        self._last_push_ts: float = 0.0

    def start(self) -> None:
        if not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._worker, name="usb-ly-pusher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._pending = None
            deadline = time.monotonic() + 0.9
            while self._busy_sending and time.monotonic() < deadline:
                self._cond.wait(timeout=0.05)
            self._cond.notify_all()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)
        with self._usb_lock:
            self._usb.close()

    def set_usb_enabled(self, enabled: bool) -> None:
        en = bool(enabled)
        with self._cond:
            changed = en != self._usb_enabled
            self._usb_enabled = en
            if not en:
                self._pending = None
            if changed:
                self._cond.notify_all()

    def request_soft_reconnect(self) -> None:
        with self._cond:
            self._soft_reconnect_pending = True
            self._cond.notify_all()

    def reset_metrics(self) -> None:
        self.usb_fps_ema = 0.0
        self.usb_max_fps = float(PANEL_REFRESH_HZ)
        self._last_push_ts = 0.0

    def submit(self, img: Image.Image, rot_deg: int, brightness_pct: int, start_quality: int = 92) -> None:
        with self._cond:
            if self._probe_active or not self._usb_enabled:
                return
            self._pending = (img, rot_deg, brightness_pct, start_quality)
            self._cond.notify_all()

    def run_probe(
        self,
        sample_img: Optional[Image.Image],
        rotation_cfg: str,
        brightness_pct: int,
    ) -> dict:
        with self._cond:
            self._probe_active = True
            self._pending = None
            deadline = time.monotonic() + 2.0
            while self._busy_sending and time.monotonic() < deadline:
                self._cond.wait(timeout=0.05)
        try:
            with self._usb_lock:
                if not self._usb.connected:
                    self._usb.connect()
                report = self._usb.probe_max_fps(
                    sample_img=sample_img,
                    rotation_cfg=rotation_cfg,
                    brightness_pct=brightness_pct,
                )
            if report.get("ok") and report.get("recommended_max_fps"):
                self.usb_max_fps = float(report["recommended_max_fps"])
            return report
        finally:
            with self._cond:
                self._probe_active = False
                self._cond.notify_all()

    def run_wake(self, allow_os_restart: bool = True) -> dict:
        with self._cond:
            self._probe_active = True
            self._pending = None
            self._usb_enabled = True
            self._soft_reconnect_pending = False
            deadline = time.monotonic() + 2.0
            while self._busy_sending and time.monotonic() < deadline:
                self._cond.wait(timeout=0.05)
        try:
            with self._usb_lock:
                report = self._usb.wake_device(allow_os_restart=allow_os_restart)
            if report.get("ok"):
                self.reset_metrics()
            return report
        finally:
            with self._cond:
                self._probe_active = False
                self._cond.notify_all()

    def _worker(self) -> None:
        while not self._stop.is_set():
            item: Optional[tuple[Image.Image, int, int, int]] = None
            need_soft_reconn = False
            usb_en = True
            with self._cond:
                while (
                    (self._pending is None and not self._soft_reconnect_pending)
                    or self._probe_active
                ) and not self._stop.is_set():
                    if self._usb_enabled and not self._usb.connected:
                        break
                    if not self._usb_enabled and self._usb.connected:
                        break
                    self._cond.wait(timeout=0.25)
                if self._stop.is_set():
                    break
                usb_en = self._usb_enabled
                if self._soft_reconnect_pending and not self._probe_active:
                    need_soft_reconn = True
                    self._soft_reconnect_pending = False
                if self._pending is not None and not self._probe_active and usb_en:
                    item = self._pending
                    self._pending = None
                    self._busy_sending = True

            if not usb_en:
                with self._usb_lock:
                    if self._usb.connected:
                        self._usb.close()
                    self._usb.status_text = "已关闭直驱（HTTP 桥接模式）"
                self.reset_metrics()
                with self._cond:
                    self._busy_sending = False
                    self._cond.notify_all()
                self._stop.wait(0.25)
                continue

            if need_soft_reconn:
                try:
                    with self._usb_lock:
                        log.info("检测到系统恢复或异常超时，执行 USB 自动软复位重连…")
                        self._usb.wake_device(allow_os_restart=False)
                        self.reset_metrics()
                except Exception as exc:
                    log.debug("Soft reconnect error: %s", exc)

            now_m = time.monotonic()
            if not self._usb.connected and (now_m - self._last_usb_attempt) >= 3.0:
                self._last_usb_attempt = now_m
                try:
                    with self._usb_lock:
                        self.reset_metrics()
                        self._usb.connect()
                except Exception as exc:
                    log.debug("USB connect attempt error: %s", exc)

            if item is None:
                with self._cond:
                    self._busy_sending = False
                    self._cond.notify_all()
                if not self._usb.connected:
                    self._stop.wait(0.25)
                continue

            try:
                img, rot_deg, brightness_pct, start_q = item
                with self._usb_lock:
                    if self._usb.connected:
                        jpg = encode_jpeg_for_ly(
                            img,
                            rotation_deg=rot_deg,
                            brightness_pct=brightness_pct,
                            start_quality=start_q,
                        )
                        if self._usb.send_jpeg(jpg):
                            now_s = time.monotonic()
                            if self._last_push_ts > 0.0:
                                dt = now_s - self._last_push_ts
                                if dt > 0.005:
                                    inst_fps = min(float(PANEL_REFRESH_HZ), 1.0 / dt)
                                    self.usb_fps_ema = (
                                        inst_fps if self.usb_fps_ema <= 0.0 else (self.usb_fps_ema * 0.75 + inst_fps * 0.25)
                                    )
                            self._last_push_ts = now_s
                            if self._usb.measured_usb_fps > 0.0:
                                self.usb_max_fps = self._usb.measured_usb_fps
            except Exception as exc:
                log.debug("Async USB pusher error: %s", exc)
            finally:
                with self._cond:
                    self._busy_sending = False
                    self._cond.notify_all()


def _create_tray_icon(
    stop_cb,
    studio_cb,
    toggle_lock_cb=None,
    wake_cb=None,
    tray_holder: Optional[list[Any]] = None,
) -> None:
    try:
        import pystray  # type: ignore

        icon_img = Image.new("RGBA", (64, 64), (26, 115, 232, 255))
        d = ImageDraw.Draw(icon_img)
        d.rounded_rectangle([8, 18, 56, 46], radius=8, fill=(255, 255, 255, 255))
        d.ellipse([16, 26, 28, 38], fill=(26, 115, 232, 255))
        d.ellipse([36, 26, 48, 38], fill=(234, 88, 12, 255))

        items = [
            pystray.MenuItem("打开 Trofeo Glance Studio", lambda _i, _m: studio_cb(), default=True),
        ]
        if wake_cb is not None:
            items.append(pystray.MenuItem("⚡ 一键唤醒屏幕", lambda _i, _m: threading.Thread(target=wake_cb, daemon=True).start()))
        if toggle_lock_cb is not None:
            items.append(pystray.MenuItem("切换场景锁定 / 自动切换", lambda _i, _m: toggle_lock_cb()))
        items.append(pystray.MenuItem("退出后台屏幕服务", lambda _i, _m: stop_cb()))
        menu = pystray.Menu(*items)
        tray = pystray.Icon("TrofeoGlance", icon_img, "Trofeo Glance 9.16", menu)
        if tray_holder is not None:
            tray_holder.append(tray)
        tray.run()
    except Exception:
        pass


def run_daemon(
    port_override: int | None = None,
    no_usb: bool = False,
    demo: bool = False,
    theme_override: str | None = None,
    city_override: str | None = None,
    rotation_override: str | None = None,
    with_tray: bool = True,
) -> int:
    log_path = get_app_data_dir() / "daemon.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout) if sys.stdout else logging.NullHandler(),
        ],
    )

    daemon_lock = None
    if port_override is None:
        acquired, daemon_lock = _acquire_named_mutex("Local\\TrofeoGlanceDaemon_SingleInstance_v1")
        if not acquired:
            log.info("TrofeoGlanceDaemon mutex already held — existing daemon is active.")
            return 0

    cfg_mgr = ConfigManager()
    patch: dict = {}
    if port_override is not None:
        patch["http_port"] = port_override
    if no_usb:
        patch["usb_enabled"] = False
    if demo:
        patch["demo_mode"] = True
    if theme_override is not None:
        patch["theme"] = theme_override
    if city_override is not None:
        patch["weather_city"] = city_override
    if rotation_override is not None:
        patch["rotation"] = rotation_override
    if patch:
        cfg_mgr.update(patch)

    cfg = cfg_mgr.get()
    configure_budgets(cfg.quota_budgets)

    weather = WeatherService()
    weather.configure(city=cfg.weather_city, lat=cfg.weather_lat, lon=cfg.weather_lon)
    weather.start()

    aggregator = AgentAggregator(cfg_mgr)
    aggregator.start()

    telemetry = SystemTelemetry()
    telemetry.start()

    pet_engine = PetEngine()
    media_audio = MediaAudioService()
    media_audio.configure(online_lyrics=cfg.media_lyrics_online, offset_ms=cfg.media_lyrics_offset_ms)
    media_audio.start()

    context_watcher = ContextWatcher()
    context_watcher.start()

    scene_engine = SceneEngine()
    banner_tracker = UrgentBannerTracker()
    backdrop_engine = BackdropEngine()
    web_widget_engine = WebWidgetEngine(cfg.http_host, cfg.http_port)
    web_widget_engine.start()

    frame_buf = FrameBuffer()
    usb = WinUsbLyDisplay()
    stop_event = threading.Event()
    usb_pusher = _AsyncUsbPusher(usb, stop_event)
    usb_pusher.set_usb_enabled(cfg.usb_enabled)
    usb_pusher.start()
    updater = UpdateService(cfg_mgr, on_request_shutdown=stop_event.set)
    updater.start()

    started_at = time.time()
    health_lock = threading.RLock()
    health_state: dict[str, Any] = {
        "pid": os.getpid(),
        "version": __version__,
        "started_at": started_at,
        "heartbeat_ts": started_at,
        "loop_errors": 0,
        "last_error": "",
    }
    pid_file = get_app_data_dir() / "daemon.pid"
    try:
        pid_file.write_text(
            json.dumps({"pid": os.getpid(), "version": __version__, "port": cfg.http_port, "started_at": started_at}),
            encoding="utf-8",
        )
    except Exception:
        pass

    restart_requested = False

    def get_health() -> dict[str, Any]:
        with health_lock:
            now_t = time.time()
            out = dict(health_state)
            out["ok"] = True
            out["heartbeat_age_s"] = round(max(0.0, now_t - float(out.get("heartbeat_ts") or now_t)), 2)
            out["usb_connected"] = bool(usb.connected)
            out["usb_enabled"] = bool(cfg_mgr.get().usb_enabled)
            out["usb_status_text"] = usb.status_text
            return out

    def on_cfg_change() -> None:
        c = cfg_mgr.get()
        configure_budgets(c.quota_budgets)
        weather.configure(city=c.weather_city, lat=c.weather_lat, lon=c.weather_lon)
        media_audio.configure(online_lyrics=c.media_lyrics_online, offset_ms=c.media_lyrics_offset_ms)
        usb_pusher.set_usb_enabled(c.usb_enabled)

    def on_probe_fps() -> dict:
        c_cur = cfg_mgr.get()
        if not c_cur.usb_enabled:
            return {"ok": False, "error": "USB 直驱已关闭"}
        sample_img = frame_buf.get_image()
        return usb_pusher.run_probe(sample_img, c_cur.rotation, c_cur.brightness)

    def on_wake_usb(allow_os_restart: bool = True) -> dict:
        c_cur = cfg_mgr.get()
        if not c_cur.usb_enabled:
            cfg_mgr.update({"usb_enabled": True})
            c_cur = cfg_mgr.get()
        usb_pusher.set_usb_enabled(True)
        res = usb_pusher.run_wake(allow_os_restart=allow_os_restart)
        if res.get("ok"):
            cur_img = frame_buf.get_image()
            if cur_img is not None:
                rot = (
                    (usb.handshake_info.auto_rotation if usb.handshake_info else 180)
                    if c_cur.rotation == "auto"
                    else int(c_cur.rotation)
                )
                usb_pusher.submit(cur_img, rot, c_cur.brightness, start_quality=92)
        return res

    def on_daemon_shutdown() -> dict:
        threading.Timer(0.15, stop_event.set).start()
        return {"ok": True, "action": "shutdown"}

    def on_daemon_restart() -> dict:
        nonlocal restart_requested
        restart_requested = True
        threading.Timer(0.15, stop_event.set).start()
        return {"ok": True, "action": "restart"}

    try:
        server = start_web_server(
            cfg.http_host,
            cfg.http_port,
            frame_buf,
            cfg_mgr,
            aggregator,
            pet_engine=pet_engine,
            on_config_updated=on_cfg_change,
            on_probe_fps=on_probe_fps,
            on_wake_usb=on_wake_usb,
            on_health=get_health,
            on_daemon_shutdown=on_daemon_shutdown,
            on_daemon_restart=on_daemon_restart,
            media_audio=media_audio,
            context_watcher=context_watcher,
            web_widget_engine=web_widget_engine,
            update_service=updater,
        )
    except OSError as exc:
        log.info("Port %d already bound (%s) — existing daemon is active.", cfg.http_port, exc)
        stop_event.set()
        updater.stop()
        usb_pusher.stop()
        _release_named_mutex(daemon_lock)
        return 0
    studio_launch_lock = threading.Lock()
    last_studio_launch = 0.0

    def _launch_studio() -> None:
        nonlocal last_studio_launch
        with studio_launch_lock:
            now_mono = time.monotonic()
            if (now_mono - last_studio_launch) < 2.0:
                return
            last_studio_launch = now_mono
        if focus_existing_studio_window():
            return
        if getattr(sys, "frozen", False):
            if sys.platform == "darwin":
                app_path = Path(sys.executable).resolve().parent.parent.parent / "TrofeoGlanceStudio.app"
                if app_path.exists():
                    subprocess.Popen(["open", str(app_path)])
                    return
            st_exe = Path(sys.executable).parent / "TrofeoGlanceStudio.exe"
            if st_exe.exists():
                subprocess.Popen([str(st_exe)])
                return
        import webbrowser

        webbrowser.open(f"http://{cfg.http_host}:{cfg.http_port}/")

    def _toggle_scene_lock() -> None:
        cur_c = cfg_mgr.get()
        cfg_mgr.update({"scene_locked": not cur_c.scene_locked})

    tray_holder: list[Any] = []
    if with_tray and (os.name == "nt" or sys.platform == "darwin"):
        threading.Thread(
            target=_create_tray_icon,
            args=(stop_event.set, _launch_studio, _toggle_scene_lock, on_wake_usb, tray_holder),
            daemon=True,
        ).start()

    def _sig_handler(_signum, _frame) -> None:
        stop_event.set()

    try:
        signal.signal(signal.SIGINT, _sig_handler)
        signal.signal(signal.SIGTERM, _sig_handler)
    except Exception:
        pass

    prev_loop_t = time.perf_counter()
    render_fps_ema = 0.0
    render_ms_ema = 0.0
    try:
        while not stop_event.is_set():
            try:
                t0 = time.perf_counter()
                loop_dt = t0 - prev_loop_t
                prev_loop_t = t0
                if loop_dt > 8.0 and cfg_mgr.get().usb_enabled:
                    # System sleep/wake or major stall: trigger soft USB reset & reconnect
                    usb_pusher.request_soft_reconnect()
                elif loop_dt > 0.002:
                    inst_rfps = min(float(MAX_DISPLAY_FPS), 1.0 / loop_dt)
                    render_fps_ema = inst_rfps if render_fps_ema <= 0.0 else (render_fps_ema * 0.8 + inst_rfps * 0.2)

                if cfg_mgr.reload_if_changed():
                    on_cfg_change()

                c = cfg_mgr.get()
                usb_pusher.set_usb_enabled(c.usb_enabled)
                now = time.time()
                with health_lock:
                    health_state["heartbeat_ts"] = now

                agents, idx, prog = aggregator.get_carousel_state(now=now)
                wx_now = weather.get()
                media_state = media_audio.get()
                media_cover = media_audio.get_cover_image()
                ctx_state = context_watcher.get()

                eff_scene, matched_rule_id, scene_reason = scene_engine.evaluate(
                    c.scenes,
                    c.scene_rules,
                    c.active_scene_id,
                    c.auto_scene_enabled,
                    c.scene_locked,
                    ctx_state,
                    media_state,
                    wx_now,
                    now_ts=now,
                )

                eff_theme = str(eff_scene.get("theme") or c.theme)
                eff_lmode = str(eff_scene.get("layout_mode") or c.layout_mode)
                eff_layout = eff_scene.get("layout") if eff_scene.get("layout") else c.layout
                eff_layers = eff_scene.get("freeform_layers") if isinstance(eff_scene.get("freeform_layers"), list) else c.freeform_layers
                eff_backdrop = eff_scene.get("backdrop") if isinstance(eff_scene.get("backdrop"), dict) else c.backdrop
                eff_blur = int(eff_scene.get("frost_blur") if eff_scene.get("frost_blur") is not None else c.frost_blur)
                eff_opac = float(eff_scene.get("frost_opacity") if eff_scene.get("frost_opacity") is not None else c.frost_opacity)
                eff_pet_en = bool(eff_scene.get("pet_enabled") if eff_scene.get("pet_enabled") is not None else c.pet_enabled)
                eff_pet_id = str(eff_scene.get("pet_id") or c.pet_id)
                eff_pet_pos = str(eff_scene.get("pet_position") or c.pet_position)
                eff_pet_anc = str(eff_scene.get("pet_anchor") or c.pet_anchor)
                eff_pet_scl = float(eff_scene.get("pet_scale") if eff_scene.get("pet_scale") is not None else c.pet_scale)

                # Determine widget types present in the effective scene
                scene_types: set[str] = set()
                if eff_lmode == "freeform":
                    for ly in (eff_layers or []):
                        if isinstance(ly, dict):
                            scene_types.add(str(ly.get("type") or ""))
                else:
                    for col in (eff_layout or []):
                        for m in (col.get("modules") or []):
                            scene_types.add(str(m.get("type") or ""))

                urgent_banner = banner_tracker.update(
                    agents,
                    scene_has_agent_stage=("agent_stage" in scene_types),
                    enabled=c.urgent_banner_enabled,
                    duration_s=c.urgent_banner_duration_s,
                    now_ts=now,
                )

                snap = DisplaySnapshot(
                    now_ts=now,
                    weather=wx_now,
                    agents=agents,
                    active_index=idx,
                    carousel_progress=prog,
                    usb_connected=usb.connected,
                    usb_status_text=usb.status_text,
                    demo_mode=c.demo_mode,
                )

                has_live_media = bool(scene_types & {"media_stage", "media_vinyl", "audio_spectrum", "lyrics_bar"}) and bool(media_state.get("is_playing"))
                has_live_pet = eff_pet_en and eff_pet_pos != "hidden"
                has_live_anim = (
                    has_live_media
                    or has_live_pet
                    or "audio_spectrum" in scene_types
                    or "living_window" in scene_types
                    or "image_sticker" in scene_types
                    or str((eff_backdrop or {}).get("type") or "") in ("living_window", "media_file")
                    or urgent_banner is not None
                    or "web_widget" in scene_types
                    or len(agents) >= 2
                )
                scene_fps = int(eff_scene.get("target_fps") or c.fps)
                if c.fps_mode == "max":
                    if c.usb_enabled and usb.connected:
                        hw_cap = usb_pusher.usb_max_fps if usb_pusher.usb_max_fps > 0 else float(usb.panel_refresh_hz)
                        cap_fps = min(MAX_DISPLAY_FPS, max(30, int(round(hw_cap * 1.25))))
                    else:
                        cap_fps = MAX_DISPLAY_FPS
                    eff_fps = cap_fps if has_live_anim else max(12, min(c.fps, 30))
                else:
                    eff_fps = max(c.fps, min(MAX_DISPLAY_FPS, scene_fps)) if has_live_anim else c.fps

                t_render_start = time.perf_counter()
                img = render_frame(
                    snap,
                    theme_name=eff_theme,
                    layout=eff_layout,
                    layout_mode=eff_lmode,
                    freeform_layers=eff_layers,
                    backdrop=eff_backdrop,
                    backdrop_engine=backdrop_engine,
                    media_state=media_state,
                    media_cover=media_cover,
                    web_widget_engine=web_widget_engine,
                    urgent_banner=urgent_banner,
                    frost_blur=eff_blur,
                    frost_opacity=eff_opac,
                    pet_engine=pet_engine,
                    pet_enabled=eff_pet_en,
                    pet_id=eff_pet_id,
                    pet_position=eff_pet_pos,
                    pet_anchor=eff_pet_anc,
                    pet_scale=eff_pet_scl,
                    telemetry=telemetry.get(),
                    widget_prefs=c.widget_prefs,
                    agent_display=c.agent_display,
                    board_display=c.board_display,
                    smooth_interpolation=c.smooth_interpolation,
                    font_scale=c.font_scale,
                    font_bold=c.font_bold,
                )
                cur_render_ms = (time.perf_counter() - t_render_start) * 1000.0
                render_ms_ema = cur_render_ms if render_ms_ema <= 0.0 else (render_ms_ema * 0.8 + cur_render_ms * 0.2)

                frame_buf.update(
                    img,
                    None,
                    snap,
                    extra_state={
                        "effective_scene_id": eff_scene.get("scene_id") or c.active_scene_id,
                        "effective_scene_name": eff_scene.get("name") or "",
                        "matched_rule_id": matched_rule_id,
                        "scene_reason": scene_reason,
                        "urgent_banner": urgent_banner,
                        "media": {k: v for k, v in media_state.items() if k not in ("bars", "peaks")},
                        "audio_backend": media_state.get("audio_backend", "init"),
                        "context": ctx_state,
                        "perf": {
                            "panel_refresh_hz": usb.panel_refresh_hz,
                            "fps_mode": c.fps_mode,
                            "target_fps": eff_fps,
                            "render_fps": round(render_fps_ema, 1),
                            "usb_fps": round(usb_pusher.usb_fps_ema, 1) if (c.usb_enabled and usb.connected) else 0.0,
                            "usb_max_fps": round(usb_pusher.usb_max_fps, 1) if (c.usb_enabled and usb.connected) else float(usb.panel_refresh_hz),
                            "render_ms": round(render_ms_ema, 1),
                            "usb_ms": round(usb.avg_send_ms, 1) if (c.usb_enabled and usb.connected) else 0.0,
                            "usb_write_ms": round(usb.avg_write_ms, 1) if (c.usb_enabled and usb.connected) else 0.0,
                            "usb_ack_ms": round(usb.avg_ack_ms, 1) if (c.usb_enabled and usb.connected) else 0.0,
                            "jpeg_kb": round(usb.last_jpeg_kb, 1) if (c.usb_enabled and usb.connected) else 0.0,
                            "smooth_interpolation": c.smooth_interpolation,
                        },
                        "update": updater.get_status(),
                    },
                )

                if c.usb_enabled and usb.connected:
                    rot = (
                        (usb.handshake_info.auto_rotation if usb.handshake_info else 180)
                        if c.rotation == "auto"
                        else int(c.rotation)
                    )
                    usb_pusher.submit(img, rot, c.brightness, start_quality=92)

                frame_period = 1.0 / max(1, eff_fps)
                elapsed = time.perf_counter() - t0
                if elapsed < frame_period:
                    stop_event.wait(frame_period - elapsed)
            except Exception as exc:
                log.exception("Daemon main loop recovered from error: %s", exc)
                with health_lock:
                    health_state["loop_errors"] = int(health_state.get("loop_errors") or 0) + 1
                    health_state["last_error"] = str(exc)
                stop_event.wait(0.25)
    finally:
        stop_event.set()
        updater.stop()
        usb_pusher.stop()
        web_widget_engine.stop()
        backdrop_engine.close()
        context_watcher.stop()
        media_audio.stop()
        telemetry.stop()
        aggregator.stop()
        weather.stop()
        for t_icon in tray_holder:
            try:
                t_icon.stop()
            except Exception:
                pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        try:
            pid_file.unlink(missing_ok=True)
        except Exception:
            pass
        _release_named_mutex(daemon_lock)
        if restart_requested:
            try:
                if getattr(sys, "frozen", False):
                    cmd = [sys.executable]
                else:
                    pyw = Path(sys.executable).with_name("pythonw.exe")
                    py = pyw if (os.name == "nt" and pyw.exists()) else Path(sys.executable)
                    cmd = [str(py), str(Path(__file__).resolve().parent.parent / "run_daemon.py")]
                subprocess.Popen(cmd, creationflags=0x08000000 if os.name == "nt" else 0)
            except Exception as exc:
                log.warning("Failed to respawn daemon on restart: %s", exc)
    return 0
