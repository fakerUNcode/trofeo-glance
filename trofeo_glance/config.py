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


@dataclass
class AppConfig:
    theme: str = "cement_frost"
    rotation: str = "auto"
    brightness: int = 100
    frost_blur: int = 12
    frost_opacity: float = 0.74
    carousel_interval_s: float = 10.0
    urgent_hold_s: float = 15.0
    fps: int = 4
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
        return AppConfig(
            theme=str(self.theme or "cement_frost"),
            rotation=rot,
            brightness=max(10, min(100, int(self.brightness))),
            frost_blur=max(0, min(24, int(self.frost_blur))),
            frost_opacity=max(0.35, min(0.96, float(self.frost_opacity))),
            carousel_interval_s=max(3.0, min(120.0, float(self.carousel_interval_s))),
            urgent_hold_s=max(3.0, min(120.0, float(self.urgent_hold_s))),
            fps=max(1, min(15, int(self.fps))),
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
        with self._lock:
            cur = asdict(self._config)
            for k, v in patch.items():
                if k in cur:
                    if k in ("agent_display", "board_display") and isinstance(v, dict) and isinstance(cur[k], dict):
                        cur[k].update(v)
                    else:
                        cur[k] = v
            self._config = AppConfig(**cur).sanitized()
            self._save_unlocked(self._config)
            return AppConfig(**asdict(self._config))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.get())
