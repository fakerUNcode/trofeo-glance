"""Codex local state & 5h/7d rate-limit collector (~/.codex)."""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Optional

from ..models import AgentState, AgentStatus
from ..quota_engine import resolve_agent_quota
from .custom_store import CustomStore
from .utils import clean_prompt_text, extract_workspace_name, format_clean_digest, running_process_names

_CODEX_DIR = Path(os.path.expanduser("~/.codex"))
_CODEX_DB = _CODEX_DIR / "sqlite" / "codex.db"
_STATE_DB = _CODEX_DIR / "state_5.sqlite"
_HISTORY_DB = _CODEX_DIR / "thread_history_1.sqlite"


def _latest_turn_snippet(thread_id: str) -> tuple[str, str, list[str]]:
    """Return (turn_status, important_prompt, recent_steps) from thread_history_1.sqlite."""
    if not _HISTORY_DB.exists():
        return "", "", []
    try:
        con = sqlite3.connect(f"file:{_HISTORY_DB}?mode=ro", uri=True, timeout=0.5)
        cur = con.cursor()
        turn = cur.execute(
            "SELECT turn_id, status, error_json FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        items = cur.execute(
            "SELECT item_type, item_json FROM thread_items WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 10",
            (thread_id,),
        ).fetchall()
        con.close()
    except Exception:
        return "", "", []

    t_status = str(turn[1]) if turn else ""
    if turn and turn[2]:
        try:
            err = json.loads(turn[2])
            if err:
                return "error", format_clean_digest(str(err.get("message") or err), max_len=320), []
        except Exception:
            pass

    prompt = ""
    steps: list[str] = []
    for item_type, item_json in items:
        try:
            obj = json.loads(item_json)
        except Exception:
            continue
        if item_type == "agentMessage":
            txt = obj.get("text") or obj.get("message") or ""
            if not txt and isinstance(obj.get("content"), list):
                txt = " ".join(str(c.get("text") or "") for c in obj["content"] if isinstance(c, dict))
            if txt and not prompt:
                prompt = format_clean_digest(str(txt), max_len=320)
        elif item_type == "commandExecution":
            cmd = obj.get("command") or obj.get("parsed_cmd") or ""
            if cmd:
                act = clean_prompt_text(f"执行命令：{cmd}", max_len=96)
                if not prompt:
                    prompt = act
                if act not in steps:
                    steps.append(act)
    return t_status, prompt, list(reversed(steps[-4:]))


class CodexCollector:
    """Detects active/recent Codex threads and reads real 5h/7d quota."""

    def collect(
        self, custom_store: CustomStore, recent_window_s: int = 1800
    ) -> list[AgentState]:
        now = time.time()
        procs = running_process_names()
        codex_running = any("codex" in p for p in procs)

        active_ids: set[str] = set()
        if _CODEX_DB.exists():
            try:
                con = sqlite3.connect(f"file:{_CODEX_DB}?mode=ro", uri=True, timeout=0.5)
                rows = con.execute("SELECT thread_id FROM active_chat_turns").fetchall()
                active_ids = {str(r[0]) for r in rows if r and r[0]}
                con.close()
            except Exception:
                pass

        if not _STATE_DB.exists():
            return []

        try:
            con = sqlite3.connect(f"file:{_STATE_DB}?mode=ro", uri=True, timeout=0.5)
            threads = con.execute(
                """
                SELECT id, title, updated_at, tokens_used, cwd, model, preview
                FROM threads
                WHERE archived = 0
                ORDER BY updated_at DESC
                LIMIT 4
                """
            ).fetchall()
            con.close()
        except Exception:
            return []

        quota = resolve_agent_quota("codex", custom_store, native_quota=None, now=now)
        results: list[AgentState] = []

        for tid, title, updated_at, tokens_used, cwd, model, preview in threads:
            upd = float(updated_at or 0)
            age = max(0.0, now - upd)
            is_live = tid in active_ids or (codex_running and age < 90)
            if not is_live and age > recent_window_s:
                continue

            t_status, snippet, recent_steps = _latest_turn_snippet(tid)
            if not snippet and preview:
                snippet = format_clean_digest(str(preview), max_len=320)

            if t_status == "error":
                status = AgentStatus.ERROR
            elif tid in active_ids or t_status in ("running", "in_progress", "pending"):
                status = AgentStatus.WORKING
            elif is_live:
                status = AgentStatus.WORKING
            else:
                status = AgentStatus.DONE

            ws = extract_workspace_name(cwd)

            eff_quota = quota

            results.append(
                AgentState(
                    agent_id=f"codex:{tid[:8]}",
                    provider="codex",
                    display_name="Codex",
                    status=status,
                    task_title=clean_prompt_text(title or "Codex 会话", max_len=64),
                    important_prompt=snippet or "正在执行任务…",
                    elapsed_s=age if is_live else 0.0,
                    model_name=str(model or "Codex"),
                    workspace=ws,
                    step_count=max(1, int(tokens_used or 0) // 10000),
                    current_step_label=f"{int(tokens_used or 0) // 1000}K tok",
                    recent_steps=recent_steps,
                    quota=eff_quota,
                    updated_at=upd or now,
                    is_active=True,
                )
            )
            if len(results) >= 2:
                break

        return results
