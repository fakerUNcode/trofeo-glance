"""Antigravity local state collector (~/.gemini/antigravity)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import time

from ..models import AgentState, AgentStatus
from ..quota_engine import resolve_agent_quota
from .custom_store import CustomStore
from .utils import (
    clean_prompt_text,
    extract_workspace_name,
    format_clean_digest,
    format_tool_action,
    parse_iso_ts,
    running_process_names,
    tail_lines,
)

_AGY_DIR = Path(os.path.expanduser("~/.gemini/antigravity"))
_SUMMARIES_DB = _AGY_DIR / "conversation_summaries.db"
_BRAIN_DIR = _AGY_DIR / "brain"


def _inspect_transcript(conv_id: str) -> tuple[str, str, float, int, list[str]]:
    """Return (important_prompt, model_name, last_step_ts, total_tokens, recent_steps) from transcript."""
    tr = _BRAIN_DIR / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tr.exists():
        return "", "", 0.0, 0, []

    lines = tail_lines(tr, count=35)
    prompt = ""
    model = ""
    last_ts = 0.0
    total_tokens = 0
    needs_input_hint = False
    actions: list[str] = []

    for line in lines:
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = parse_iso_ts(obj.get("created_at"))
        if ts and ts > last_ts:
            last_ts = ts
        if obj.get("model"):
            model = str(obj["model"])
        in_tok = int(obj.get("input_tokens") or 0)
        out_tok = int(obj.get("output_tokens") or 0)
        total_tokens = max(total_tokens, in_tok + out_tok)

        step_type = str(obj.get("type") or "")
        tcalls = obj.get("tool_calls") or []
        if isinstance(tcalls, list) and tcalls:
            for tc in tcalls:
                if not isinstance(tc, dict):
                    continue
                tname = str(tc.get("name") or "")
                if tname in ("ask_question", "enter_plan_mode"):
                    needs_input_hint = True
                args = tc.get("arguments") or {}
                if isinstance(args, dict):
                    act = format_tool_action(tname, args)
                    if act:
                        prompt = act
                        if not actions or actions[-1] != act:
                            actions.append(act)
        content = obj.get("content")
        if isinstance(content, str) and content.strip() and step_type in ("PLANNER_RESPONSE", "GENERIC"):
            cleaned = format_clean_digest(content, max_len=320)
            if cleaned:
                prompt = cleaned

    if needs_input_hint and prompt:
        prompt = f"等待确认 · {prompt}"
    recent_steps = [a for a in actions if a != prompt][-4:]
    return prompt, model, last_ts, total_tokens, recent_steps


class AntigravityCollector:
    """Reads Antigravity's local SQLite conversation DB & live transcripts."""

    def collect(
        self, custom_store: CustomStore, recent_window_s: int = 1800
    ) -> list[AgentState]:
        if not _SUMMARIES_DB.exists():
            return []

        now = time.time()
        procs = running_process_names()
        agy_proc_running = "antigravity.exe" in procs

        try:
            con = sqlite3.connect(f"file:{_SUMMARIES_DB}?mode=ro", uri=True, timeout=0.5)
            cur = con.cursor()
            rows = cur.execute(
                """
                SELECT conversation_id, title, preview, status, not_fully_idle,
                       killed, last_modified_time, workspace_uris, step_count
                FROM conversation_summaries
                WHERE killed = 0
                ORDER BY last_modified_time DESC
                LIMIT 6
                """
            ).fetchall()
            con.close()
        except Exception:
            return []

        results: list[AgentState] = []
        for (
            conv_id,
            title,
            preview,
            raw_status,
            not_fully_idle,
            _killed,
            last_mod_str,
            ws_uris,
            step_count,
        ) in rows:
            mod_ts = parse_iso_ts(last_mod_str) or 0.0
            age = max(0.0, now - mod_ts)
            is_running = (raw_status == "CASCADE_RUN_STATUS_RUNNING" or bool(not_fully_idle)) and agy_proc_running

            if not is_running and age > recent_window_s:
                continue

            prompt, model, last_step_ts, total_tokens, recent_steps = _inspect_transcript(conv_id)
            if not prompt and preview:
                prompt = format_clean_digest(str(preview), max_len=320)

            if is_running:
                if prompt.startswith("等待确认"):
                    status = AgentStatus.NEEDS_INPUT
                elif last_step_ts and (now - last_step_ts) > 300:
                    status = AgentStatus.STALE
                else:
                    status = AgentStatus.WORKING
            else:
                status = AgentStatus.DONE

            ws_name = extract_workspace_name(ws_uris)

            quota = resolve_agent_quota(
                "antigravity",
                custom_store,
                native_quota=None,
                now=now,
                model_name=model,
            )

            results.append(
                AgentState(
                    agent_id=f"antigravity:{conv_id[:8]}",
                    provider="antigravity",
                    display_name="Antigravity",
                    status=status,
                    task_title=clean_prompt_text(title or "Antigravity 会话", max_len=64),
                    important_prompt=prompt or "正在处理当前工作区任务…",
                    elapsed_s=age if is_running else 0.0,
                    model_name=model or "Gemini Agent",
                    workspace=ws_name,
                    step_count=int(step_count or 0),
                    current_step_label=f"Step {int(step_count or 0)}",
                    recent_steps=recent_steps,
                    quota=quota,
                    updated_at=mod_ts or now,
                    is_active=True,
                )
            )
            # Only surface top 2 recent Antigravity conversations to keep carousel focused
            if len(results) >= 2:
                break

        return results
