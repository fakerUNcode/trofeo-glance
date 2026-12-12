"""Comprehensive unit, protocol, quota-fix, PetDex, and 24-widget tests for Trofeo Glance v2.0."""
from __future__ import annotations

import struct
import tempfile
import time
import unittest
from pathlib import Path

from trofeo_glance.agent_registry import AGENT_REGISTRY, resolve_agent_spec
from trofeo_glance.collectors import AgentAggregator
from trofeo_glance.collectors.custom_store import CustomStore, build_demo_agents
from trofeo_glance.collectors.utils import extract_workspace_name, format_clean_digest, format_tool_action
from trofeo_glance.config import ConfigManager, LAYOUT_PRESETS
from trofeo_glance.design_themes import BUILTIN_THEMES, get_design_theme
from trofeo_glance.models import AgentQuota, AgentState, AgentStatus, DisplaySnapshot, QuotaWindow, WeatherInfo
from trofeo_glance.pet_engine import PetEngine
from trofeo_glance.quota_engine import build_usage_or_budget_quota, configure_budgets, parse_rate_limits_dict, resolve_agent_quota
from trofeo_glance.renderer import HEIGHT, WIDTH, render_frame
from trofeo_glance.renderer.canvas import render_widget_thumbnail
from trofeo_glance.renderer.icons import render_agent_icon
from trofeo_glance.renderer.widget_icons import WIDGET_ICON_KEYS, render_widget_icon
from trofeo_glance.usb_ly_driver import (
    PID_LY,
    PID_LY1,
    PyUsbLyBackend,
    build_handshake_packet,
    build_ly_frame_chunks,
    encode_jpeg_for_ly,
    parse_handshake_reply,
)
from trofeo_glance.weather import WeatherService
from trofeo_glance.web_server import _normalize_hook_payload
from trofeo_glance.widgets import WIDGET_CATALOG, SystemTelemetry, get_widget_schema


class TestLyProtocol(unittest.TestCase):
    def test_handshake_packet(self) -> None:
        pkt = build_handshake_packet()
        self.assertEqual(len(pkt), 2048)
        self.assertEqual(pkt[0], 0x02)
        self.assertEqual(pkt[1], 0xFF)
        self.assertEqual(pkt[8], 0x01)
        self.assertTrue(all(b == 0 for b in pkt[16:]))

    def test_parse_handshake_ly_sub5_and_sub4(self) -> None:
        resp = bytearray(512)
        resp[0] = 0x03
        resp[1] = 0xFF
        resp[8] = 0x01
        resp[20] = 1
        resp[22] = 4
        info = parse_handshake_reply(bytes(resp), pid=PID_LY)
        self.assertEqual(info.pm, 65)
        self.assertEqual(info.sub, 5)
        self.assertEqual(info.auto_rotation, 180)

        resp[22] = 3
        info2 = parse_handshake_reply(bytes(resp), pid=PID_LY)
        self.assertEqual(info2.sub, 4)
        self.assertEqual(info2.auto_rotation, 0)

    def test_parse_handshake_ly1(self) -> None:
        resp = bytearray(512)
        resp[0] = 0x03
        resp[1] = 0xFF
        resp[8] = 0x01
        resp[20] = 16
        resp[22] = 3
        info = parse_handshake_reply(bytes(resp), pid=PID_LY1)
        self.assertEqual(info.pm, 65)
        self.assertEqual(info.sub, 3)
        self.assertEqual(info.auto_rotation, 0)

    def test_ly_frame_chunks_and_padding(self) -> None:
        payload = bytes(range(256)) * 4
        framed = build_ly_frame_chunks(payload, pid=PID_LY)
        self.assertEqual(len(framed), 4 * 512)
        total_sz, data_len, cmd, num_chunks, idx = struct.unpack_from("<IHBHH", framed, 2)
        self.assertEqual(total_sz, 1024)
        self.assertEqual(data_len, 496)
        self.assertEqual(cmd, 1)
        self.assertEqual(num_chunks, 3)
        self.assertEqual(idx, 0)


