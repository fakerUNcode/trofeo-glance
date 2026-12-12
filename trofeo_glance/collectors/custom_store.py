"""Thread-safe custom agent event & quota store + Glance-style demo data."""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

from ..agent_registry import resolve_agent_spec
from ..models import AgentQuota, AgentState, AgentStatus, QuotaWindow


class CustomStore:
    """In-memory store for webhook/CLI-pushed agents and per-provider quota overrides."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._agents: dict[str, AgentState] = {}
        self._quota_overrides: dict[str, AgentQuota] = {}

    def upsert_agent(self, data: dict[str, Any]) -> AgentState:
        now = time.time()
        raw_hint = str(data.get("provider") or data.get("display_name") or data.get("agent") or "custom")
        spec = resolve_agent_spec(raw_hint)
        provider = spec.provider
        agent_id = str(data.get("agent_id") or data.get("id") or f"ext:{provider}")
        display_name = str(data.get("display_name") or data.get("agent") or spec.display_name)
        raw_status = str(data.get("status") or data.get("state") or "working").lower()
        status_alias = {
            "on_it": "working",
            "running": "working",
            "your_turn": "needs_approval",
            "approval": "needs_approval",
            "over_to_you": "needs_input",
            "question": "needs_input",
            "check": "error",
            "failed": "error",
            "all_set": "done",
            "completed": "done",
            "still_there": "stale",
            "all_quiet": "idle",
        }
        raw_status = status_alias.get(raw_status, raw_status)
        try:
            status = AgentStatus(raw_status)
        except ValueError:
            status = AgentStatus.WORKING

        quota = self._parse_quota_payload(data.get("quota"), provider, now)
        if quota is None:
            from ..quota_engine import resolve_agent_quota

            quota = resolve_agent_quota(provider, self, native_quota=None, now=now)

        with self._lock:
            existing = self._agents.get(agent_id)
            elapsed = data.get("elapsed_s")
            if elapsed is None:
                elapsed = existing.elapsed_s if existing else 0.0
            state = AgentState(
                agent_id=agent_id,
                provider=provider,
                display_name=display_name,
                status=status,
                task_title=str(data.get("task_title") or data.get("title") or "自定义任务"),
                important_prompt=str(data.get("important_prompt") or data.get("prompt") or ""),
                elapsed_s=float(elapsed),
                model_name=str(data.get("model_name") or data.get("model") or ""),
                workspace=str(data.get("workspace") or ""),
                step_count=int(data.get("step_count") or 0),
                current_step_label=str(data.get("current_step_label") or ""),
                recent_steps=[str(x) for x in (data.get("recent_steps") or []) if x],
                quota=quota,
                updated_at=now,
                is_active=bool(data.get("is_active", True)),
            )
            self._agents[agent_id] = state
            return state

    def remove_agent(self, agent_id: str) -> bool:
        with self._lock:
            return self._agents.pop(agent_id, None) is not None

    def set_quota_override(self, provider: str, data: dict[str, Any]) -> AgentQuota:
        now = time.time()
        prov = provider.strip().lower()
        quota = self._parse_quota_payload(data, prov, now)
        if quota is None:
            quota = AgentQuota(has_limit=False, note="无周期限额", source="manual", updated_at=now)
        with self._lock:
            self._quota_overrides[prov] = quota
        return quota

    def get_quota_override(self, provider: str) -> Optional[AgentQuota]:
        with self._lock:
            q = self._quota_overrides.get(provider.lower())
            if q is None:
                return None
            return AgentQuota(
                has_limit=q.has_limit,
                five_hour=QuotaWindow(**q.five_hour.__dict__) if q.five_hour else None,
                weekly=QuotaWindow(**q.weekly.__dict__) if q.weekly else None,
                note=q.note,
                source=q.source,
                updated_at=q.updated_at,
            )

    def _parse_quota_payload(
        self, payload: Any, provider: str, now: float
    ) -> Optional[AgentQuota]:
        if not isinstance(payload, dict):
            return None
        fh_raw = payload.get("five_hour")
        wk_raw = payload.get("weekly")
        fh_rem = payload.get("quota_5h")
        wk_rem = payload.get("quota_7d")

        five_hour = None
        if isinstance(fh_raw, dict):
            five_hour = QuotaWindow(
                label=str(fh_raw.get("label") or "5小时剩余额度"),
                remaining_pct=fh_raw.get("remaining_pct"),
                used_pct=fh_raw.get("used_pct"),
                resets_at_ts=fh_raw.get("resets_at_ts"),
                reset_text=str(fh_raw.get("reset_text") or ""),
            )
        elif fh_rem is not None:
            five_hour = QuotaWindow(
                label="5小时剩余额度",
                remaining_pct=float(fh_rem),
                reset_text=str(payload.get("reset_5h") or ""),
            )

        weekly = None
        if isinstance(wk_raw, dict):
            weekly = QuotaWindow(
                label=str(wk_raw.get("label") or "本周剩余额度"),
                remaining_pct=wk_raw.get("remaining_pct"),
                used_pct=wk_raw.get("used_pct"),
                resets_at_ts=wk_raw.get("resets_at_ts"),
                reset_text=str(wk_raw.get("reset_text") or ""),
            )
        elif wk_rem is not None:
            weekly = QuotaWindow(
                label="本周剩余额度",
                remaining_pct=float(wk_rem),
                reset_text=str(payload.get("reset_7d") or ""),
            )

        has_limit = bool(payload.get("has_limit", five_hour is not None or weekly is not None))
        return AgentQuota(
            has_limit=has_limit,
            five_hour=five_hour,
            weekly=weekly,
            note=str(payload.get("note") or ("订阅周期配额" if has_limit else "无周期限额")),
            source=str(payload.get("source") or f"api:{provider}"),
            updated_at=now,
        )

    def collect(self, recent_window_s: int = 1800) -> list[AgentState]:
        now = time.time()
        with self._lock:
            out: list[AgentState] = []
            for st in list(self._agents.values()):
                if not st.is_active:
                    continue
                if st.status == AgentStatus.DONE and (now - st.updated_at) > recent_window_s:
                    continue
                ov = self.get_quota_override(st.provider)
                if ov is not None:
                    st.quota = ov
                out.append(st)
            return out


def build_demo_agents(now: Optional[float] = None) -> list[AgentState]:
    """Return 3 vivid demo agents demonstrating Glance colors, carousel, and synced quotas."""
    t = now if now is not None else time.time()
    return [
        AgentState(
            agent_id="demo-codex",
            provider="codex",
            display_name="Codex",
            status=AgentStatus.NEEDS_APPROVAL,
            task_title="重构数据库迁移与索引校验脚本",
            important_prompt="请求执行命令：alembic upgrade head，将对 orders 表写入联合索引并校验历史订单分区约束，等待你的批准后继续后续回归测试。",
            elapsed_s=742,
            model_name="gpt-5.3-codex",
            workspace="mlsys-learning-lab",
            step_count=14,
            current_step_label="Step 14 · 审批确认",
            recent_steps=[
                "校验 orders 表联合索引脚本",
                "备份 staging schema 快照",
                "生成 alembic upgrade head 迁移预览",
            ],
            quota=AgentQuota(
                has_limit=True,
                five_hour=QuotaWindow(
                    label="5小时剩余额度",
                    remaining_pct=78.0,
                    resets_at_ts=t + 2 * 3600 + 18 * 60,
                ),
                weekly=QuotaWindow(
                    label="本周剩余额度",
                    remaining_pct=64.0,
                    resets_at_ts=t + 3 * 86400 + 6 * 3600,
                ),
                note="OpenAI Codex 订阅额度",
                source="demo",
                updated_at=t,
            ),
            updated_at=t,
        ),
        AgentState(
            agent_id="demo-antigravity",
            provider="antigravity",
            display_name="Antigravity",
            status=AgentStatus.WORKING,
            task_title="Trofeo Vision 9.16 屏幕渲染管线开发",
            important_prompt="正在验证 0416:5408 WinUSB LY 分片协议校验并渲染水泥白磨砂卡片，已适配 2×2 方形网格与宠物独立自由嵌入。",
            elapsed_s=368,
            model_name="Gemini 4 Neon",
            workspace="liming",
            step_count=28,
            current_step_label="Step 28 · 渲染验证",
            recent_steps=[
                "重构 2×2 自适应网格引擎",
                "新增 5 小时 / 本周额度独立模块",
                "通过 13 项单元与渲染测试",
            ],
            quota=AgentQuota(
                has_limit=False,
                tokens_5h=1_166_888,
                tokens_7d=28_429_946,
                steps_5h=55,
                steps_7d=886,
                note="5h 55步 (1.17M) · 7d 886步 (28.4M)",
                source="本地实测统计",
                updated_at=t,
            ),
            updated_at=t - 2,
        ),
        AgentState(
            agent_id="demo-claude",
            provider="claude",
            display_name="Claude Code",
            status=AgentStatus.DONE,
            task_title="核心 API 网关鉴权测试与回归修复",
            important_prompt="已完成全部 14 项单元测试与类型校验，所有接口零回归通过，可随时合并发布。",
            elapsed_s=1125,
            model_name="claude-sonnet-4.5",
            workspace="api-gateway",
            quota=AgentQuota(
                has_limit=True,
                five_hour=QuotaWindow(
                    label="5小时剩余额度",
                    remaining_pct=91.0,
                    resets_at_ts=t + 4 * 3600 + 5 * 60,
                ),
                weekly=QuotaWindow(
                    label="本周剩余额度",
                    remaining_pct=42.0,
                    resets_at_ts=t + 1 * 86400 + 19 * 3600,
                ),
                note="Claude Max 订阅额度",
                source="demo",
                updated_at=t,
            ),
            updated_at=t - 25,
        ),
    ]
