"""Shared collector helpers: URI parsing, structured digest formatting, and process inspection."""
from __future__ import annotations

import ast
from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
from urllib.parse import unquote

_XML_TAG_RE = re.compile(r"</?[a-zA-Z_][a-zA-Z0-9_:-]*(?:\s+[^>]*)?>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_PATH_RE = re.compile(r"(?:[a-zA-Z]:\\|/Users/|/mnt/|/home/)[^\s,;\"')\]>]+")
_MD_PREFIX_RE = re.compile(r"(?:^|\s)(?:#{1,6}|[-*+]\s+|\d+\.\s+)")
_WS_RE = re.compile(r"\s+")


def extract_workspace_name(raw_ws: Any) -> str:
    """Safely extract clean folder basename from JSON URI list, Python literal list, or path."""
    if not raw_ws:
        return ""
    item = ""
    if isinstance(raw_ws, list):
        item = str(raw_ws[0]) if raw_ws else ""
    else:
        s = str(raw_ws).strip()
        if s.startswith("["):
            parsed = None
            try:
                parsed = json.loads(s)
            except Exception:
                try:
                    parsed = ast.literal_eval(s)
                except Exception:
                    parsed = None
            if isinstance(parsed, list) and parsed:
                item = str(parsed[0])
            else:
                item = s.strip("[]'\" ")
        else:
            item = s.split(",", 1)[0].strip()

    item = unquote(item).strip().strip("'\"[] ")
    if item.lower().startswith("file:///"):
        item = item[8:]
    elif item.lower().startswith("file://"):
        item = item[7:]
    item = item.replace("\\\\?\\", "").rstrip("\\/")
    if not item:
        return ""
    if "/" in item or "\\" in item:
        return item.replace("\\", "/").rsplit("/", 1)[-1]
    return item


def format_tool_action(tool_name: str, args: dict[str, Any] | None = None) -> str:
    """Convert raw agent tool calls into crisp human-readable Chinese actions."""
    t = (tool_name or "").strip().lower()
    a = args or {}
    path_val = str(a.get("Path") or a.get("path") or a.get("file_path") or "")
    base = extract_workspace_name(path_val) if path_val else ""

    if t in ("edit_file", "replace_file_content", "multi_replace_file_content"):
        return f"修改文件 {base}" if base else "正在修改代码文件"
    if t in ("write_file", "write_to_file"):
        return f"编写文件 {base}" if base else "正在生成文件"
    if t in ("read_file", "view_file"):
        return f"查阅 {base}" if base else "正在查阅代码"
    if t in ("run_command", "bash", "execute_command", "shell"):
        summ = str(a.get("toolSummary") or a.get("Description") or "").strip()
        if summ:
            return f"执行：{clean_prompt_text(summ, 54)}"
        cmd = str(a.get("CommandLine") or a.get("command") or "").strip()
        return f"运行命令：{clean_prompt_text(cmd, 48)}" if cmd else "正在执行终端命令"
    if t in ("search_web", "web_search"):
        q = str(a.get("query") or "").strip()
        return f"检索资料：{clean_prompt_text(q, 48)}" if q else "正在检索资料"
    if t in ("ask_question", "request_user_input"):
        return "等待你的选择或答复"
    if t in ("exit_plan_mode", "enter_plan_mode"):
        return "整理执行方案并推进"
    if t == "update_focus":
        f = str(a.get("focus") or "").strip()
        return clean_prompt_text(f, 56) if f else "推进当前阶段任务"
    summ = str(a.get("toolSummary") or a.get("Description") or "").strip()
    if summ:
        return clean_prompt_text(summ, 58)
    return f"调用 {tool_name}" if tool_name else ""


def format_clean_digest(raw: str, max_len: int = 92) -> str:
    """Turn messy markdown/paths/logs into one clean, readable summary sentence."""
    if not raw:
        return ""
    text = _XML_TAG_RE.sub(" ", raw)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _URL_RE.sub("", text)
    text = text.replace("```", " ").replace("`", "").replace("**", "").replace("__", "")
    # Shorten long file paths into just filename
    text = _PATH_RE.sub(lambda m: m.group(0).replace("\\", "/").rsplit("/", 1)[-1], text)
    text = _MD_PREFIX_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip(" :：-·")
    if not text:
        return ""
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def clean_prompt_text(raw: str, max_len: int = 140) -> str:
    """Clean prompt text cleanly for LCD display."""
    return format_clean_digest(raw, max_len=max_len)


def parse_iso_ts(val: str | None) -> float | None:
    if not val:
        return None
    try:
        s = str(val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def tail_lines(path: Path, count: int = 30) -> list[str]:
    """Read last N lines of a text file safely without loading huge logs."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            chunk = min(size, 65536)
            f.seek(max(0, size - chunk))
            data = f.read().decode("utf-8", errors="ignore")
        lines = [ln for ln in data.splitlines() if ln.strip()]
        return list(deque(lines, maxlen=count))
    except Exception:
        return []


_PROC_CACHE_TS = 0.0
_PROC_CACHE_SET: set[str] = set()
_CMDLINE_CACHE_TS = 0.0
_CMDLINE_CACHE_LIST: list[tuple[str, str]] = []


def running_process_names() -> set[str]:
    """Return lowercase process image names cached for 1.5s (Windows + macOS/POSIX)."""
    global _PROC_CACHE_TS, _PROC_CACHE_SET
    now = time.time()
    if now - _PROC_CACHE_TS < 1.5 and _PROC_CACHE_SET:
        return _PROC_CACHE_SET
    names: set[str] = set()
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                text=True,
                creationflags=0x08000000,
                timeout=2,
            )
            for line in out.splitlines():
                if line.startswith('"'):
                    img = line.split('"', 2)[1].lower()
                    names.add(img)
        except Exception:
            pass
    else:
        try:
            out = subprocess.check_output(["ps", "-eo", "comm="], text=True, timeout=2)
            for line in out.splitlines():
                nm = Path(line.strip()).name.lower()
                if nm:
                    names.add(nm)
                    names.add(nm + ".exe")
        except Exception:
            pass
    _PROC_CACHE_TS = now
    _PROC_CACHE_SET = names
    return names


def running_process_cmdlines() -> list[tuple[str, str]]:
    """Return [(lowercase_name, lowercase_cmdline), ...] cached for 4.0s (Windows + macOS/POSIX)."""
    global _CMDLINE_CACHE_TS, _CMDLINE_CACHE_LIST
    now = time.time()
    if now - _CMDLINE_CACHE_TS < 4.0 and _CMDLINE_CACHE_LIST:
        return _CMDLINE_CACHE_LIST
    items: list[tuple[str, str]] = []
    if os.name == "nt":
        try:
            ps = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.CommandLine -and $_.Name -match 'node|python|bun|pwsh|cmd|deno|ruby|go|uv' } | "
                "ForEach-Object { \"$($_.Name)`t$($_.CommandLine)\" }"
            )
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                text=True,
                creationflags=0x08000000,
                timeout=3,
            )
            for line in out.splitlines():
                if "\t" in line:
                    nm, cmd = line.split("\t", 1)
                    items.append((nm.strip().lower(), cmd.strip().lower()))
        except Exception:
            pass
    else:
        try:
            out = subprocess.check_output(["ps", "-eo", "comm=,args="], text=True, timeout=2)
            for line in out.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) == 2:
                    items.append((Path(parts[0]).name.lower(), parts[1].lower()))
        except Exception:
            pass
    _CMDLINE_CACHE_TS = now
    _CMDLINE_CACHE_LIST = items
    return items
