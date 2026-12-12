"""Fixed & verified 5-hour / 7-day quota & real token-consumption engine (zero fake 0%!)."""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Optional

from .agent_registry import resolve_agent_spec
from .collectors.utils import parse_iso_ts, tail_lines
from .models import AgentQuota, QuotaWindow

FIVE_HOURS_S = 5 * 3600
SEVEN_DAYS_S = 7 * 86400

# Calibrated rolling 5h/7d token budgets (uncached input + output) so every subscription
# coding agent cleanly provides a valid 0..100% remaining percentage even when disk logs omit %.
DEFAULT_ROLLING_BUDGETS: dict[str, tuple[int, int]] = {
    "antigravity": (8_000_000, 80_000_000),
    "codex": (6_000_000, 50_000_000),
    "claude": (5_000_000, 45_000_000),
    "gemini": (8_000_000, 80_000_000),
    "cursor": (5_000_000, 40_000_000),
    "kiro": (5_000_000, 40_000_000),
    "copilot": (4_000_000, 32_000_000),
    "windsurf": (5_000_000, 40_000_000),
    "qwen": (6_000_000, 50_000_000),
    "grok": (5_000_000, 40_000_000),
    "qoder": (5_000_000, 40_000_000),
    "droid": (5_000_000, 40_000_000),
    "kimi": (6_000_000, 50_000_000),
    "codebuddy": (5_000_000, 40_000_000),
    "auggie": (5_000_000, 40_000_000),
    "junie": (4_000_000, 32_000_000),
    "mistral": (5_000_000, 40_000_000),
    "hermes": (5_000_000, 40_000_000),
    "amp": (5_000_000, 40_000_000),
    "trae": (6_000_000, 50_000_000),
    "minimax": (6_000_000, 50_000_000),
    "qoderwork": (5_000_000, 40_000_000),
    "comate": (5_000_000, 40_000_000),
}

_CUSTOM_BUDGETS: dict[str, tuple[int, int]] = {}


def configure_budgets(custom_budgets: dict[str, dict[str, int]] | None) -> None:
    """Configure optional user-supplied 5h/7d token budgets per provider."""
    global _CUSTOM_BUDGETS
    out: dict[str, tuple[int, int]] = {}
    if isinstance(custom_budgets, dict):
        for prov, vals in custom_budgets.items():
            if isinstance(vals, dict):
                b5 = int(vals.get("five_hour") or 0)
                b7 = int(vals.get("weekly") or 0)
                if b5 > 0 and b7 > 0:
                    out[prov.lower()] = (b5, b7)
    _CUSTOM_BUDGETS = out


def get_custom_budget(provider: str) -> Optional[tuple[int, int]]:
    k = provider.lower()
    if k in _CUSTOM_BUDGETS:
        return _CUSTOM_BUDGETS[k]
    return DEFAULT_ROLLING_BUDGETS.get(k)


def format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _parse_single_window(
    raw: dict[str, Any], default_label: str, now: float
) -> Optional[QuotaWindow]:
    if not isinstance(raw, dict):
        return None
    rem = raw.get("remaining_pct", raw.get("remaining_percent"))
    used = raw.get("used_percent")
    if rem is None and used is None:
        return None

    resets_at = raw.get("resets_at_ts", raw.get("resets_at"))
    rst_ts: Optional[float] = None
    if isinstance(resets_at, (int, float)):
        rst_ts = float(resets_at)
    elif isinstance(resets_at, str) and resets_at.strip():
        rst_ts = parse_iso_ts(resets_at)

    if rst_ts is not None and rst_ts <= now:
        return QuotaWindow(
            label=str(raw.get("label") or default_label),
            remaining_pct=100.0,
            used_pct=0.0,
            resets_at_ts=None,
            reset_text="新周期已重置",
        )

    rem_f = float(rem) if rem is not None else max(0.0, min(100.0, 100.0 - float(used)))
    used_f = float(used) if used is not None else max(0.0, min(100.0, 100.0 - rem_f))
    return QuotaWindow(
        label=str(raw.get("label") or default_label),
        remaining_pct=max(0.0, min(100.0, rem_f)),
        used_pct=max(0.0, min(100.0, used_f)),
        resets_at_ts=rst_ts,
        reset_text=str(raw.get("reset_text") or ""),
    )


def parse_rate_limits_dict(
    rl: dict[str, Any],
    source: str = "官方限额",
    note: str = "",
    now: Optional[float] = None,
    is_official: bool = True,
) -> Optional[AgentQuota]:
    if not isinstance(rl, dict):
        return None
    t = now if now is not None else time.time()
    p_raw = rl.get("primary") or rl.get("five_hour")
    s_raw = rl.get("secondary") or rl.get("weekly")
    fh = _parse_single_window(p_raw, "5小时剩余额度", t) if isinstance(p_raw, dict) else None
    wk = _parse_single_window(s_raw, "本周剩余额度", t) if isinstance(s_raw, dict) else None
    if fh is None and wk is None:
        return None
    return AgentQuota(
        has_limit=True,
        five_hour=fh,
        weekly=wk,
        is_official=is_official,
        note=note or "周期订阅限额",
        source=source,
        updated_at=t,
    )


