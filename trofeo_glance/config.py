"""Thread-safe configuration management for Trofeo Glance v2.2."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any


def get_app_data_dir() -> Path:
    """Persist user config/caches alongside writable AppData (Windows) or Application Support (macOS)."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support" / "TrofeoGlance"
        elif os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "TrofeoGlance"
        else:
            base = Path.home() / ".config" / "trofeo-glance"
        base.mkdir(parents=True, exist_ok=True)
        return base
    return Path(__file__).resolve().parent.parent


DEFAULT_CONFIG_PATH = get_app_data_dir() / "config.json"
MAX_DISPLAY_FPS = 60


def default_agent_display() -> dict[str, Any]:
    return {
        "show_brand_icon": True,
        "show_agent_name": True,
        "show_project_name": True,
        "show_chat_title": True,
        "show_status_phrase": True,
        "show_status_badge": True,
        "show_prompt": True,
        "show_recent_steps": True,
        "show_elapsed": True,
        "show_step": False,
        "primary_header": "project",  # project | chat | agent
        "layout_mode": "auto",        # auto | single | split_2
    }


def default_board_display() -> dict[str, Any]:
    return {
        "show_agent_badge": True,
        "show_model": True,
        "show_step": True,
        "show_project": False,
        "show_quota_5h": True,
        "show_quota_7d": True,
        "show_reset_time": True,
    }


def default_layout() -> list[dict[str, Any]]:
    return [
        {
            "id": "col_left",
            "weight": 0.22,
            "modules": [
                {"id": "mod_clock", "type": "clock_date", "icon": "clock", "style": "bar"},
                {"id": "mod_weather", "type": "weather_gps", "icon": "globe", "style": "bar"},
            ],
        },
        {
            "id": "col_center",
            "weight": 0.54,
            "modules": [
                {"id": "mod_agent", "type": "agent_stage", "icon": "sparkle", "style": "bar"},
            ],
        },
        {
            "id": "col_right",
            "weight": 0.24,
            "modules": [
                {"id": "mod_board", "type": "agent_board", "icon": "chart", "style": "bar"},
            ],
        },
    ]


LAYOUT_PRESETS: dict[str, dict[str, Any]] = {
    "classic_3col": {
        "name": "经典三栏",
        "layout": default_layout(),
    },
    "geek_2x2": {
        "name": "极客 2×2",
        "layout": [
            {
                "id": "col_left",
                "weight": 0.21,
                "modules": [
                    {"type": "clock_date", "icon": "clock", "style": "bar"},
                    {"type": "weather_gps", "icon": "globe", "style": "bar"},
                ],
            },
            {
                "id": "col_center",
                "weight": 0.51,
                "modules": [{"type": "agent_stage", "icon": "sparkle", "style": "bar"}],
            },
            {
                "id": "col_right",
                "weight": 0.28,
                "modules": [
                    {"type": "cpu_monitor", "icon": "chip", "style": "ring"},
                    {"type": "memory_monitor", "icon": "ram", "style": "bar"},
                    {"type": "network_speed", "icon": "arrows", "style": "sparkline"},
                    {"type": "gpu_monitor", "icon": "gpu", "style": "ring"},
                ],
            },
        ],
    },
    "dual_board_2x2": {
        "name": "双屏看板",
        "layout": [
            {
                "id": "col_center",
                "weight": 0.54,
                "modules": [{"type": "agent_stage", "icon": "sparkle", "style": "bar"}],
            },
            {
                "id": "col_board",
                "weight": 0.22,
                "modules": [{"type": "agent_board", "icon": "chart", "style": "bar"}],
            },
            {
                "id": "col_quad",
                "weight": 0.24,
                "modules": [
                    {"type": "clock_date", "icon": "clock", "style": "bar"},
                    {"type": "weather_gps", "icon": "globe", "style": "bar"},
                    {"type": "cpu_monitor", "icon": "chip", "style": "ring"},
                    {"type": "memory_monitor", "icon": "ram", "style": "ring"},
                ],
            },
        ],
    },
    "focus_2col": {
        "name": "纯净双栏",
        "layout": [
            {
                "id": "col_left",
                "weight": 0.26,
                "modules": [
                    {"type": "clock_date", "icon": "clock", "style": "bar"},
                    {"type": "weather_gps", "icon": "globe", "style": "bar"},
                ],
            },
            {
                "id": "col_center",
                "weight": 0.74,
                "modules": [{"type": "agent_stage", "icon": "sparkle", "style": "bar"}],
            },
        ],
    },
}


