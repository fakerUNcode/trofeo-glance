"""Shared collector helpers: text sanitization, process inspection, and JSONL tailing."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import time

_XML_TAG_RE = re.compile(r"</?[a-zA-Z_][a-zA-Z0-9_:-]*(?:\s+[^>]*)?>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_WS_RE = re.compile(r"\s+")


def clean_prompt_text(raw: str, max_len: int = 180) -> str:
    """Strip XML/markdown clutter into clean single-paragraph display text."""
    if not raw:
        return ""
    text = _XML_TAG_RE.sub(" ", raw)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = text.replace("```", " ").replace("`", "").replace("**", "")
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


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