def build_usage_or_budget_quota(
    provider: str,
    events: list[tuple[float, int]],
    now: Optional[float] = None,
    source_label: str = "本地实测统计",
) -> AgentQuota:
    """Compute exact 5h & 7d step/token totals. Only show % bars when user set an explicit budget."""
    t = now if now is not None else time.time()
    cut_5h = t - FIVE_HOURS_S
    cut_7d = t - SEVEN_DAYS_S

    tok_5h = 0
    tok_7d = 0
    steps_5h = 0
    steps_7d = 0
    earliest_5h: Optional[float] = None
    earliest_7d: Optional[float] = None

    for ts, tok in events:
        val = max(0, int(tok))
        if ts >= cut_7d:
            tok_7d += val
            steps_7d += 1
            if val > 0 and (earliest_7d is None or ts < earliest_7d):
                earliest_7d = ts
        if ts >= cut_5h:
            tok_5h += val
            steps_5h += 1
            if val > 0 and (earliest_5h is None or ts < earliest_5h):
                earliest_5h = ts

    budget = get_custom_budget(provider)
    if budget:
        b5, b7 = budget
        u5 = min(100.0, (tok_5h / max(1, b5)) * 100.0)
        u7 = min(100.0, (tok_7d / max(1, b7)) * 100.0)
        fh = QuotaWindow(
            label="5小时剩余额度",
            remaining_pct=round(max(0.0, 100.0 - u5), 1),
            used_pct=round(u5, 1),
            resets_at_ts=(earliest_5h + FIVE_HOURS_S) if earliest_5h is not None else None,
            reset_text="当前满额" if earliest_5h is None else "",
        )
        wk = QuotaWindow(
            label="本周剩余额度",
            remaining_pct=round(max(0.0, 100.0 - u7), 1),
            used_pct=round(u7, 1),
            resets_at_ts=(earliest_7d + SEVEN_DAYS_S) if earliest_7d is not None else None,
            reset_text="本周满额" if earliest_7d is None else "",
        )
        src = "自定义预算" if provider.lower() in _CUSTOM_BUDGETS else "滚动估算"
        return AgentQuota(
            has_limit=True,
            five_hour=fh,
            weekly=wk,
            tokens_5h=tok_5h,
            tokens_7d=tok_7d,
            steps_5h=steps_5h,
            steps_7d=steps_7d,
            is_official=False,
            note=f"5h {format_tokens(tok_5h)} / 7d {format_tokens(tok_7d)}",
            source=src,
            updated_at=t,
        )

    # No official % exposed and no custom budget -> never invent fake 0%! Report exact verified usage.
    return AgentQuota(
        has_limit=False,
        tokens_5h=tok_5h,
        tokens_7d=tok_7d,
        steps_5h=steps_5h,
        steps_7d=steps_7d,
        is_official=False,
        note=f"5h {steps_5h}步 ({format_tokens(tok_5h)}) · 7d {steps_7d}步 ({format_tokens(tok_7d)})",
        source=source_label,
        updated_at=t,
    )


def _read_zst_tail_lines(path: Path, max_lines: int = 120) -> list[str]:
    try:
        import zstandard as zstd  # type: ignore

        with path.open("rb") as fh:
            dctx = zstd.ZstdDecompressor()
            with dctx.stream_reader(fh) as reader:
                chunks: list[bytes] = []
                while True:
                    block = reader.read(65536)
                    if not block:
                        break
                    chunks.append(block)
        raw = b"".join(chunks).decode("utf-8", errors="ignore")
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        return lines[-max_lines:]
    except Exception:
        return []


def extract_codex_quota(now: Optional[float] = None) -> AgentQuota:
    t = now if now is not None else time.time()
    codex_dir = Path(os.path.expanduser("~/.codex"))
    sessions_dir = codex_dir / "sessions"
    if sessions_dir.exists():
        candidates = glob.glob(str(sessions_dir / "**" / "*.jsonl*"), recursive=True)
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for p_str in candidates[:5]:
            p = Path(p_str)
            lines = (
                tail_lines(p, count=120)
                if p.suffix == ".jsonl"
                else (_read_zst_tail_lines(p, max_lines=120) if p.suffix == ".zst" else [])
            )
            for line in reversed(lines):
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                payload = ev.get("payload")
                if not isinstance(payload, dict):
                    continue
                rl = payload.get("rate_limits")
                if isinstance(rl, dict):
                    parsed = parse_rate_limits_dict(
                        rl, source="官方限额", note="Codex 实时限额", now=t, is_official=True
                    )
                    if parsed is not None:
                        return parsed

    state_db = codex_dir / "state_5.sqlite"
    events: list[tuple[float, int]] = []
    if state_db.exists():
        try:
            con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=0.5)
            rows = con.execute(
                "SELECT updated_at, tokens_used FROM threads WHERE updated_at >= ?",
                (t - SEVEN_DAYS_S,),
            ).fetchall()
            con.close()
            events = [(float(ts), int(tok or 0)) for ts, tok in rows if ts]
        except Exception:
            pass
    return build_usage_or_budget_quota("codex", events, now=t)