def default_backdrop() -> dict[str, Any]:
    return {
        "type": "theme",          # theme | living_window | media_file | solid
        "style": "city_window",   # city_window | japanese_eaves | mountain_sea
        "weather_override": "auto",
        "time_override": "auto",
        "asset_path": "",
        "color": "#10141E",
        "dim": 0.0,
    }


def _compute_col_mod_rects(x: int, y: int, cw: int, avail_h: int, n_m: int) -> list[tuple[int, int, int, int]]:
    gap = 12
    if n_m <= 1:
        return [(x, y, cw, avail_h)]
    if n_m == 2:
        if cw > avail_h * 1.45:
            hw = (cw - gap) // 2
            return [(x, y, hw, avail_h), (x + hw + gap, y, cw - hw - gap, avail_h)]
        hh = (avail_h - gap) // 2
        return [(x, y, cw, hh), (x, y + hh + gap, cw, avail_h - hh - gap)]
    if n_m == 3:
        if cw >= 320:
            hh = (avail_h - gap) // 2
            hw = (cw - gap) // 2
            return [
                (x, y, cw, hh),
                (x, y + hh + gap, hw, avail_h - hh - gap),
                (x + hw + gap, y + hh + gap, cw - hw - gap, avail_h - hh - gap),
            ]
        rh = (avail_h - 2 * gap) // 3
        return [
            (x, y, cw, rh),
            (x, y + rh + gap, cw, rh),
            (x, y + 2 * (rh + gap), cw, avail_h - 2 * (rh + gap)),
        ]
    hw = (cw - gap) // 2
    hh = (avail_h - gap) // 2
    rw = cw - hw - gap
    bh = avail_h - hh - gap
    return [
        (x, y, hw, hh),
        (x + hw + gap, y, rw, hh),
        (x, y + hh + gap, hw, bh),
        (x + hw + gap, y + hh + gap, rw, bh),
    ]


def convert_columns_to_freeform(
    layout: list[dict[str, Any]],
    *,
    pet_enabled: bool = True,
    pet_position: str = "agent_br",
    pet_anchor: str = "br",
    pet_scale: float = 1.0,
) -> list[dict[str, Any]]:
    """Convert column-based layout into pixel-accurate freeform layers (1920x462) including draggable pet."""
    cols = layout if (isinstance(layout, list) and len(layout) >= 1) else default_layout()
    total_w = sum(max(0.08, float(c.get("weight") or 0.25)) for c in cols)
    pad_x, pad_y, gutter = 18, 16, 16
    avail_w = 1920 - pad_x * 2 - gutter * (len(cols) - 1)
    avail_h = 462 - pad_y * 2
    cur_x = pad_x
    layers: list[dict[str, Any]] = []
    z_idx = 1
    has_pet_layer = False
    for idx_c, col in enumerate(cols):
        w_ratio = max(0.08, float(col.get("weight") or 0.25)) / total_w
        cw = (1920 - pad_x - cur_x) if idx_c == len(cols) - 1 else int(round(avail_w * w_ratio))
        mods = (col.get("modules") or [{"type": "custom_text"}])[:4]
        rects = _compute_col_mod_rects(cur_x, pad_y, cw, avail_h, len(mods))
        for mod, (mx, my, mw, mh) in zip(mods, rects):
            if mod.get("type") == "pet_companion":
                has_pet_layer = True
            layer = deepcopy(mod)
            layer.setdefault("id", f"layer_{z_idx}_{mod.get('type', 'mod')}")
            layer["x"] = int(mx)
            layer["y"] = int(my)
            layer["w"] = int(mw)
            layer["h"] = int(mh)
            layer["z"] = z_idx
            layer["opacity"] = 1.0
            layer["borderless"] = False
            layers.append(layer)
            z_idx += 1
        cur_x += cw + gutter

    if pet_enabled and pet_position != "hidden" and not has_pet_layer:
        pw = int(round(170 * max(0.6, min(1.5, float(pet_scale or 1.0)))))
        ph = int(round(170 * max(0.6, min(1.5, float(pet_scale or 1.0)))))
        px = 1920 - pad_x - pw - 16
        py = 462 - pad_y - ph - 8
        for ly in layers:
            if ly.get("type") == "agent_stage" and pet_position in ("agent_br", "col:1"):
                px = int(ly["x"] + ly["w"] - pw - 12)
                py = int(ly["y"] + ly["h"] - ph - 8)
                break
            if ly.get("type") == "agent_board" and pet_position == "board_br":
                px = int(ly["x"] + ly["w"] - pw - 12)
                py = int(ly["y"] + ly["h"] - ph - 8)
                break
            if ly.get("type") == "clock_date" and pet_position in ("clock_br", "col:0"):
                px = int(ly["x"] + ly["w"] - pw - 12)
                py = int(ly["y"] + ly["h"] - ph - 8)
                break
        if pet_anchor in ("bl", "tl"):
            px = max(pad_x, px - 180)
        if pet_anchor in ("tr", "tl"):
            py = max(pad_y, py - 180)
        layers.append(
            {
                "id": "layer_pet_free",
                "type": "pet_companion",
                "x": max(0, min(1920 - pw, px)),
                "y": max(0, min(462 - ph, py)),
                "w": pw,
                "h": ph,
                "z": 99,
                "opacity": 0.0,
                "borderless": True,
                "opts": {"show_card": False, "show_name": False},
            }
        )
    return layers


