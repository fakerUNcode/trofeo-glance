"""Core data models for Trofeo Glance."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Optional


class AgentStatus(str, Enum):
    """Glance-inspired agent workflow states."""

    WORKING = "working"
    NEEDS_APPROVAL = "needs_approval"
    NEEDS_INPUT = "needs_input"
    ERROR = "error"
    DONE = "done"
    STALE = "stale"
    IDLE = "idle"

    @property
    def priority(self) -> int:
        return _STATUS_PRIORITY[self]

    @property
    def glance_phrase(self) -> str:
        return _GLANCE_PHRASES[self]

    @property
    def zh_label(self) -> str:
        return _ZH_LABELS[self]

    @property
    def is_urgent(self) -> bool:
        return self in (
            AgentStatus.NEEDS_APPROVAL,
            AgentStatus.NEEDS_INPUT,
            AgentStatus.ERROR,
        )


_STATUS_PRIORITY: dict[AgentStatus, int] = {
    AgentStatus.NEEDS_APPROVAL: 100,
    AgentStatus.NEEDS_INPUT: 95,
    AgentStatus.ERROR: 90,
    AgentStatus.WORKING: 70,
    AgentStatus.STALE: 50,
    AgentStatus.DONE: 30,
    AgentStatus.IDLE: 0,
}

_GLANCE_PHRASES: dict[AgentStatus, str] = {
    AgentStatus.WORKING: "on it.",
    AgentStatus.NEEDS_APPROVAL: "your turn.",
    AgentStatus.NEEDS_INPUT: "over to you.",
    AgentStatus.ERROR: "check.",
    AgentStatus.DONE: "all set.",
    AgentStatus.STALE: "still there?",
    AgentStatus.IDLE: "all quiet.",
}

_ZH_LABELS: dict[AgentStatus, str] = {
    AgentStatus.WORKING: "进行中",
    AgentStatus.NEEDS_APPROVAL: "等你批准",
    AgentStatus.NEEDS_INPUT: "等你回复",
    AgentStatus.ERROR: "需要检查",
    AgentStatus.DONE: "已完成",
    AgentStatus.STALE: "暂无动静",
    AgentStatus.IDLE: "待命中",
}


def format_reset_countdown(resets_at_ts: Optional[float], now_ts: Optional[float] = None) -> str:
    """Format a reset timestamp as concise Chinese countdown text."""
    if resets_at_ts is None:
        return ""
    now = now_ts if now_ts is not None else time.time()
    delta = max(0, int(resets_at_ts - now))
    if delta <= 0:
        return "即将重置"
    days, rem = divmod(delta, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}天 {hours}时 后重置"
    if hours > 0:
        return f"{hours}h {minutes:02d}m 后重置"
    return f"{max(1, minutes)}m 后重置"


def format_elapsed(seconds: float) -> str:
    """Format elapsed duration like Glance ('6m so far' / '1h 12m so far')."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s so far"
    mins = s // 60
    if mins < 60:
        return f"{mins}m so far"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {rem_m:02d}m so far"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h so far"


@dataclass
class QuotaWindow:
    """A single rate-limit window (e.g. 5-hour or 7-day weekly)."""

    label: str
    remaining_pct: Optional[float] = None
    used_pct: Optional[float] = None
    resets_at_ts: Optional[float] = None
    reset_text: str = ""

    def resolved_remaining(self) -> Optional[float]:
        if self.remaining_pct is not None:
            return max(0.0, min(100.0, float(self.remaining_pct)))
        if self.used_pct is not None:
            return max(0.0, min(100.0, 100.0 - float(self.used_pct)))
        return None

    def resolved_reset_text(self, now_ts: Optional[float] = None) -> str:
        if self.resets_at_ts is not None:
            return format_reset_countdown(self.resets_at_ts, now_ts)
        return self.reset_text or "重置时间未知"

    def to_dict(self, now_ts: Optional[float] = None) -> dict:
        return {
            "label": self.label,
            "remaining_pct": self.resolved_remaining(),
            "used_pct": self.used_pct,
            "resets_at_ts": self.resets_at_ts,
            "reset_text": self.resolved_reset_text(now_ts),
        }