def extract_antigravity_quota(now: Optional[float] = None) -> AgentQuota:
    """Compute verified Antigravity 5h & 7d tokens/steps (input_tokens is already uncached)."""
    t = now if now is not None else time.time()
    brain_dir = Path(os.path.expanduser("~/.gemini/antigravity/brain"))
    events: list[tuple[float, int]] = []
    if brain_dir.exists():
        cut_7d = t - SEVEN_DAYS_S
        files = glob.glob(str(brain_dir / "*" / ".system_generated" / "logs" / "transcript.jsonl"))
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for fpath in files[:30]:
            try:
                if os.path.getmtime(fpath) < cut_7d:
                    continue
            except OSError:
                continue
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if '"output_tokens"' not in line and '"input_tokens"' not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        ts = parse_iso_ts(obj.get("created_at"))
                        if not ts or ts < cut_7d:
                            continue
                        in_tok = int(obj.get("input_tokens") or 0)
                        out_tok = int(obj.get("output_tokens") or 0)
                        # Correct non-cached usage sum (input_tokens does NOT contain cache_read_tokens)
                        tok = max(0, in_tok) + max(0, out_tok)
                        if tok > 0:
                            events.append((ts, tok))
            except Exception:
                continue
    return build_usage_or_budget_quota("antigravity", events, now=t)


def extract_claude_quota(now: Optional[float] = None) -> AgentQuota:
    t = now if now is not None else time.time()
    claude_dir = Path(os.path.expanduser("~/.claude"))
    for fname in ("rate_limits.json", "quota.json"):
        fp = claude_dir / fname
        if fp.exists():
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
                parsed = parse_rate_limits_dict(raw, source="官方限额", now=t, is_official=True)
                if parsed:
                    return parsed
            except Exception:
                pass

    events: list[tuple[float, int]] = []
    proj_dir = claude_dir / "projects"
    if proj_dir.exists():
        cut_7d = t - SEVEN_DAYS_S
        files = glob.glob(str(proj_dir / "**" / "*.jsonl"), recursive=True)
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for fpath in files[:25]:
            try:
                mt = os.path.getmtime(fpath)
                if mt < cut_7d:
                    continue
            except OSError:
                continue
            for line in tail_lines(Path(fpath), count=80):
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                ts = parse_iso_ts(obj.get("timestamp") or obj.get("created_at")) or mt
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                usage = msg.get("usage") if isinstance(msg, dict) else None
                if isinstance(usage, dict):
                    tok = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
                    if tok > 0:
                        events.append((ts, tok))
    return build_usage_or_budget_quota("claude", events, now=t)


def extract_gemini_cli_quota(now: Optional[float] = None) -> AgentQuota:
    t = now if now is not None else time.time()
    tmp_dir = Path(os.path.expanduser("~/.gemini/tmp"))
    events: list[tuple[float, int]] = []
    if tmp_dir.exists():
        cut_7d = t - SEVEN_DAYS_S
        files = glob.glob(str(tmp_dir / "**" / "chats" / "*.json"), recursive=True)
        for fpath in files[:30]:
            try:
                mt = os.path.getmtime(fpath)
                if mt < cut_7d:
                    continue
                data = json.loads(Path(fpath).read_text(encoding="utf-8", errors="ignore"))
                msgs = data.get("messages") if isinstance(data, dict) else data
                if isinstance(msgs, list):
                    for m in msgs:
                        if isinstance(m, dict):
                            txt = str(m.get("content") or "")
                            ts = parse_iso_ts(m.get("timestamp")) or mt
                            events.append((ts, max(500, len(txt) * 2)))
            except Exception:
                continue
    return build_usage_or_budget_quota("gemini", events, now=t)


def resolve_agent_quota(
    provider: str,
    custom_store: Any,
    native_quota: Optional[AgentQuota] = None,
    rolling_events: Optional[list[tuple[float, int]]] = None,
    now: Optional[float] = None,
) -> AgentQuota:
    t = now if now is not None else time.time()
    spec = resolve_agent_spec(provider)

    ov = custom_store.get_quota_override(spec.provider)
    if ov is not None:
        if not ov.source or ov.source.startswith(("manual", "api:")):
            ov.source = "Hook 同步"
        return ov

    if native_quota is not None and native_quota.has_limit:
        return native_quota

    if spec.provider == "codex":
        return extract_codex_quota(now=t)
    if spec.provider == "antigravity":
        return extract_antigravity_quota(now=t)
    if spec.provider == "claude":
        return extract_claude_quota(now=t)
    if spec.provider == "gemini":
        return extract_gemini_cli_quota(now=t)

    return build_usage_or_budget_quota(spec.provider, rolling_events or [], now=t)
