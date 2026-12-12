"""AgentAggregator & priority-aware carousel state machine."""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from ..config import ConfigManager
from ..models import AgentState, AgentStatus
from .antigravity import AntigravityCollector
from .cli_agents import ClaudeCodeCollector, GeminiCliCollector
from .codex import CodexCollector
from .custom_store import CustomStore, build_demo_agents
from .universal import UniversalAgentCollector

log = logging.getLogger(__name__)


class AgentAggregator:
    """Polls local agents and manages smart priority-interrupt carousel."""

    def __init__(self, config_mgr: ConfigManager) -> None:
        self._cfg = config_mgr
        self._lock = threading.RLock()
        self.custom_store = CustomStore()
        self._collectors = (
            AntigravityCollector(),
            CodexCollector(),
            ClaudeCodeCollector(),
            GeminiCliCollector(),
            UniversalAgentCollector(),
        )
        self._agents: list[AgentState] = []
        self._active_id: Optional[str] = None
        self._last_switch_ts: float = time.time()
        self._hold_until_ts: float = 0.0
        self._prev_urgent_ids: set[str] = set()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self.poll_once()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="agent-aggregator", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                log.debug("Agent poll error: %s", exc)
            self._stop.wait(1.5)

    def poll_once(self) -> list[AgentState]:
        cfg = self._cfg.get()
        now = time.time()
        if cfg.demo_mode:
            collected = build_demo_agents(now=now)
        else:
            collected = []
            collected.extend(self.custom_store.collect(cfg.active_recent_window_s))
            for col in self._collectors:
                try:
                    collected.extend(col.collect(self.custom_store, cfg.active_recent_window_s))
                except Exception as exc:
                    log.debug("Collector %s error: %s", type(col).__name__, exc)

        # Deduplicate by agent_id and sort by Glance urgency then recency
        by_id: dict[str, AgentState] = {}
        for st in collected:
            by_id[st.agent_id] = st
        ordered = sorted(
            by_id.values(),
            key=lambda a: (a.status.priority, a.updated_at),
            reverse=True,
        )

        with self._lock:
            self._agents = ordered
            urgent_now = {a.agent_id for a in ordered if a.status.is_urgent}
            newly_urgent = urgent_now - self._prev_urgent_ids
            self._prev_urgent_ids = urgent_now

            if newly_urgent:
                # Immediately focus highest-priority newly urgent agent
                for a in ordered:
                    if a.agent_id in newly_urgent:
                        self._active_id = a.agent_id
                        self._last_switch_ts = now
                        self._hold_until_ts = now + cfg.urgent_hold_s
                        break
            elif ordered:
                ids = [a.agent_id for a in ordered]
                if self._active_id not in ids:
                    self._active_id = ids[0]
                    self._last_switch_ts = now
            else:
                self._active_id = None
        return ordered

    def get_carousel_state(self, now: Optional[float] = None) -> tuple[list[AgentState], int, float]:
        """Advance carousel if interval elapsed, returning (agents, active_index, progress 0..1)."""
        cfg = self._cfg.get()
        t = now if now is not None else time.time()
        with self._lock:
            if not self._agents:
                return [], 0, 0.0
            n = len(self._agents)
            ids = [a.agent_id for a in self._agents]
            idx = ids.index(self._active_id) if self._active_id in ids else 0

            if n == 1:
                return list(self._agents), 0, 0.0

            interval = cfg.carousel_interval_s
            if t >= self._hold_until_ts and (t - self._last_switch_ts) >= interval:
                idx = (idx + 1) % n
                self._active_id = self._agents[idx].agent_id
                self._last_switch_ts = t

            progress = max(0.0, min(1.0, (t - self._last_switch_ts) / interval))
            return list(self._agents), idx, progress

    def step(self, delta: int) -> int:
        """Manually move carousel forward (+1) or backward (-1)."""
        now = time.time()
        with self._lock:
            if not self._agents:
                return 0
            ids = [a.agent_id for a in self._agents]
            idx = ids.index(self._active_id) if self._active_id in ids else 0
            idx = (idx + delta) % len(self._agents)
            self._active_id = self._agents[idx].agent_id
            self._last_switch_ts = now
            self._hold_until_ts = now + 3.0
            return idx

    def select(self, agent_id: str) -> bool:
        now = time.time()
        with self._lock:
            for a in self._agents:
                if a.agent_id == agent_id:
                    self._active_id = agent_id
                    self._last_switch_ts = now
                    self._hold_until_ts = now + 5.0
                    return True
            return False
