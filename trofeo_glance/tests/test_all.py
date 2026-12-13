"""Comprehensive unit, protocol, quota-fix, PetDex, and 24-widget tests for Trofeo Glance v2.0."""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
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
from trofeo_glance.quota_engine import (
    build_usage_or_budget_quota,
    configure_budgets,
    extract_antigravity_official_samples,
    parse_rate_limits_dict,
    resolve_agent_quota,
)
from trofeo_glance.renderer import HEIGHT, WIDTH, render_frame
from trofeo_glance.renderer.canvas import render_widget_thumbnail
from trofeo_glance.renderer.icons import render_agent_icon
from trofeo_glance.renderer.widget_icons import WIDGET_ICON_KEYS, render_widget_icon
from trofeo_glance.studio_app import _acquire_named_mutex, _release_named_mutex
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
from trofeo_glance.web_server import _STUDIO_HTML, _normalize_hook_payload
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

    def test_studio_html_script_syntax_valid(self) -> None:
        scripts = re.findall(r"<script>(.*?)</script>", _STUDIO_HTML, re.S)
        self.assertGreaterEqual(len(scripts), 1)
        node_bin = shutil.which("node")
        for js in scripts:
            if node_bin:
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                    tf.write(js)
                    p = tf.name
                try:
                    proc = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                finally:
                    Path(p).unlink(missing_ok=True)
            else:
                self.assertEqual(js.count("{"), js.count("}"))

    def test_quota_engine_direct_import_and_antigravity_official_samples(self) -> None:
        now = 1_800_000_000.0
        now_ms = int(now * 1000)
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            (pdir / "account-timeline.json").write_text(
                json.dumps(
                    [
                        {"email": "old@example.com", "sinceMs": now_ms - 500_000},
                        {"email": "active@example.com", "sinceMs": now_ms - 100_000},
                    ]
                ),
                encoding="utf-8",
            )
            (pdir / "quota-samples.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "old@example.com::gemini-5h",
                            "resetTimeMs": now_ms + 3600_000,
                            "lastAt": now_ms - 10_000,
                            "checkpoints": [{"atMs": now_ms - 10_000, "fraction": 0.99}],
                        },
                        {
                            "id": "active@example.com::gemini-5h",
                            "resetTimeMs": now_ms + 3600_000,
                            "lastAt": now_ms - 5_000,
                            "checkpoints": [{"atMs": now_ms - 5_000, "fraction": 0.324}],
                        },
                        {
                            "id": "active@example.com::claude-5h",
                            "resetTimeMs": now_ms + 3600_000,
                            "lastAt": now_ms - 4_000,
                            "checkpoints": [{"atMs": now_ms - 4_000, "fraction": 0.88}],
                        },
                        {
                            "id": "active@example.com::gemini-weekly",
                            "resetTimeMs": now_ms + 4 * 86400_000,
                            "lastAt": now_ms - 5_000,
                            "checkpoints": [{"atMs": now_ms - 5_000, "fraction": 0.452}],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            q_gem = extract_antigravity_official_samples(now=now, model_name="gemini-4-neon-high", plugin_dir=pdir)
            self.assertIsNotNone(q_gem)
            assert q_gem is not None
            self.assertTrue(q_gem.is_official)
            self.assertEqual(q_gem.source, "官方实测")
            self.assertEqual(q_gem.five_hour.resolved_remaining(), 32.4)
            self.assertEqual(q_gem.weekly.resolved_remaining(), 45.2)
            self.assertEqual(q_gem.five_hour.resets_at_ts, (now_ms + 3600_000) / 1000.0)

            q_cl = extract_antigravity_official_samples(now=now, model_name="claude-4-sonnet", plugin_dir=pdir)
            assert q_cl is not None
            self.assertEqual(q_cl.five_hour.resolved_remaining(), 88.0)

            # Expired window resets to 100% if recently sampled
            (pdir / "quota-samples.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "active@example.com::gemini-5h",
                            "resetTimeMs": now_ms - 60_000,
                            "lastAt": now_ms - 30_000,
                            "checkpoints": [{"atMs": now_ms - 30_000, "fraction": 0.1}],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            q_rst = extract_antigravity_official_samples(now=now, model_name="gemini-4", plugin_dir=pdir)
            assert q_rst is not None
            self.assertEqual(q_rst.five_hour.resolved_remaining(), 100.0)
            self.assertEqual(q_rst.five_hour.reset_text, "新周期已重置")

            # Stale (>24h old & expired) falls back to None
            (pdir / "quota-samples.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "active@example.com::gemini-5h",
                            "resetTimeMs": now_ms - 90_000_000,
                            "lastAt": now_ms - 90_000_000,
                            "checkpoints": [{"atMs": now_ms - 90_000_000, "fraction": 0.1}],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            self.assertIsNone(extract_antigravity_official_samples(now=now, model_name="gemini-4", plugin_dir=pdir))

    def test_studio_single_instance_mutex(self) -> None:
        mname = f"Local\\TrofeoGlanceTestMutex_{int(time.time() * 1000)}"
        ok1, h1 = _acquire_named_mutex(mname)
        self.assertTrue(ok1)
        try:
            ok2, h2 = _acquire_named_mutex(mname)
            self.assertFalse(ok2)
            self.assertIsNone(h2)
        finally:
            _release_named_mutex(h1)
        ok3, h3 = _acquire_named_mutex(mname)
        self.assertTrue(ok3)
        _release_named_mutex(h3)

    def test_v3_audiovisual_widgets_and_themes(self) -> None:
        from trofeo_glance.backdrop_engine import BackdropEngine

        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="小雨", icon_key="rain", location_source="gps", updated_at=now)
        pe = PetEngine()
        be = BackdropEngine()
        tel = SystemTelemetry().sample_once()
        media = {
            "title": "Midnight City",
            "artist": "M83",
            "is_playing": True,
            "position_s": 42.0,
            "duration_s": 240.0,
            "progress": 0.175,
            "lyric": "Waiting in a car",
            "next_lyric": "Waiting for a ride in the dark",
            "lyric_progress": 0.6,
            "bars": [0.2 + 0.6 * ((i % 5) / 4.0) for i in range(48)],
            "peaks": [0.85] * 48,
        }
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0)
        new_types = ("media_stage", "media_vinyl", "audio_spectrum", "lyrics_bar", "living_window", "split_flap_board", "transit_line_bar", "web_widget", "image_sticker")
        for tid in ("split_flap", "yamanote_lcd"):
            lay = [{"weight": 0.5, "modules": [{"type": new_types[i]} for i in range(4)]}, {"weight": 0.5, "modules": [{"type": new_types[i]} for i in range(4, 8)]}]
            img = render_frame(snap, theme_name=tid, layout=lay, backdrop_engine=be, media_state=media, pet_engine=pe, telemetry=tel)
            self.assertEqual(img.size, (WIDTH, HEIGHT))
            self.assertLess(len(encode_jpeg_for_ly(img)), 440_000)

        for wt in new_types:
            th = render_widget_thumbnail(wt, theme_name="split_flap", pet_engine=pe, telemetry=tel)
            self.assertEqual(th.size, (320, 160))
        be.close()

    def test_v3_freeform_canvas_and_living_window_backdrop(self) -> None:
        from trofeo_glance.backdrop_engine import BackdropEngine
        from trofeo_glance.config import convert_columns_to_freeform, default_layout

        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="小雨", icon_key="rain", location_source="gps", updated_at=now)
        pe = PetEngine()
        be = BackdropEngine()
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0)

        layers = convert_columns_to_freeform(default_layout())
        self.assertGreaterEqual(len(layers), 3)
        layers[0]["opacity"] = 0.55
        layers[0]["borderless"] = True

        img_rain = render_frame(
            snap,
            theme_name="apple",
            layout_mode="freeform",
            freeform_layers=layers,
            backdrop={"type": "living_window", "style": "city_window", "weather_override": "rain", "time_override": "night", "dim": 0.1},
            backdrop_engine=be,
            pet_engine=pe,
        )
        img_sun = render_frame(
            snap,
            theme_name="apple",
            layout_mode="freeform",
            freeform_layers=layers,
            backdrop={"type": "living_window", "style": "mountain_sea", "weather_override": "sun", "time_override": "sunset", "dim": 0.0},
            backdrop_engine=be,
            pet_engine=pe,
        )
        self.assertEqual(img_rain.size, (WIDTH, HEIGHT))
        self.assertNotEqual(img_rain.tobytes(), img_sun.tobytes())
        be.close()

    def test_v3_scene_engine_rules_and_urgent_banner(self) -> None:
        from trofeo_glance.config import default_scenes
        from trofeo_glance.scene_engine import SceneEngine, UrgentBannerTracker

        scenes = default_scenes()
        rules = [
            {"rule_id": "r_fs", "name": "Game", "enabled": True, "match_type": "fullscreen", "value": "", "target_scene_id": "gaming_hud", "debounce_s": 2.0},
            {"rule_id": "r_mus", "name": "Music", "enabled": True, "match_type": "media_playing", "value": "", "target_scene_id": "music_atmosphere", "debounce_s": 1.0},
        ]
        eng = SceneEngine()
        t0 = 1000.0
        # Debounce prevents premature switch at t0
        sc1, _, rsn1 = eng.evaluate(scenes, rules, "default_work", True, False, {"is_fullscreen": True, "fg_process": "game.exe"}, {"is_playing": False}, None, now_ts=t0)
        self.assertEqual(sc1["scene_id"], "default_work")
        self.assertEqual(rsn1, "debouncing")
        # After 2.5s switches to gaming_hud
        sc2, rid2, _ = eng.evaluate(scenes, rules, "default_work", True, False, {"is_fullscreen": True, "fg_process": "game.exe"}, {"is_playing": False}, None, now_ts=t0 + 2.5)
        self.assertEqual(sc2["scene_id"], "gaming_hud")
        self.assertEqual(rid2, "r_fs")
        # Lock overrides rules
        sc3, _, rsn3 = eng.evaluate(scenes, rules, "default_work", True, True, {"is_fullscreen": True, "fg_process": "game.exe"}, {"is_playing": True}, None, now_ts=t0 + 4.0)
        self.assertEqual(sc3["scene_id"], "default_work")
        self.assertEqual(rsn3, "locked")

        # Urgent AI banner appears on non-agent scene and expires after 5s
        tracker = UrgentBannerTracker()
        ag = AgentState(agent_id="ag1", provider="codex", display_name="Codex", status=AgentStatus.NEEDS_APPROVAL, task_title="auth-fix", important_prompt="Approve rm?")
        b1 = tracker.update([ag], scene_has_agent_stage=False, enabled=True, duration_s=5.0, now_ts=t0)
        self.assertIsNotNone(b1)
        snap = DisplaySnapshot(now_ts=t0 + 1.0, weather=WeatherInfo(), agents=[ag])
        img_banner = render_frame(snap, theme_name="linear", urgent_banner=b1)
        self.assertEqual(img_banner.size, (WIDTH, HEIGHT))
        b_exp = tracker.update([ag], scene_has_agent_stage=False, enabled=True, duration_s=5.0, now_ts=t0 + 5.5)
        self.assertIsNone(b_exp)

    def test_v3_lrc_parser_and_media_service(self) -> None:
        from trofeo_glance.media_audio import MediaAudioService, parse_lrc, resolve_lrc_line

        lrc = "[00:10.00]First line\n[00:15.50][00:25.00]Chorus line\n[00:20.00]Second line"
        entries = parse_lrc(lrc)
        self.assertEqual(len(entries), 4)
        prev_l, cur_l, next_l, prog = resolve_lrc_line(entries, 16.0, offset_ms=0)
        self.assertEqual(prev_l, "First line")
        self.assertEqual(cur_l, "Chorus line")
        self.assertEqual(next_l, "Second line")
        self.assertGreater(prog, 0.0)

        svc = MediaAudioService()
        snap = svc.get()
        self.assertIn("bars", snap)
        self.assertEqual(len(snap["bars"]), 48)

    def test_v3_web_widget_templates(self) -> None:
        from trofeo_glance.web_widget_engine import WEB_WIDGET_TEMPLATES

        for key in ("neon_clock", "starfield_3d", "system_hud", "github_pulse"):
            self.assertIn(key, WEB_WIDGET_TEMPLATES)
            self.assertIn("TROFEO_STATE", WEB_WIDGET_TEMPLATES[key]["html"])

    def test_max_fps_config_and_probe_math(self) -> None:
        from PIL import Image
        from trofeo_glance.config import AppConfig, MAX_DISPLAY_FPS
        from trofeo_glance.web_server import FrameBuffer

        self.assertEqual(MAX_DISPLAY_FPS, 60)
        cfg_max = AppConfig(fps_mode="max", fps=120).sanitized()
        self.assertEqual(cfg_max.fps_mode, "max")
        self.assertEqual(cfg_max.fps, 60)
        cfg_bad = AppConfig(fps_mode="invalid", fps=0).sanitized()
        self.assertEqual(cfg_bad.fps_mode, "max")
        self.assertEqual(cfg_bad.fps, 1)
        cfg_cus = AppConfig(fps_mode="custom", fps=30, smooth_interpolation=False).sanitized()
        self.assertEqual(cfg_cus.fps_mode, "custom")
        self.assertEqual(cfg_cus.fps, 30)
        self.assertFalse(cfg_cus.smooth_interpolation)
        self.assertTrue(cfg_max.smooth_interpolation)

        img = Image.new("RGB", (1920, 462), (24, 36, 56))
        j92 = encode_jpeg_for_ly(img, rotation_deg=180, start_quality=92)
        j76 = encode_jpeg_for_ly(img, rotation_deg=180, start_quality=76)
        self.assertLessEqual(len(j92), 440_000)
        self.assertLessEqual(len(j76), len(j92))

        fb = FrameBuffer()
        snap = DisplaySnapshot(now_ts=time.time(), weather=WeatherInfo(), agents=[])
        fb.update(img, None, snap)
        lazy_jpg = fb.get_jpeg()
        self.assertGreater(len(lazy_jpg), 1000)
        self.assertEqual(fb.get_jpeg(), lazy_jpg)

    def test_animations_never_accelerate_at_high_fps(self) -> None:
        from PIL import Image, ImageDraw
        from trofeo_glance.backdrop_engine import BackdropEngine
        from trofeo_glance.media_audio import MediaAudioService
        from trofeo_glance.pet_engine import _load_pet_from_dir

        # 1. Animated GIF pet honors frame durations regardless of sampling rate
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            gif_frames = []
            for color in ((255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)):
                fr = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
                ImageDraw.Draw(fr).rectangle([4, 4, 28, 28], fill=color)
                gif_frames.append(fr)
            gif_frames[0].save(
                pdir / "pet.gif",
                save_all=True,
                append_images=gif_frames[1:],
                duration=[200, 200, 200],
                loop=0,
            )
            loaded = _load_pet_from_dir("test_gif", pdir)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.frame_durs, [0.2, 0.2, 0.2])

            pe = PetEngine()
            pe._cache["test_gif"] = loaded
            # Smooth interpolation keeps exact 0.6s cycle period while generating intermediate frames
            g0 = pe.get_frame("test_gif", AgentStatus.WORKING, 0.01, 48, smooth=True)
            g_mid = pe.get_frame("test_gif", AgentStatus.WORKING, 0.10, 48, smooth=True)
            g_cycle = pe.get_frame("test_gif", AgentStatus.WORKING, 0.61, 48, smooth=True)
            self.assertIsNotNone(g0)
            self.assertIsNotNone(g_mid)
            self.assertIsNotNone(g_cycle)
            assert g0 is not None and g_mid is not None and g_cycle is not None
            self.assertNotEqual(g0.tobytes(), g_mid.tobytes())
            self.assertEqual(g0.tobytes(), g_cycle.tobytes())

        # 2. Spritesheet pet plays at original 4.0 fps speed with 60 FPS optical-flow smoothing
        pe_futaba = PetEngine()
        futaba = pe_futaba.load_pet("default_futaba")
        self.assertIsNotNone(futaba)
        assert futaba is not None
        self.assertEqual(futaba.fps, 4.0)
        row1_cycle = len(futaba.frames[1]) / futaba.fps

        # With smooth=False, keyframes hold cleanly across 40ms
        d1 = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.01, 100, smooth=False)
        d2 = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.05, 100, smooth=False)
        d3 = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.28, 100, smooth=False)
        assert d1 is not None and d2 is not None and d3 is not None
        self.assertEqual(d1.tobytes(), d2.tobytes())
        self.assertNotEqual(d1.tobytes(), d3.tobytes())

        # With smooth=True, frames interpolate smoothly within 0..0.25s while keeping exact 1.0x cycle
        s_a = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.01, 100, smooth=True)
        s_b = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.07, 100, smooth=True)
        s_c = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.14, 100, smooth=True)
        s_cycle = pe_futaba.get_frame("default_futaba", AgentStatus.WORKING, 0.01 + row1_cycle, 100, smooth=True)
        assert s_a is not None and s_b is not None and s_c is not None and s_cycle is not None
        self.assertEqual(s_a.size, s_b.size)
        self.assertNotEqual(s_a.tobytes(), s_b.tobytes())
        self.assertNotEqual(s_b.tobytes(), s_c.tobytes())
        self.assertEqual(s_a.tobytes(), s_cycle.tobytes())

        # 3. Vinyl phase accumulates only while playing and holds angle on pause (no reset to 0)
        svc = MediaAudioService()
        svc._media["is_playing"] = True
        svc._vinyl_last_mono = time.monotonic() - 0.1
        s1 = svc.get()
        p1 = s1["vinyl_phase_s"]
        self.assertGreater(p1, 0.05)
        svc._media["is_playing"] = False
        svc._vinyl_last_mono = time.monotonic() - 0.1
        s2 = svc.get()
        self.assertAlmostEqual(s2["vinyl_phase_s"], p1, places=5)

        snap = DisplaySnapshot(now_ts=1000.0, weather=WeatherInfo(), agents=[])
        lay = [{"weight": 1.0, "modules": [{"type": "media_vinyl"}]}]
        img_play = render_frame(snap, theme_name="linear", layout=lay, media_state={"title": "A", "artist": "B", "is_playing": True, "vinyl_phase_s": 2.0})
        snap.now_ts = 1005.0
        img_pause = render_frame(snap, theme_name="linear", layout=lay, media_state={"title": "A", "artist": "B", "is_playing": False, "vinyl_phase_s": 2.0})
        self.assertEqual(img_play.tobytes(), img_pause.tobytes())

        # 4. BackdropEngine animated sticker honors exact duration
        be = BackdropEngine()
        be._sticker_anim[("dummy", 64, 64, "contain")] = (
            [Image.new("RGBA", (64, 64), (10, 0, 0, 255)), Image.new("RGBA", (64, 64), (0, 200, 0, 255))],
            [0.25, 0.25],
        )
        fr0 = be._pick_anim_frame(*be._sticker_anim[("dummy", 64, 64, "contain")], now_ts=0.10)
        fr1 = be._pick_anim_frame(*be._sticker_anim[("dummy", 64, 64, "contain")], now_ts=0.35)
        self.assertNotEqual(fr0.tobytes(), fr1.tobytes())
        be.close()

    def test_no_fake_tasks_when_idle(self) -> None:
        from unittest.mock import patch
        from trofeo_glance.collectors.universal import UniversalAgentCollector

        # Running idle IDE process without fresh active log must not fabricate a task
        uc = UniversalAgentCollector()
        with patch("trofeo_glance.collectors.universal.running_process_names", return_value={"code.exe", "cursor.exe"}), \
             patch("trofeo_glance.collectors.universal.running_process_cmdlines", return_value=[]), \
             patch("trofeo_glance.collectors.universal._find_newest_log", return_value=None):
            self.assertEqual(uc.collect(CustomStore(), recent_window_s=1800), [])

        snap = DisplaySnapshot(now_ts=time.time(), weather=WeatherInfo(), agents=[])
        img = render_frame(snap, theme_name="cement_frost")
        self.assertEqual(img.size, (WIDTH, HEIGHT))

    def test_typography_scale_and_bold_adaptive_layout(self) -> None:
        now = time.time()
        demo = build_demo_agents(now=now)[:2]
        wx = WeatherInfo(city="杭州市", temp_c=14.0, temp_min_c=9.0, temp_max_c=17.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now)
        snap = DisplaySnapshot(now_ts=now, weather=wx, agents=demo, active_index=0)
        img_sm = render_frame(snap, theme_name="cement_frost", font_scale=0.8, font_bold=False)
        img_lg = render_frame(snap, theme_name="cement_frost", font_scale=1.35, font_bold=True)
        self.assertEqual(img_sm.size, (WIDTH, HEIGHT))
        self.assertEqual(img_lg.size, (WIDTH, HEIGHT))
        self.assertNotEqual(img_sm.tobytes(), img_lg.tobytes())

        # Per-module override works without errors
        lay = [{"weight": 0.5, "modules": [{"type": "clock_date", "opts": {"font_scale": 1.3, "font_bold": True}}]}, {"weight": 0.5, "modules": [{"type": "weather_gps", "opts": {"font_scale": 0.85}}]}]
        img_mod = render_frame(snap, theme_name="linear", layout=lay)
        self.assertEqual(img_mod.size, (WIDTH, HEIGHT))

    def test_freeform_conversion_includes_draggable_pet_and_clock(self) -> None:
        from trofeo_glance.config import convert_columns_to_freeform, default_layout

        layers = convert_columns_to_freeform(default_layout(), pet_enabled=True, pet_position="agent_br", pet_scale=1.0)
        types = [ly.get("type") for ly in layers]
        self.assertIn("clock_date", types)
        self.assertIn("pet_companion", types)
        pet_ly = next(ly for ly in layers if ly.get("type") == "pet_companion")
        self.assertTrue(pet_ly.get("borderless"))
        self.assertEqual(pet_ly.get("opacity"), 0.0)

        snap = DisplaySnapshot(now_ts=time.time(), weather=WeatherInfo(), agents=[])
        img = render_frame(snap, theme_name="cement_frost", layout_mode="freeform", freeform_layers=layers, pet_engine=PetEngine(), pet_enabled=True)
        self.assertEqual(img.size, (WIDTH, HEIGHT))

    def test_music_auto_switch_rule_and_fallback(self) -> None:
        from trofeo_glance.config import default_scene_rules, default_scenes
        from trofeo_glance.scene_engine import SceneEngine

        rules = default_scene_rules()
        music_rule = next(r for r in rules if r["rule_id"] == "rule_music")
        self.assertTrue(music_rule["enabled"])

        eng = SceneEngine()
        scenes = default_scenes()
        t0 = 2000.0
        # 1. SMTC is_playing triggers music_atmosphere after debounce
        eng.evaluate(scenes, rules, "default_work", True, False, {}, {"is_playing": True, "app_name": "cloudmusic"}, None, now_ts=t0)
        sc, rid, _ = eng.evaluate(scenes, rules, "default_work", True, False, {}, {"is_playing": True, "app_name": "cloudmusic"}, None, now_ts=t0 + 2.0)
        self.assertEqual(sc["scene_id"], "music_atmosphere")
        self.assertEqual(rid, "rule_music")

        # 2. Fallback: music app running + audio RMS signal also triggers music_atmosphere
        eng2 = SceneEngine()
        eng2.evaluate(scenes, rules, "default_work", True, False, {}, {"is_playing": False, "music_app_active": True, "rms": 0.05}, None, now_ts=t0)
        sc2, rid2, _ = eng2.evaluate(scenes, rules, "default_work", True, False, {}, {"is_playing": False, "music_app_active": True, "rms": 0.05}, None, now_ts=t0 + 2.0)
        self.assertEqual(sc2["scene_id"], "music_atmosphere")

    def test_updater_semver_and_ignore_logic(self) -> None:
        from trofeo_glance.updater import UpdateService, is_newer_version, select_platform_asset

        self.assertTrue(is_newer_version("3.1.0", "3.0.0"))
        self.assertFalse(is_newer_version("3.0.0", "3.0.0"))
        self.assertFalse(is_newer_version("2.4.0", "3.0.0"))

        assets = [
            {"name": "TrofeoGlance-v3.1.0-macos-arm64.zip", "browser_download_url": "https://example.com/mac.zip"},
            {"name": "TrofeoGlance-v3.1.0-win64.zip", "browser_download_url": "https://example.com/win.zip"},
        ]
        picked = select_platform_asset(assets)
        self.assertIsNotNone(picked)

        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigManager(Path(td) / "cfg.json")
            upd = UpdateService(cfg)
            upd._state["has_update"] = True
            upd._state["latest_version"] = "3.9.0"
            upd._state["status"] = "available"
            self.assertTrue(upd.get_status()["should_prompt"])
            upd.ignore_version("3.9.0")
            self.assertFalse(upd.get_status()["should_prompt"])

    def test_weather_macos_ip_fallback_and_cache_path(self) -> None:
        from unittest.mock import patch
        from trofeo_glance.weather import _cache_path

        self.assertEqual(_cache_path().name, "weather_cache.json")
        ws = WeatherService()
        with patch("trofeo_glance.weather._http_json", return_value={"success": True, "latitude": 31.23, "longitude": 121.47, "city": "Shanghai"}):
            res = ws._geolocate_ip()
            self.assertIsNotNone(res)
            assert res is not None
            self.assertEqual(res[0], "上海")
            self.assertAlmostEqual(res[1], 31.23, places=2)

    def test_usb_instance_id_and_wake_api(self) -> None:
        from unittest.mock import patch
        from trofeo_glance.usb_ly_driver import WinUsbLyDisplay, device_path_to_instance_id

        dev_path = r"\\?\usb#vid_0416&pid_5408#2025fedfabbf#{3876e417-e089-4bcc-bbf8-47aba55e46fb}"
        self.assertEqual(device_path_to_instance_id(dev_path), r"USB\VID_0416&PID_5408\2025FEDFABBF")
        self.assertEqual(device_path_to_instance_id(""), "")

        drv = WinUsbLyDisplay()
        with patch.object(drv, "connect", return_value=True):
            res = drv.wake_device(allow_os_restart=False)
            self.assertTrue(res["ok"])
            self.assertEqual(res["method"], "soft_reset")

        with patch.object(drv, "connect", return_value=False):
            res2 = drv.wake_device(allow_os_restart=False)
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["method"], "soft_reset")

    def test_daemon_lifecycle_health_and_single_owner_usb(self) -> None:
        import threading
        from unittest.mock import MagicMock
        from trofeo_glance import __version__
        from trofeo_glance.daemon_app import _AsyncUsbPusher
        from trofeo_glance.studio_app import _daemon_needs_restart

        self.assertTrue(_daemon_needs_restart(None, __version__))
        self.assertTrue(_daemon_needs_restart({"version": "2.4.0", "heartbeat_age_s": 0.2}, __version__))
        self.assertTrue(_daemon_needs_restart({"version": __version__, "heartbeat_age_s": 18.0}, __version__))
        self.assertFalse(_daemon_needs_restart({"version": __version__, "heartbeat_age_s": 1.2}, __version__))

        mock_usb = MagicMock()
        mock_usb.connected = False
        mock_usb.measured_usb_fps = 0.0
        mock_usb.wake_device.return_value = {"ok": True, "method": "soft_reset"}
        ev = threading.Event()
        pusher = _AsyncUsbPusher(mock_usb, ev)
        pusher.set_usb_enabled(True)
        res = pusher.run_wake(allow_os_restart=False)
        self.assertTrue(res["ok"])
        mock_usb.wake_device.assert_called_once_with(allow_os_restart=False)
        ev.set()
        pusher.stop()
        mock_usb.close.assert_called()


if __name__ == "__main__":
    unittest.main()