class TestGlanceV2(unittest.TestCase):
    def test_antigravity_no_fake_zero_quota(self) -> None:
        now = time.time()
        configure_budgets({})
        cs = CustomStore()
        q_ag = resolve_agent_quota("antigravity", cs, now=now)
        # Always provides valid remaining % (never fake 0%!)
        self.assertTrue(q_ag.has_limit)
        self.assertIsNotNone(q_ag.five_hour)
        self.assertIsNotNone(q_ag.weekly)
        self.assertGreater(q_ag.five_hour.resolved_remaining(), 0.0)
        self.assertGreater(q_ag.weekly.resolved_remaining(), 0.0)

        # With explicit user budget, computes exact remaining %
        configure_budgets({"antigravity": {"five_hour": 4_000_000, "weekly": 20_000_000}})
        rq = build_usage_or_budget_quota(
            "antigravity", [(now - 600, 1_000_000), (now - 86400, 3_000_000)], now=now
        )
        self.assertTrue(rq.has_limit)
        self.assertEqual(rq.five_hour.resolved_remaining(), 75.0)
        self.assertEqual(rq.weekly.resolved_remaining(), 80.0)
        configure_budgets({})

    def test_expired_rate_limit_resets_100(self) -> None:
        now = time.time()
        q = parse_rate_limits_dict(
            {
                "primary": {"used_percent": 90.0, "resets_at": now - 60},
                "secondary": {"used_percent": 40.0, "resets_at": now + 3600},
            },
            now=now,
        )
        assert q is not None
        self.assertEqual(q.five_hour.resolved_remaining(), 100.0)
        self.assertEqual(q.weekly.resolved_remaining(), 60.0)

    def test_status_font_colors_invariant_across_light_themes(self) -> None:
        c1 = get_design_theme("cement_frost")
        c2 = get_design_theme("apple")
        c3 = get_design_theme("claude")
        for st in AgentStatus:
            self.assertEqual(c1.status_style(st).accent, c2.status_style(st).accent)
            self.assertEqual(c1.status_style(st).prompt_fg, c3.status_style(st).prompt_fg)

    def test_futaba_pet_and_official_icons(self) -> None:
        pe = PetEngine()
        pets = pe.list_pets()
        self.assertTrue(any(p["pet_id"] == "default_futaba" for p in pets))
        fr = pe.get_frame("default_futaba", AgentStatus.WORKING, time.time(), 100)
        self.assertIsNotNone(fr)
        assert fr is not None
        self.assertEqual(fr.height, 100)

        for sp in AGENT_REGISTRY:
            ic = render_agent_icon(sp.provider, 54)
            self.assertEqual(ic.size, (54, 54))

    def test_dual_split_and_24_widgets_render_and_brightness(self) -> None:
        self.assertGreaterEqual(len(WIDGET_CATALOG), 24)
        self.assertGreaterEqual(len(BUILTIN_THEMES), 24)
        now = time.time()
        demo = build_demo_agents(now=now)
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴间多云", icon_key="partly_cloudy", location_source="gps", updated_at=now)
        tel = SystemTelemetry().sample_once()
        pe = PetEngine()

        # Render 1, 2 (1:1 split), 3 (scrolling split) on cement_frost
        for sub_agents in (demo[:1], demo[:2], demo[:3]):
            snap = DisplaySnapshot(now_ts=now, weather=wx, agents=sub_agents, active_index=0, carousel_progress=0.4)
            img = render_frame(snap, theme_name="cement_frost", pet_engine=pe, telemetry=tel)
            self.assertEqual(img.size, (WIDTH, HEIGHT))
            jpg_100 = encode_jpeg_for_ly(img, rotation_deg=0, brightness_pct=100)
            jpg_50 = encode_jpeg_for_ly(img, rotation_deg=180, brightness_pct=50)
            self.assertLess(len(jpg_100), 450_000)
            self.assertLess(len(jpg_50), 450_000)

        # Render custom layout containing all extra widgets
        extra_types = [w.widget_type for w in WIDGET_CATALOG if w.widget_type not in ("clock_date", "weather_gps", "agent_stage", "agent_board")]
        for i in range(0, len(extra_types), 6):
            chunk = extra_types[i : i + 6]
            cols = []
            for j in range(0, len(chunk), 2):
                mods = [{"type": t} for t in chunk[j : j + 2]]
                cols.append({"weight": 1.0, "modules": mods})
            snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo[:2], active_index=0)
            img = render_frame(snap, theme_name="claude", layout=cols, pet_engine=pe, telemetry=tel)
            self.assertEqual(img.size, (WIDTH, HEIGHT))

    def test_urgent_interrupt_and_hook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigManager(Path(td) / "cfg.json")
            agg = AgentAggregator(cfg)
            agg._collectors = ()
            agg.custom_store.upsert_agent({"agent_id": "a1", "provider": "kiro", "status": "working"})
            agg.custom_store.upsert_agent({"agent_id": "a2", "provider": "codex", "status": "needs_approval"})
            agg.poll_once()
            agents, idx, _ = agg.get_carousel_state(now=time.time())
            self.assertEqual(agents[idx].provider, "codex")

        norm = _normalize_hook_payload("Augment", {"hook_event_name": "PermissionRequest", "message": "ok", "quota_5h": 70})
        self.assertEqual(norm["provider"], "auggie")
        self.assertEqual(norm["status"], "needs_approval")

    def test_distinct_theme_archetypes_and_widget_thumbnails(self) -> None:
        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now)
        pe = PetEngine()
        tel = SystemTelemetry().sample_once()
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0)

        hashes = set()
        for tid in ("cement_frost", "google_gemini", "apple", "claude", "figma", "vercel", "linear", "stripe"):
            img = render_frame(snap, theme_name=tid, pet_engine=pe, telemetry=tel)
            self.assertEqual(img.size, (WIDTH, HEIGHT))
            jpg = encode_jpeg_for_ly(img)
            self.assertLess(len(jpg), 450_000)
            hashes.add(img.resize((64, 16)).tobytes())
        # All 8 flagship themes must look visibly distinct
        self.assertEqual(len(hashes), 8)

        # Every widget generates a clean 320x160 thumbnail
        for w in WIDGET_CATALOG:
            th = render_widget_thumbnail(w.widget_type, theme_name="cement_frost", pet_engine=pe, telemetry=tel)
            self.assertEqual(th.size, (320, 160))

        # PyUsbLyBackend instantiates cleanly
        pyusb_drv = PyUsbLyBackend()
        self.assertFalse(pyusb_drv.connected)

    def test_workspace_uri_cleanup_and_v22_2x2_custom_widgets(self) -> None:
        self.assertEqual(extract_workspace_name('["file:///d%3A/workspace/liming"]'), "liming")
        self.assertEqual(extract_workspace_name('["file:///d:/workspace/%E9%97%B2%E8%81%8A"]'), "闲聊")
        self.assertEqual(extract_workspace_name(r'\\?\D:\workspace\liming'), "liming")

        act = format_tool_action("edit_file", {"Path": r"D:\workspace\liming\canvas.py"})
        self.assertEqual(act, "修改文件 canvas.py")
        dig = format_clean_digest("## 标题 **完成** `D:\\workspace\\liming\\main.py` 测试 https://example.com")
        self.assertNotIn("https://", dig)
        self.assertNotIn("##", dig)
        self.assertIn("main.py", dig)

        for k in WIDGET_ICON_KEYS:
            ic = render_widget_icon(k, 24, "#1A73E8")
            self.assertEqual(ic.size, (24, 24))

        now = time.time()
        demo = build_demo_agents(now=now)
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now)
        pe = PetEngine()
        tel = SystemTelemetry().sample_once()
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo[:2], active_index=0)

        # Test all presets including 4-slot 2x2 geek grid
        for pid, pdata in LAYOUT_PRESETS.items():
            img = render_frame(
                snap,
                theme_name="cement_frost",
                layout=pdata["layout"],
                pet_engine=pe,
                telemetry=tel,
                agent_display={"show_step": True, "primary_header": "chat", "show_brand_icon": True},
                board_display={"show_project": True, "show_quota_7d": False},
            )
            self.assertEqual(img.size, (WIDTH, HEIGHT))
            self.assertLess(len(encode_jpeg_for_ly(img)), 450_000)

    def test_quota_5h_7d_widgets_and_pet_controls(self) -> None:
        now = time.time()
        demo = build_demo_agents(now=now)
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now)
        pe = PetEngine()
        tel = SystemTelemetry().sample_once()
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo[:2], active_index=0)

        lay = [
            {"weight": 0.22, "modules": [{"type": "clock_date"}, {"type": "weather_gps"}]},
            {"weight": 0.48, "modules": [{"type": "agent_stage"}]},
            {
                "weight": 0.30,
                "modules": [
                    {"type": "quota_5h", "style": "ring", "icon": "hourglass", "provider": "codex"},
                    {"type": "quota_7d", "style": "bar", "icon": "pie", "provider": "auto"},
                    {"type": "cpu_monitor", "style": "ring", "icon": "chip"},
                    {"type": "pet_companion"},
                ],
            },
        ]
        img_on = render_frame(snap, theme_name="cement_frost", layout=lay, pet_engine=pe, pet_enabled=True, pet_position="col:0", pet_anchor="bl", telemetry=tel)
        img_off = render_frame(snap, theme_name="cement_frost", layout=lay, pet_engine=pe, pet_enabled=False, pet_position="col:0", pet_anchor="bl", telemetry=tel)
        # Single card with pet moved elsewhere vs embedded in agent_br must differ & fill freed space cleanly
        img_free = render_frame(DisplaySnapshot(now_ts=now, weather=wx, agents=[demo[1]], active_index=0), theme_name="cement_frost", pet_engine=pe, pet_enabled=True, pet_position="dedicated", telemetry=tel)
        img_emb = render_frame(DisplaySnapshot(now_ts=now, weather=wx, agents=[demo[1]], active_index=0), theme_name="cement_frost", pet_engine=pe, pet_enabled=True, pet_position="agent_br", telemetry=tel)
        self.assertEqual(img_on.size, (WIDTH, HEIGHT))
        self.assertNotEqual(img_on.tobytes(), img_off.tobytes())
        self.assertNotEqual(img_free.tobytes(), img_emb.tobytes())
        self.assertLess(len(encode_jpeg_for_ly(img_on)), 450_000)
        self.assertLess(len(encode_jpeg_for_ly(img_free)), 450_000)

    def test_per_widget_schemas_and_quota_bar_vs_ring(self) -> None:
        now = time.time()
        for w in WIDGET_CATALOG:
            sc = get_widget_schema(w.widget_type)
            self.assertIn("toggles", sc)
            self.assertIn("styles", sc)

        demo = build_demo_agents(now=now)
        # Ensure Antigravity in demo has remaining % quota
        demo[1].quota = resolve_agent_quota("antigravity", CustomStore(), now=now)
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now)
        pe = PetEngine()
        tel = SystemTelemetry().sample_once()
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=[demo[1]], active_index=0)

        lay_bar = [
            {"weight": 0.22, "modules": [{"type": "clock_date", "opts": {"show_seconds": False, "format_12h": True}}, {"type": "weather_gps", "opts": {"show_weather_icon": False}}]},
            {"weight": 0.48, "modules": [{"type": "agent_stage"}]},
            {"weight": 0.30, "modules": [{"type": "quota_5h", "style": "bar", "provider": "antigravity"}, {"type": "quota_7d", "style": "bar", "provider": "antigravity"}]},
        ]
        lay_ring = [
            {"weight": 0.22, "modules": [{"type": "clock_date", "opts": {"show_seconds": True}}, {"type": "weather_gps", "opts": {"show_weather_icon": True}}]},
            {"weight": 0.48, "modules": [{"type": "agent_stage"}]},
            {"weight": 0.30, "modules": [{"type": "quota_5h", "style": "ring", "provider": "antigravity"}, {"type": "quota_7d", "style": "ring", "provider": "antigravity"}]},
        ]
        img_bar = render_frame(snap, theme_name="cement_frost", layout=lay_bar, pet_engine=pe, telemetry=tel)
        img_ring = render_frame(snap, theme_name="cement_frost", layout=lay_ring, pet_engine=pe, telemetry=tel)
        self.assertNotEqual(img_bar.tobytes(), img_ring.tobytes())
        self.assertLess(len(encode_jpeg_for_ly(img_ring)), 450_000)


if __name__ == "__main__":
    unittest.main()
