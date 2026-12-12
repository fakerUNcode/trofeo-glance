"""Claude Code & Gemini CLI local session collectors."""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import time

from ..models import AgentState, AgentStatus
from ..quota_engine import resolve_agent_quota
from .custom_store import CustomStore
from .utils import clean_prompt_text, parse_iso_ts, running_process_names, tail_lines


class ClaudeCodeCollector:
    """Watches ~/.claude/projects/**/*.jsonl and running claude processes."""

    def collect(
        self, custom_store: CustomStore, recent_window_s: int = 1800
    ) -> list[AgentState]:
        base = Path(os.path.expanduser("~/.claude/projects"))
        if not base.exists():
            return []
        files = glob.glob(str(base / "**" / "*.jsonl"), recursive=True)
        if not files:
            return []
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        newest = Path(files[0])
        now = time.time()
        mtime = os.path.getmtime(newest)
        age = max(0.0, now - mtime)
        procs = running_process_names()
        proc_running = any("claude" in p for p in procs)
        if not proc_running and age > recent_window_s:
            return []

        lines = tail_lines(newest, count=20)
        title = "Claude Code 会话"
        prompt = ""
        model = "Claude"
        status = AgentStatus.WORKING if (proc_running and age < 45) else AgentStatus.DONE
        for line in lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            role = obj.get("type") or msg.get("role")
            if msg.get("model"):
                model = str(msg["model"])
            content = msg.get("content")
            txt = ""
            if isinstance(content, str):
                txt = content
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        if part.get("type") == "text" and part.get("text"):
                            txt = str(part["text"])
                        elif part.get("type") == "tool_use":
                            status = (
                                AgentStatus.NEEDS_APPROVAL
                                if (proc_running and age > 4)
                                else status
                            )
                            prompt = clean_prompt_text(f"调用工具：{part.get('name')}")
            if role == "user" and txt and title == "Claude Code 会话":
                title = clean_prompt_text(txt, max_len=64)
            elif txt:
                prompt = clean_prompt_text(txt)

        quota = resolve_agent_quota("claude", custom_store, native_quota=None, now=now)
        return [
            AgentState(
                agent_id=f"claude:{newest.stem[:8]}",
                provider="claude",
                display_name="Claude Code",
                status=status,
                task_title=title,
                important_prompt=prompt or "正在分析代码库…",
                elapsed_s=age if proc_running else 0.0,
                model_name=model,
                workspace=newest.parent.name,
                quota=quota,
                updated_at=mtime,
            )
        ]


class GeminiCliCollector:
    """Watches ~/.gemini/tmp/**/chats/*.json and running gemini CLI processes."""

    def collect(
        self, custom_store: CustomStore, recent_window_s: int = 1800
    ) -> list[AgentState]:
        base = Path(os.path.expanduser("~/.gemini/tmp"))
        if not base.exists():
            return []
        files = glob.glob(str(base / "**" / "chats" / "*.json"), recursive=True)
        if not files:
            return []
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        newest = Path(files[0])
        now = time.time()
        mtime = os.path.getmtime(newest)
        age = max(0.0, now - mtime)
        procs = running_process_names()
        proc_running = any(p.startswith("gemini") for p in procs)
        if not proc_running and age > recent_window_s:
            return []

        title = "Gemini CLI 会话"
        prompt = ""
        try:
            data = json.loads(newest.read_text(encoding="utf-8", errors="ignore"))
            msgs = data.get("messages") if isinstance(data, dict) else data
            if isinstance(msgs, list):
                for m in msgs[-10:]:
                    if isinstance(m, dict) and m.get("content"):
                        txt = clean_prompt_text(str(m["content"]))
                        if m.get("type") == "user" and title == "Gemini CLI 会话":
                            title = txt[:64]
                        else:
                            prompt = txt
        except Exception:
            pass

        status = AgentStatus.WORKING if (proc_running and age < 45) else AgentStatus.DONE
        quota = resolve_agent_quota("gemini", custom_store, native_quota=None, now=now)
        return [
            AgentState(
                agent_id=f"gemini:{newest.stem[:8]}",
                provider="gemini",
                display_name="Gemini CLI",
                status=status,
                task_title=title,
                important_prompt=prompt or "正在执行终端代理任务…",
                elapsed_s=age if proc_running else 0.0,
                model_name="Gemini CLI",
                workspace="",
                quota=quota,
                updated_at=mtime,
            )
        ]