def default_scenes() -> list[dict[str, Any]]:
    return [
        {
            "scene_id": "default_work",
            "name": "AI 工作台",
            "theme": "cement_frost",
            "layout_mode": "columns",
            "layout": default_layout(),
            "freeform_layers": [],
            "backdrop": default_backdrop(),
            "frost_blur": 12,
            "frost_opacity": 0.74,
            "pet_enabled": True,
            "pet_id": "default_futaba",
            "pet_position": "agent_br",
            "pet_anchor": "br",
            "pet_scale": 1.0,
            "target_fps": MAX_DISPLAY_FPS,
        },
        {
            "scene_id": "music_atmosphere",
            "name": "黑胶歌词频谱",
            "theme": "linear",
            "layout_mode": "columns",
            "layout": [
                {"id": "col_music_l", "weight": 0.22, "modules": [{"type": "clock_date", "icon": "clock", "style": "centered"}, {"type": "weather_gps", "icon": "globe", "style": "compact"}]},
                {"id": "col_music_c", "weight": 0.78, "modules": [{"type": "media_stage", "icon": "music", "style": "standard"}]},
            ],
            "freeform_layers": [],
            "backdrop": {"type": "living_window", "style": "city_window", "weather_override": "auto", "time_override": "night", "asset_path": "", "color": "#0F172A", "dim": 0.25},
            "frost_blur": 12,
            "frost_opacity": 0.64,
            "pet_enabled": True,
            "pet_id": "default_futaba",
            "pet_position": "col:0",
            "pet_anchor": "br",
            "pet_scale": 0.85,
            "target_fps": MAX_DISPLAY_FPS,
        },
        {
            "scene_id": "living_rain_window",
            "name": "天气昼夜全景窗",
            "theme": "apple",
            "layout_mode": "freeform",
            "layout": default_layout(),
            "freeform_layers": [
                {"id": "lw_bg", "type": "living_window", "x": 16, "y": 14, "w": 1888, "h": 434, "z": 1, "opacity": 1.0, "borderless": False, "opts": {"style": "city_window", "show_badge": True, "show_pet": True}},
                {"id": "lw_clk", "type": "clock_date", "x": 38, "y": 30, "w": 360, "h": 170, "z": 2, "opacity": 0.68, "borderless": False, "style": "minimal", "opts": {"show_seconds": True, "show_usb_dot": False}},
                {"id": "lw_wx", "type": "weather_gps", "x": 38, "y": 212, "w": 360, "h": 212, "z": 2, "opacity": 0.68, "borderless": False, "style": "standard"},
            ],
            "backdrop": {"type": "living_window", "style": "city_window", "weather_override": "auto", "time_override": "auto", "asset_path": "", "color": "#10141E", "dim": 0.08},
            "frost_blur": 10,
            "frost_opacity": 0.66,
            "pet_enabled": True,
            "pet_id": "default_futaba",
            "pet_position": "dedicated",
            "pet_anchor": "br",
            "pet_scale": 1.0,
            "target_fps": MAX_DISPLAY_FPS,
        },
        {
            "scene_id": "split_flap_station",
            "name": "机场翻牌 · 电车报站",
            "theme": "split_flap",
            "layout_mode": "columns",
            "layout": [
                {"id": "col_sf_1", "weight": 0.52, "modules": [{"type": "split_flap_board", "icon": "clock", "style": "departure"}]},
                {"id": "col_sf_2", "weight": 0.48, "modules": [{"type": "transit_line_bar", "icon": "bolt", "style": "yamanote"}]},
            ],
            "freeform_layers": [],
            "backdrop": default_backdrop(),
            "frost_blur": 8,
            "frost_opacity": 0.86,
            "pet_enabled": False,
            "pet_id": "default_futaba",
            "pet_position": "hidden",
            "pet_anchor": "br",
            "pet_scale": 1.0,
            "target_fps": MAX_DISPLAY_FPS,
        },
        {
            "scene_id": "gaming_hud",
            "name": "游戏性能仪表",
            "theme": "vercel",
            "layout_mode": "columns",
            "layout": [
                {"id": "col_g_1", "weight": 0.24, "modules": [{"type": "clock_date", "icon": "clock", "style": "minimal"}, {"type": "audio_spectrum", "icon": "pulse", "style": "mirror"}]},
                {"id": "col_g_2", "weight": 0.76, "modules": [{"type": "gpu_monitor", "icon": "gpu", "style": "ring"}, {"type": "cpu_monitor", "icon": "chip", "style": "sparkline"}, {"type": "memory_monitor", "icon": "ram", "style": "ring"}, {"type": "network_speed", "icon": "arrows", "style": "standard"}]},
            ],
            "freeform_layers": [],
            "backdrop": default_backdrop(),
            "frost_blur": 8,
            "frost_opacity": 0.82,
            "pet_enabled": False,
            "pet_id": "default_futaba",
            "pet_position": "hidden",
            "pet_anchor": "br",
            "pet_scale": 1.0,
            "target_fps": MAX_DISPLAY_FPS,
        },
        {
            "scene_id": "freeform_lab",
            "name": "自由画布实验室",
            "theme": "linear",
            "layout_mode": "freeform",
            "layout": default_layout(),
            "freeform_layers": [
                {"id": "ff_web", "type": "web_widget", "x": 18, "y": 16, "w": 620, "h": 430, "z": 1, "opacity": 0.95, "borderless": False, "opts": {"mode": "template", "template": "starfield_3d", "refresh_ms": 500}},
                {"id": "ff_ag", "type": "agent_stage", "x": 654, "y": 16, "w": 840, "h": 310, "z": 2, "opacity": 0.85, "borderless": False},
                {"id": "ff_spec", "type": "audio_spectrum", "x": 654, "y": 338, "w": 840, "h": 108, "z": 2, "opacity": 0.80, "borderless": False, "style": "bars"},
                {"id": "ff_q5", "type": "quota_5h", "x": 1510, "y": 16, "w": 392, "h": 208, "z": 2, "opacity": 0.86, "borderless": False, "style": "ring", "provider": "auto"},
                {"id": "ff_q7", "type": "quota_7d", "x": 1510, "y": 238, "w": 392, "h": 208, "z": 2, "opacity": 0.86, "borderless": False, "style": "ring", "provider": "auto"},
            ],
            "backdrop": {"type": "solid", "style": "city_window", "weather_override": "auto", "time_override": "auto", "asset_path": "", "color": "#090D16", "dim": 0.0},
            "frost_blur": 12,
            "frost_opacity": 0.80,
            "pet_enabled": True,
            "pet_id": "default_futaba",
            "pet_position": "agent_br",
            "pet_anchor": "br",
            "pet_scale": 0.9,
            "target_fps": MAX_DISPLAY_FPS,
        },
    ]


