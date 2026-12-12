"""Universal adaptive collector for all 32+ Glance-supported agents."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Optional

from ..agent_registry import AGENT_REGISTRY, AgentSpec, expand_log_dir
from ..models import AgentQuota, AgentState, AgentStatus
from ..quota_engine import parse_rate_limits_dict, resolve_agent_quota
from .custom_store import CustomStore
from .utils import (
    clean_prompt_text,
    running_process_cmdlines,
    running_process_names,
    tail_lines,
)

_DEDICATED_PROVIDERS = frozenset({"antigravity", "codex", "claude", "gemini"})


def _find_newest_log(spec: AgentSpec, recent_window_s: int, now: float) -> Optional[Path]:
    newest_path: Optional[Path] = None
    newest_mtime = 0.0
    for raw_dir in spec.log_dirs:
        base = Path(expand_log_dir(raw_dir))
        if not base.exists() or not base.is_dir():
            continue
        # Bounded shallow walk (depth <= 3) to stay fast
        base_depth = len(base.parts)
        for root, dirs, files in os.walk(base):
            cur_depth = len(Path(root).parts) - base_depth
            if cur_depth >= 3:
                dirs[:] = []
            for fn in files:
                low = fn.lower()
                if not low.endswith((".jsonl", ".json", ".log")):
                    continue
                fp = Path(root) / fn
                try:
                    mt = fp.stat().st_mtime
                except OSError:
                    continue
                if (now - mt) <= recent_window_s and mt > newest_mtime:
                    newest_mtime = mt
                    newest_path = fp
    return newest_path


def _extract_snippet_and_quota(
    path: Path, spec: AgentSpec
) -> tuple[AgentStatus, str, str, Optional[AgentQuota]]:
    status = AgentStatus.DONE
    title = f"{spec.display_name} 会话"
    prompt = ""
    quota: Optional[AgentQuota] = None

    lines = tail_lines(path, count=25)
    for line in lines:
        obj: Any = None
        if line.lstrip().startswith("{"):
            try:
                obj = json.loads(line)
            except Exception:
                obj = None
        if isinstance(obj, dict):
            # Generic rate-limit / quota inspection
            rl = obj.get("rate_limits") or obj.get("quota")
            if isinstance(rl, dict):
                parsed_q = parse_rate_limits_dict(
                    rl,
                    source="官方限额",
                    note=f"{spec.display_name} 本地实时限额",
                )
                if parsed_q:
                    quota = parsed_q

            for k in ("title", "task_title", "session_title"):
                if obj.get(k):
                    title = clean_prompt_text(str(obj[k]), max_len=64)
                    break

            raw_st = str(obj.get("status") or obj.get("state") or "").lower()
            if "error" in raw_st or "fail" in raw_st:
                status = AgentStatus.ERROR
            elif "approval" in raw_st or "permission" in raw_st or "confirm" in raw_st:
                status = AgentStatus.NEEDS_APPROVAL
            elif "input" in raw_st or "question" in raw_st:
                status = AgentStatus.NEEDS_INPUT
            elif "run" in raw_st or "work" in raw_st or "progress" in raw_st:
                status = AgentStatus.WORKING

            for k in ("important_prompt", "prompt", "message", "text", "content", "summary", "command"):
                v = obj.get(k)
                if isinstance(v, str) and v.strip():
                    prompt = clean_prompt_text(v)
                    break
        elif line.strip():
            prompt = clean_prompt_text(line)

    return status, title, prompt, quota


class UniversalAgentCollector:
    """Adaptively detects any of the 28+ other Glance-supported Coding Agents."""

    def collect(
        self, custom_store: CustomStore, recent_window_s: int = 1800
    ) -> list[AgentState]:
        now = time.time()
        procs = running_process_names()
        cmdlines = running_process_cmdlines()

        results: list[AgentState] = []
        for spec in AGENT_REGISTRY:
            if spec.provider in _DEDICATED_PROVIDERS:
                continue

            proc_hit = any(p.lower() in procs for p in spec.process_names)
            if not proc_hit and spec.cmdline_keywords:
                for _pname, cmd in cmdlines:
                    if any(kw in cmd for kw in spec.cmdline_keywords):
                        proc_hit = True
                        break

            newest_log = _find_newest_log(spec, recent_window_s, now)
            if not proc_hit and newest_log is None:
                continue

            status = AgentStatus.WORKING if proc_hit else AgentStatus.DONE
            title = f"{spec.display_name} 任务"
            prompt = "正在本地运行中…" if proc_hit else "最近完成的本地任务"
            elapsed = 0.0
            log_quota: Optional[AgentQuota] = None

            if newest_log is not None:
                try:
                    mt = newest_log.stat().st_mtime
                    age = max(0.0, now - mt)
                except OSError:
                    age = 0.0
                st_log, t_log, p_log, q_log = _extract_snippet_and_quota(newest_log, spec)
                if proc_hit:
                    status = st_log if st_log.is_urgent else AgentStatus.WORKING
                    elapsed = age if age < 3600 else 60.0
                else:
                    status = st_log if st_log == AgentStatus.ERROR else AgentStatus.DONE
                if t_log:
                    title = t_log
                if p_log:
                    prompt = p_log
                log_quota = q_log

            quota = resolve_agent_quota(
                spec.provider,
                custom_store,
                native_quota=log_quota,
                now=now,
            )

            results.append(
                AgentState(
                    agent_id=f"auto:{spec.provider}",
                    provider=spec.provider,
                    display_name=spec.display_name,
                    status=status,
                    task_title=title,
                    important_prompt=prompt,
                    elapsed_s=elapsed,
                    model_name=spec.display_name,
                    workspace="",
                    quota=quota,
                    updated_at=now if proc_hit else (newest_log.stat().st_mtime if newest_log else now),
                    is_active=True,
                )
            )
        return results
