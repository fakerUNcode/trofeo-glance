"""Trofeo Glance — Unified CLI entrypoint for Daemon, Studio GUI, and Sample Rendering."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from trofeo_glance.collectors import AgentAggregator
from trofeo_glance.config import ConfigManager
from trofeo_glance.daemon_app import run_daemon
from trofeo_glance.models import DisplaySnapshot
from trofeo_glance.pet_engine import PetEngine
from trofeo_glance.quota_engine import configure_budgets
from trofeo_glance.renderer import render_frame
from trofeo_glance.weather import WeatherService
from trofeo_glance.widgets import SystemTelemetry


def main() -> int:
    parser = argparse.ArgumentParser(description="Trofeo Glance v3.1.2 — 利民 9.16 LCD 智能看板")
    parser.add_argument("--studio", action="store_true", help="打开原生桌面 GUI 设计器")
    parser.add_argument("--port", type=int, default=None, help="HTTP 端口")
    parser.add_argument("--no-usb", action="store_true", help="禁用 WinUSB 直驱")
    parser.add_argument("--demo", action="store_true", help="启用多项目演示模式")
    parser.add_argument("--theme", type=str, default=None, help="主题 ID（默认 cement_frost）")
    parser.add_argument("--city", type=str, default=None, help="天气城市")
    parser.add_argument("--rotation", choices=["auto", "0", "90", "180", "270"], default=None)
    parser.add_argument("--render-sample", type=str, default=None, help="仅渲染单帧到指定路径并退出")
    parser.add_argument("--probe-fps", action="store_true", help="探测当前 USB 屏幕硬件支持的最大帧率并退出")
    parser.add_argument("--wake-usb", action="store_true", help="软件唤醒 / 复位卡死的 USB 屏幕并退出")
    parser.add_argument("--no-uac", action="store_true", help="配合 --wake-usb 使用，仅执行免提权软复位")
    args = parser.parse_args()

    if args.wake_usb:
        from trofeo_glance.usb_ly_driver import WinUsbLyDisplay

        usb = WinUsbLyDisplay()
        report = usb.wake_device(allow_os_restart=(not args.no_uac))
        usb.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    if args.probe_fps:
        from trofeo_glance.usb_ly_driver import WinUsbLyDisplay

        cfg = ConfigManager().get()
        usb = WinUsbLyDisplay()
        if not usb.connect():
            print(json.dumps({"ok": False, "error": usb.status_text}, ensure_ascii=False, indent=2))
            return 1
        try:
            report = usb.probe_max_fps(rotation_cfg=cfg.rotation, brightness_pct=cfg.brightness)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report.get("ok") else 1
        finally:
            usb.close()

    if args.studio:
        from trofeo_glance.studio_app import launch_studio

        return launch_studio()

    if args.render_sample:
        cfg_mgr = ConfigManager()
        patch = {}
        if args.demo:
            patch["demo_mode"] = True
        if args.theme:
            patch["theme"] = args.theme
        if args.city is not None:
            patch["weather_city"] = args.city
        if patch:
            cfg_mgr.update(patch)
        c = cfg_mgr.get()
        configure_budgets(c.quota_budgets)
        wx = WeatherService()
        wx.configure(city=c.weather_city, lat=c.weather_lat, lon=c.weather_lon)
        agg = AgentAggregator(cfg_mgr)
        agg.poll_once()
        agents, idx, prog = agg.get_carousel_state()
        tel = SystemTelemetry().sample_once()
        snap = DisplaySnapshot(
            now_ts=time.time(),
            weather=wx.refresh_once(),
            agents=agents,
            active_index=idx,
            carousel_progress=prog,
            usb_connected=False,
            demo_mode=c.demo_mode,
        )
        img = render_frame(
            snap,
            theme_name=c.theme,
            layout=c.layout,
            frost_blur=c.frost_blur,
            frost_opacity=c.frost_opacity,
            pet_engine=PetEngine(),
            pet_enabled=c.pet_enabled,
            pet_id=c.pet_id,
            pet_position=c.pet_position,
            pet_anchor=c.pet_anchor,
            pet_scale=c.pet_scale,
            telemetry=tel,
            widget_prefs=c.widget_prefs,
            agent_display=c.agent_display,
            board_display=c.board_display,
        )
        out = Path(args.render_sample)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        print(f"Saved sample frame to {out}")
        return 0

    return run_daemon(
        port_override=args.port,
        no_usb=args.no_usb,
        demo=args.demo,
        theme_override=args.theme,
        city_override=args.city,
        rotation_override=args.rotation,
    )


if __name__ == "__main__":
    sys.exit(main())
