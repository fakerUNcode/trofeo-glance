"""Trofeo Glance silent background daemon (keeps 0416:5408 LCD lit & serves Studio)."""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from PIL import Image, ImageDraw

from .collectors import AgentAggregator
from .config import ConfigManager, get_app_data_dir
from .models import DisplaySnapshot
from .pet_engine import PetEngine
from .quota_engine import configure_budgets
from .renderer import render_frame
from .usb_ly_driver import WinUsbLyDisplay, encode_jpeg_for_ly
from .weather import WeatherService
from .web_server import FrameBuffer, start_web_server
from .widgets import SystemTelemetry

log = logging.getLogger("trofeo_daemon")


def _encode_preview_jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92, subsampling=2, progressive=False)
    return buf.getvalue()


def _create_tray_icon(stop_cb, studio_cb) -> None:
    try:
        import pystray  # type: ignore

        icon_img = Image.new("RGBA", (64, 64), (26, 115, 232, 255))
        d = ImageDraw.Draw(icon_img)
        d.rounded_rectangle([8, 18, 56, 46], radius=8, fill=(255, 255, 255, 255))
        d.ellipse([16, 26, 28, 38], fill=(26, 115, 232, 255))
        d.ellipse([36, 26, 48, 38], fill=(234, 88, 12, 255))

        menu = pystray.Menu(
            pystray.MenuItem("打开 Trofeo Glance Studio", lambda _i, _m: studio_cb(), default=True),
            pystray.MenuItem("退出后台屏幕服务", lambda _i, _m: stop_cb()),
        )
        tray = pystray.Icon("TrofeoGlance", icon_img, "Trofeo Glance 9.16", menu)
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
    frame_buf = FrameBuffer()
    usb = WinUsbLyDisplay()

    def on_cfg_change() -> None:
        c = cfg_mgr.get()
        configure_budgets(c.quota_budgets)
        weather.configure(city=c.weather_city, lat=c.weather_lat, lon=c.weather_lon)

    try:
        server = start_web_server(
            cfg.http_host,
            cfg.http_port,
            frame_buf,
            cfg_mgr,
            aggregator,
            pet_engine=pet_engine,
            on_config_updated=on_cfg_change,
        )
    except OSError as exc:
        log.info("Port %d already bound (%s) — existing daemon is active.", cfg.http_port, exc)
        return 0

    stop_event = threading.Event()

    def _launch_studio() -> None:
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

    if with_tray and (os.name == "nt" or sys.platform == "darwin"):
        threading.Thread(
            target=_create_tray_icon,
            args=(stop_event.set, _launch_studio),
            daemon=True,
        ).start()

    def _sig_handler(_signum, _frame) -> None:
        stop_event.set()

    try:
        signal.signal(signal.SIGINT, _sig_handler)
        signal.signal(signal.SIGTERM, _sig_handler)
    except Exception:
        pass

    last_usb_attempt = 0.0
    try:
        while not stop_event.is_set():
            t0 = time.perf_counter()
            if cfg_mgr.reload_if_changed():
                on_cfg_change()

            c = cfg_mgr.get()
            now = time.time()

            if c.usb_enabled:
                if not usb.connected and (now - last_usb_attempt) >= 3.0:
                    last_usb_attempt = now
                    usb.connect()
            else:
                if usb.connected:
                    usb.close()
                usb.status_text = "已关闭直驱（HTTP 桥接模式）"

            agents, idx, prog = aggregator.get_carousel_state(now=now)
            snap = DisplaySnapshot(
                now_ts=now,
                weather=weather.get(),
                agents=agents,
                active_index=idx,
                carousel_progress=prog,
                usb_connected=usb.connected,
                usb_status_text=usb.status_text,
                demo_mode=c.demo_mode,
            )

            img = render_frame(
                snap,
                theme_name=c.theme,
                layout=c.layout,
                frost_blur=c.frost_blur,
                frost_opacity=c.frost_opacity,
                pet_engine=pet_engine,
                pet_enabled=c.pet_enabled,
                pet_id=c.pet_id,
                pet_position=c.pet_position,
                pet_anchor=c.pet_anchor,
                pet_scale=c.pet_scale,
                telemetry=telemetry.get(),
                widget_prefs=c.widget_prefs,
                agent_display=c.agent_display,
                board_display=c.board_display,
            )
            preview_jpg = _encode_preview_jpeg(img)
            frame_buf.update(img, preview_jpg, snap)

            if c.usb_enabled and usb.connected:
                rot = (
                    (usb.handshake_info.auto_rotation if usb.handshake_info else 180)
                    if c.rotation == "auto"
                    else int(c.rotation)
                )
                usb_jpg = (
                    preview_jpg
                    if (rot == 0 and c.brightness >= 100 and len(preview_jpg) <= 440_000)
                    else encode_jpeg_for_ly(img, rotation_deg=rot, brightness_pct=c.brightness)
                )
                usb.send_jpeg(usb_jpg)

            frame_period = 1.0 / max(1, c.fps)
            elapsed = time.perf_counter() - t0
            if elapsed < frame_period:
                stop_event.wait(frame_period - elapsed)
    finally:
        usb.close()
        telemetry.stop()
        aggregator.stop()
        weather.stop()
        server.shutdown()
    return 0