def default_scene_rules() -> list[dict[str, Any]]:
    return [
        {
            "rule_id": "rule_music",
            "name": "播放音乐切黑胶频谱",
            "enabled": True,
            "match_type": "media_playing",
            "value": "",
            "target_scene_id": "music_atmosphere",
            "debounce_s": 1.5,
        },
        {
            "rule_id": "rule_fullscreen",
            "name": "全屏游戏切性能仪表",
            "enabled": False,
            "match_type": "fullscreen",
            "value": "",
            "target_scene_id": "gaming_hud",
            "debounce_s": 2.5,
        },
        {
            "rule_id": "rule_idle",
            "name": "闲置 5 分钟切全景窗",
            "enabled": False,
            "match_type": "idle",
            "value": "300",
            "target_scene_id": "living_rain_window",
            "debounce_s": 2.0,
        },
        {
            "rule_id": "rule_ide",
            "name": "编程工具切 AI 工作台",
            "enabled": False,
            "match_type": "process",
            "value": "antigravity.exe,code.exe,cursor.exe,codex.exe",
            "target_scene_id": "default_work",
            "debounce_s": 2.0,
        },
    ]


@dataclass
class AppConfig:
    theme: str = "cement_frost"
    rotation: str = "auto"
    brightness: int = 100
    frost_blur: int = 12
    frost_opacity: float = 0.74
    carousel_interval_s: float = 10.0
    urgent_hold_s: float = 15.0
    fps_mode: str = "max"  # max | custom
    fps: int = MAX_DISPLAY_FPS
    smooth_interpolation: bool = True
    font_scale: float = 1.0
    font_bold: bool = False
    auto_check_updates: bool = True
    ignored_update_version: str = ""
    weather_city: str = ""
    weather_lat: float | None = None
    weather_lon: float | None = None
    http_host: str = "127.0.0.1"
    http_port: int = 8765
    usb_enabled: bool = True
    demo_mode: bool = False
    active_recent_window_s: int = 1800
    pet_enabled: bool = True
    pet_id: str = "default_futaba"
    pet_position: str = "agent_br"
    pet_anchor: str = "br"  # br | bl | tr | tl | center
    pet_scale: float = 1.0
    agent_display: dict[str, Any] = field(default_factory=default_agent_display)
    board_display: dict[str, Any] = field(default_factory=default_board_display)
    layout: list[dict[str, Any]] = field(default_factory=default_layout)
    layout_mode: str = "columns"
    freeform_layers: list[dict[str, Any]] = field(default_factory=list)
    backdrop: dict[str, Any] = field(default_factory=default_backdrop)
    scenes: list[dict[str, Any]] = field(default_factory=default_scenes)
    active_scene_id: str = "default_work"
    auto_scene_enabled: bool = True
    scene_locked: bool = False
    scene_rules: list[dict[str, Any]] = field(default_factory=default_scene_rules)
    urgent_banner_enabled: bool = True
    urgent_banner_duration_s: float = 5.0
    media_lyrics_online: bool = True
    media_lyrics_offset_ms: int = 0
    quota_budgets: dict[str, dict[str, int]] = field(default_factory=dict)
    widget_prefs: dict[str, Any] = field(
        default_factory=lambda: {
            "pomodoro_min": 25,
            "countdown_title": "项目里程碑",
            "countdown_date": "2026-12-31",
            "world_city": "Tokyo",
            "world_tz_offset": 9,
            "todo_items": ["检查集成测试覆盖率", "发布 Trofeo Glance v2.2"],
            "custom_note": "Keep shipping with clarity.",
            "stock_symbol": "NVDA / BTC",
        }
    )

    def sanitized(self) -> "AppConfig":
        rot = str(self.rotation).lower()
        if rot not in ("auto", "0", "90", "180", "270"):
            rot = "auto"
        valid_pos = ("dedicated", "agent_br", "board_br", "clock_br", "col:0", "col:1", "col:2", "col:3", "hidden")
        pos = self.pet_position if self.pet_position in valid_pos else "agent_br"
        anc = self.pet_anchor if self.pet_anchor in ("br", "bl", "tr", "tl", "center") else "br"
        lay = self.layout if (isinstance(self.layout, list) and len(self.layout) >= 1) else default_layout()
        ag_disp = default_agent_display()
        if isinstance(self.agent_display, dict):
            ag_disp.update(self.agent_display)
        bd_disp = default_board_display()
        if isinstance(self.board_display, dict):
            bd_disp.update(self.board_display)
        lmode = "freeform" if str(self.layout_mode).lower() == "freeform" else "columns"
        ff_layers = deepcopy(self.freeform_layers) if isinstance(self.freeform_layers, list) else []
        bdrop = default_backdrop()
        if isinstance(self.backdrop, dict):
            bdrop.update(self.backdrop)
        sc_list = deepcopy(self.scenes) if (isinstance(self.scenes, list) and len(self.scenes) >= 1) else default_scenes()
        for sc in sc_list:
            if isinstance(sc, dict):
                try:
                    tf = int(sc.get("target_fps") or MAX_DISPLAY_FPS)
                except (TypeError, ValueError):
                    tf = MAX_DISPLAY_FPS
                sc["target_fps"] = max(1, min(MAX_DISPLAY_FPS, tf))
        sc_ids = [str(s.get("scene_id") or "") for s in sc_list if isinstance(s, dict) and s.get("scene_id")]
        act_sid = str(self.active_scene_id or "default_work")
        if act_sid not in sc_ids and sc_ids:
            act_sid = sc_ids[0]
        rules = deepcopy(self.scene_rules) if isinstance(self.scene_rules, list) else default_scene_rules()
        fmode = str(getattr(self, "fps_mode", "max") or "max").lower()
        if fmode not in ("max", "custom"):
            fmode = "max"
        return AppConfig(
            theme=str(self.theme or "cement_frost"),
            rotation=rot,
            brightness=max(10, min(100, int(self.brightness))),
            frost_blur=max(0, min(24, int(self.frost_blur))),
            frost_opacity=max(0.35, min(0.96, float(self.frost_opacity))),
            carousel_interval_s=max(3.0, min(120.0, float(self.carousel_interval_s))),
            urgent_hold_s=max(3.0, min(120.0, float(self.urgent_hold_s))),
            fps_mode=fmode,
            fps=max(1, min(MAX_DISPLAY_FPS, int(self.fps))),
            smooth_interpolation=bool(getattr(self, "smooth_interpolation", True)),
            font_scale=max(0.75, min(1.50, round(float(getattr(self, "font_scale", 1.0) or 1.0), 2))),
            font_bold=bool(getattr(self, "font_bold", False)),
            auto_check_updates=bool(getattr(self, "auto_check_updates", True)),
            ignored_update_version=str(getattr(self, "ignored_update_version", "") or "").strip(),
            weather_city=str(self.weather_city or "").strip(),
            weather_lat=self.weather_lat,
            weather_lon=self.weather_lon,
            http_host=str(self.http_host or "127.0.0.1"),
            http_port=max(1024, min(65535, int(self.http_port))),
            usb_enabled=bool(self.usb_enabled),
            demo_mode=bool(self.demo_mode),
            active_recent_window_s=max(60, min(86400, int(self.active_recent_window_s))),
            pet_enabled=bool(self.pet_enabled) and pos != "hidden",
            pet_id=str(self.pet_id or "default_futaba"),
            pet_position=pos,
            pet_anchor=anc,
            pet_scale=max(0.5, min(1.6, float(self.pet_scale))),
            agent_display=ag_disp,
            board_display=bd_disp,
            layout=deepcopy(lay),
            layout_mode=lmode,
            freeform_layers=ff_layers,
            backdrop=bdrop,
            scenes=sc_list,
            active_scene_id=act_sid,
            auto_scene_enabled=bool(self.auto_scene_enabled),
            scene_locked=bool(self.scene_locked),
            scene_rules=rules,
            urgent_banner_enabled=bool(self.urgent_banner_enabled),
            urgent_banner_duration_s=max(2.0, min(30.0, float(self.urgent_banner_duration_s))),
            media_lyrics_online=bool(self.media_lyrics_online),
            media_lyrics_offset_ms=max(-30000, min(30000, int(self.media_lyrics_offset_ms))),
            quota_budgets=deepcopy(self.quota_budgets) if isinstance(self.quota_budgets, dict) else {},
            widget_prefs=deepcopy(self.widget_prefs) if isinstance(self.widget_prefs, dict) else {},
        )