@dataclass
class AgentQuota:
    """Quota & real consumption snapshot paired with an agent."""

    has_limit: bool = False
    five_hour: Optional[QuotaWindow] = None
    weekly: Optional[QuotaWindow] = None
    tokens_5h: int = 0
    tokens_7d: int = 0
    steps_5h: int = 0
    steps_7d: int = 0
    is_official: bool = False
    note: str = ""
    source: str = ""
    updated_at: float = field(default_factory=time.time)

    def to_dict(self, now_ts: Optional[float] = None) -> dict:
        return {
            "has_limit": self.has_limit,
            "five_hour": self.five_hour.to_dict(now_ts) if self.five_hour else None,
            "weekly": self.weekly.to_dict(now_ts) if self.weekly else None,
            "tokens_5h": self.tokens_5h,
            "tokens_7d": self.tokens_7d,
            "steps_5h": self.steps_5h,
            "steps_7d": self.steps_7d,
            "is_official": self.is_official,
            "note": self.note,
            "source": self.source,
            "updated_at": self.updated_at,
        }


@dataclass
class AgentState:
    """Normalized state of one running or recently active AI agent."""

    agent_id: str
    provider: str
    display_name: str
    status: AgentStatus = AgentStatus.IDLE
    task_title: str = ""
    important_prompt: str = ""
    elapsed_s: float = 0.0
    model_name: str = ""
    workspace: str = ""
    step_count: int = 0
    current_step_label: str = ""
    recent_steps: list[str] = field(default_factory=list)
    quota: AgentQuota = field(default_factory=AgentQuota)
    updated_at: float = field(default_factory=time.time)
    is_active: bool = True

    def to_dict(self, now_ts: Optional[float] = None) -> dict:
        return {
            "agent_id": self.agent_id,
            "provider": self.provider,
            "display_name": self.display_name,
            "status": self.status.value,
            "glance_phrase": self.status.glance_phrase,
            "zh_label": self.status.zh_label,
            "task_title": self.task_title,
            "important_prompt": self.important_prompt,
            "elapsed_s": self.elapsed_s,
            "model_name": self.model_name,
            "workspace": self.workspace,
            "step_count": self.step_count,
            "current_step_label": self.current_step_label,
            "recent_steps": list(self.recent_steps),
            "quota": self.quota.to_dict(now_ts),
            "updated_at": self.updated_at,
            "is_active": self.is_active,
        }


@dataclass
class WeatherInfo:
    """Local weather summary for the left card."""

    city: str = "定位中"
    temp_c: Optional[float] = None
    feels_like_c: Optional[float] = None
    temp_min_c: Optional[float] = None
    temp_max_c: Optional[float] = None
    condition_code: int = 0
    condition_zh: str = "加载中"
    icon_key: str = "partly_cloudy"
    location_source: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "city": self.city,
            "temp_c": self.temp_c,
            "feels_like_c": self.feels_like_c,
            "temp_min_c": self.temp_min_c,
            "temp_max_c": self.temp_max_c,
            "condition_code": self.condition_code,
            "condition_zh": self.condition_zh,
            "icon_key": self.icon_key,
            "location_source": self.location_source,
            "updated_at": self.updated_at,
        }


@dataclass
class DisplaySnapshot:
    """Full snapshot rendered into a 1920x462 frame and exposed over HTTP."""

    now_ts: float
    weather: WeatherInfo
    agents: list[AgentState]
    active_index: int = 0
    carousel_progress: float = 0.0
    usb_connected: bool = False
    usb_status_text: str = "未连接"
    demo_mode: bool = False

    @property
    def current_agent(self) -> Optional[AgentState]:
        if not self.agents:
            return None
        idx = self.active_index % len(self.agents)
        return self.agents[idx]

    def to_dict(self) -> dict:
        return {
            "now_ts": self.now_ts,
            "weather": self.weather.to_dict(),
            "agents": [a.to_dict(self.now_ts) for a in self.agents],
            "active_index": self.active_index,
            "carousel_progress": self.carousel_progress,
            "usb_connected": self.usb_connected,
            "usb_status_text": self.usb_status_text,
            "demo_mode": self.demo_mode,
        }