class ConfigManager:
    """Thread-safe configuration store with mtime hot-reload support."""

    def __init__(self, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._last_mtime: float = 0.0
        self._config = self._load()

    def _load(self) -> AppConfig:
        if self._path.exists():
            try:
                self._last_mtime = self._path.stat().st_mtime
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    valid = {k: v for k, v in raw.items() if k in AppConfig.__dataclass_fields__}
                    return AppConfig(**valid).sanitized()
            except Exception:
                pass
        cfg = AppConfig().sanitized()
        self._save_unlocked(cfg)
        return cfg

    def _save_unlocked(self, cfg: AppConfig) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(asdict(cfg), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._last_mtime = self._path.stat().st_mtime
        except Exception:
            pass

    def reload_if_changed(self) -> bool:
        with self._lock:
            if not self._path.exists():
                return False
            try:
                mt = self._path.stat().st_mtime
            except OSError:
                return False
            if mt > self._last_mtime + 1e-6:
                self._config = self._load()
                return True
            return False

    def get(self) -> AppConfig:
        with self._lock:
            return AppConfig(**asdict(self._config))

    def update(self, patch: dict[str, Any]) -> AppConfig:
        _SCENE_MIRROR_KEYS = (
            "theme",
            "layout",
            "layout_mode",
            "freeform_layers",
            "backdrop",
            "frost_blur",
            "frost_opacity",
            "pet_enabled",
            "pet_id",
            "pet_position",
            "pet_anchor",
            "pet_scale",
        )
        with self._lock:
            cur = asdict(self._config)
            for k, v in patch.items():
                if k in cur:
                    if k in ("agent_display", "board_display", "backdrop") and isinstance(v, dict) and isinstance(cur[k], dict):
                        cur[k].update(v)
                    else:
                        cur[k] = v

            # Keep the active scene synchronized when editing top-level canvas/theme/backdrop
            if "scenes" not in patch:
                act_id = str(cur.get("active_scene_id") or "")
                for sc in cur.get("scenes") or []:
                    if isinstance(sc, dict) and sc.get("scene_id") == act_id:
                        for mk in _SCENE_MIRROR_KEYS:
                            if mk in patch:
                                sc[mk] = deepcopy(cur[mk])
                        break

            self._config = AppConfig(**cur).sanitized()
            self._save_unlocked(self._config)
            return AppConfig(**asdict(self._config))

    def activate_scene(self, scene_id: str, lock: bool | None = None) -> AppConfig:
        with self._lock:
            cur = asdict(self._config)
            target = next(
                (sc for sc in (cur.get("scenes") or []) if isinstance(sc, dict) and sc.get("scene_id") == scene_id),
                None,
            )
            if target is not None:
                cur["active_scene_id"] = scene_id
                for k in (
                    "theme",
                    "layout",
                    "layout_mode",
                    "freeform_layers",
                    "backdrop",
                    "frost_blur",
                    "frost_opacity",
                    "pet_enabled",
                    "pet_id",
                    "pet_position",
                    "pet_anchor",
                    "pet_scale",
                ):
                    if k in target:
                        cur[k] = deepcopy(target[k])
            if lock is not None:
                cur["scene_locked"] = bool(lock)
            self._config = AppConfig(**cur).sanitized()
            self._save_unlocked(self._config)
            return AppConfig(**asdict(self._config))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.get())
