"""Unified adaptive registry for all 32+ Glance-supported Coding Agents and any custom agent."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os


@dataclass(frozen=True)
class AgentSpec:
    provider: str
    display_name: str
    monogram: str
    brand_color: str
    icon_style: str  # Custom vector style key or "monogram_hex" / "monogram_ring" / "monogram_diamond"
    aliases: tuple[str, ...] = ()
    process_names: tuple[str, ...] = ()
    cmdline_keywords: tuple[str, ...] = ()
    log_dirs: tuple[str, ...] = ()
    has_quota_hint: bool = False


AGENT_REGISTRY: tuple[AgentSpec, ...] = (
    AgentSpec(
        provider="codex",
        display_name="Codex",
        monogram="CX",
        brand_color="#10a37f",
        icon_style="codex",
        aliases=("openai-codex", "codex-cli"),
        process_names=("codex.exe", "codex-windows-sandbox-service.exe"),
        cmdline_keywords=("codex",),
        log_dirs=("~/.codex/sessions",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="claude",
        display_name="Claude Code",
        monogram="CL",
        brand_color="#e07a5f",
        icon_style="claude",
        aliases=("claude-code", "anthropic", "claude-cli"),
        process_names=("claude.exe",),
        cmdline_keywords=("claude", "@anthropic-ai/claude-code"),
        log_dirs=("~/.claude/projects",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="gemini",
        display_name="Gemini CLI",
        monogram="GM",
        brand_color="#60a5fa",
        icon_style="gemini",
        aliases=("gemini-cli", "google-gemini"),
        process_names=("gemini.exe",),
        cmdline_keywords=("gemini", "@google/gemini-cli"),
        log_dirs=("~/.gemini/tmp",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="antigravity",
        display_name="Antigravity",
        monogram="AG",
        brand_color="#6366f1",
        icon_style="antigravity",
        aliases=("agy", "google-antigravity"),
        process_names=("antigravity.exe",),
        cmdline_keywords=("antigravity",),
        log_dirs=("~/.gemini/antigravity",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="kiro",
        display_name="Kiro",
        monogram="KR",
        brand_color="#a78bfa",
        icon_style="kiro",
        aliases=("kiro-ide", "kiro-cli", "aws-kiro"),
        process_names=("kiro.exe",),
        cmdline_keywords=("kiro-cli", "kiro"),
        log_dirs=("~/.kiro", "%APPDATA%/Kiro"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="cursor",
        display_name="Cursor",
        monogram="CR",
        brand_color="#38bdf8",
        icon_style="cursor",
        aliases=("cursor-ide", "cursor-agent"),
        process_names=("cursor.exe",),
        cmdline_keywords=("cursor-agent", "cursor"),
        log_dirs=("~/.cursor", "%APPDATA%/Cursor"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="opencode",
        display_name="OpenCode",
        monogram="OC",
        brand_color="#34d399",
        icon_style="opencode",
        aliases=("open-code",),
        process_names=("opencode.exe",),
        cmdline_keywords=("opencode",),
        log_dirs=("~/.opencode", "~/.config/opencode", "~/.local/share/opencode"),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="copilot",
        display_name="GitHub Copilot CLI",
        monogram="GH",
        brand_color="#79c0ff",
        icon_style="copilot",
        aliases=("github-copilot", "gh-copilot", "copilot-cli", "github copilot cli"),
        process_names=("copilot.exe",),
        cmdline_keywords=("gh copilot", "copilot-cli", "@github/copilot"),
        log_dirs=("~/.copilot", "~/.config/gh-copilot"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="windsurf",
        display_name="Windsurf",
        monogram="WS",
        brand_color="#2dd4bf",
        icon_style="windsurf",
        aliases=("codeium", "windsurf-ide"),
        process_names=("windsurf.exe",),
        cmdline_keywords=("windsurf", "codeium"),
        log_dirs=("~/.codeium/windsurf", "%APPDATA%/Windsurf"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="cline",
        display_name="Cline",
        monogram="CN",
        brand_color="#f59e0b",
        icon_style="cline",
        aliases=("claude-dev", "roo-code", "cline-cli"),
        process_names=("cline.exe",),
        cmdline_keywords=("cline",),
        log_dirs=("~/.cline", "%APPDATA%/Code/User/globalStorage/saoudrizwan.claude-dev"),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="qwen",
        display_name="Qwen Code",
        monogram="QW",
        brand_color="#818cf8",
        icon_style="qwen",
        aliases=("qwen-code", "qwen-cli", "qwen code"),
        process_names=("qwen.exe",),
        cmdline_keywords=("qwen-code", "@qwen-code/qwen-code", "qwen"),
        log_dirs=("~/.qwen",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="zcode",
        display_name="ZCode",
        monogram="ZC",
        brand_color="#f472b6",
        icon_style="monogram_hex",
        aliases=("z-code",),
        process_names=("zcode.exe",),
        cmdline_keywords=("zcode",),
        log_dirs=("~/.zcode",),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="grok",
        display_name="Grok Build",
        monogram="GK",
        brand_color="#e5e7eb",
        icon_style="grok",
        aliases=("grok-build", "xai-grok", "grok build"),
        process_names=("grok.exe",),
        cmdline_keywords=("grok-build", "grok"),
        log_dirs=("~/.grok",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="qoder",
        display_name="Qoder CLI",
        monogram="QD",
        brand_color="#22d3ee",
        icon_style="monogram_ring",
        aliases=("qoder-cli", "qoder cli"),
        process_names=("qoder.exe", "qodercli.exe"),
        cmdline_keywords=("qoder-cli", "qodercli"),
        log_dirs=("~/.qoder",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="droid",
        display_name="Factory Droid",
        monogram="FD",
        brand_color="#fb923c",
        icon_style="monogram_diamond",
        aliases=("factory-droid", "factory", "factory droid"),
        process_names=("droid.exe", "factory.exe"),
        cmdline_keywords=("factory-droid", "droid"),
        log_dirs=("~/.factory",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="kimi",
        display_name="Kimi Code",
        monogram="KM",
        brand_color="#6366f1",
        icon_style="kimi",
        aliases=("kimi-code", "kimi-cli", "moonshot", "kimi code"),
        process_names=("kimi.exe",),
        cmdline_keywords=("kimi-cli", "kimi"),
        log_dirs=("~/.kimi",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="codebuddy",
        display_name="CodeBuddy Code",
        monogram="CB",
        brand_color="#3b82f6",
        icon_style="monogram_hex",
        aliases=("codebuddy-code", "tencent-codebuddy", "codebuddy code"),
        process_names=("codebuddy.exe",),
        cmdline_keywords=("codebuddy",),
        log_dirs=("~/.codebuddy",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="auggie",
        display_name="Augment Auggie",
        monogram="AU",
        brand_color="#c084fc",
        icon_style="monogram_ring",
        aliases=("augment", "augment-auggie", "augment-code", "auggie", "augment auggie"),
        process_names=("auggie.exe",),
        cmdline_keywords=("auggie", "augment"),
        log_dirs=("~/.augment",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="junie",
        display_name="Junie CLI",
        monogram="JN",
        brand_color="#4ade80",
        icon_style="monogram_diamond",
        aliases=("junie-cli", "jetbrains-junie", "junie cli"),
        process_names=("junie.exe",),
        cmdline_keywords=("junie",),
        log_dirs=("~/.junie",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="mistral",
        display_name="Mistral Vibe",
        monogram="MV",
        brand_color="#fbbf24",
        icon_style="mistral",
        aliases=("vibe", "mistral-vibe", "mistral vibe"),
        process_names=("vibe.exe",),
        cmdline_keywords=("mistral-vibe", "vibe"),
        log_dirs=("~/.vibe", "~/.mistral"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="goose",
        display_name="goose",
        monogram="GS",
        brand_color="#facc15",
        icon_style="goose",
        aliases=("block-goose", "goose-cli"),
        process_names=("goose.exe",),
        cmdline_keywords=("goose",),
        log_dirs=("~/.config/goose", "%APPDATA%/Block/goose"),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="hermes",
        display_name="Hermes Agent",
        monogram="HM",
        brand_color="#a3e635",
        icon_style="monogram_hex",
        aliases=("hermes-agent", "nous-hermes", "hermes agent"),
        process_names=("hermes.exe",),
        cmdline_keywords=("hermes",),
        log_dirs=("~/.hermes",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="pi",
        display_name="pi",
        monogram="π",
        brand_color="#f43f5e",
        icon_style="pi",
        aliases=("pi-agent", "pi-coding-agent"),
        process_names=("pi.exe",),
        cmdline_keywords=("@mariozechner/pi-coding-agent", "pi-agent"),
        log_dirs=("~/.pi",),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="openclaw",
        display_name="OpenClaw",
        monogram="OW",
        brand_color="#fb7185",
        icon_style="openclaw",
        aliases=("open-claw",),
        process_names=("openclaw.exe",),
        cmdline_keywords=("openclaw",),
        log_dirs=("~/.openclaw",),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="amp",
        display_name="Amp",
        monogram="AM",
        brand_color="#ef4444",
        icon_style="amp",
        aliases=("sourcegraph-amp", "ampcode"),
        process_names=("amp.exe",),
        cmdline_keywords=("@sourcegraph/amp", "amp"),
        log_dirs=("~/.amp", "~/.local/share/amp"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="workbuddy",
        display_name="WorkBuddy",
        monogram="WB",
        brand_color="#0ea5e9",
        icon_style="monogram_ring",
        aliases=("work-buddy",),
        process_names=("workbuddy.exe",),
        cmdline_keywords=("workbuddy",),
        log_dirs=("~/.workbuddy", "%APPDATA%/WorkBuddy"),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="trae",
        display_name="TRAE",
        monogram="TR",
        brand_color="#22c55e",
        icon_style="trae",
        aliases=("trae-ide", "bytedance-trae"),
        process_names=("trae.exe",),
        cmdline_keywords=("trae",),
        log_dirs=("~/.trae", "%APPDATA%/Trae"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="deepseek",
        display_name="DeepSeek Harness",
        monogram="DS",
        brand_color="#4f86f7",
        icon_style="deepseek",
        aliases=("harness", "deepseek-harness", "deepseek harness"),
        process_names=("deepseek.exe", "harness.exe"),
        cmdline_keywords=("deepseek", "harness"),
        log_dirs=("~/.deepseek", "~/.harness"),
        has_quota_hint=False,
    ),
    AgentSpec(
        provider="minimax",
        display_name="MiniMax Code",
        monogram="MM",
        brand_color="#ec4899",
        icon_style="monogram_diamond",
        aliases=("minimax-code", "minimax code"),
        process_names=("minimax.exe",),
        cmdline_keywords=("minimax",),
        log_dirs=("~/.minimax",),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="qoderwork",
        display_name="QoderWork",
        monogram="QW",
        brand_color="#06b6d4",
        icon_style="monogram_hex",
        aliases=("qoder-work",),
        process_names=("qoderwork.exe",),
        cmdline_keywords=("qoderwork",),
        log_dirs=("~/.qoderwork", "%APPDATA%/QoderWork"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="comate",
        display_name="Comate",
        monogram="CM",
        brand_color="#2563eb",
        icon_style="monogram_ring",
        aliases=("comate-ide", "baidu-comate", "文心快码"),
        process_names=("comate.exe",),
        cmdline_keywords=("comate",),
        log_dirs=("~/.comate", "%APPDATA%/Comate"),
        has_quota_hint=True,
    ),
    AgentSpec(
        provider="cindy",
        display_name="Cindy",
        monogram="CD",
        brand_color="#d946ef",
        icon_style="monogram_diamond",
        aliases=("cindy-agent",),
        process_names=("cindy.exe",),
        cmdline_keywords=("cindy",),
        log_dirs=("~/.cindy", "%APPDATA%/Cindy"),
        has_quota_hint=False,
    ),
)

_LOOKUP: dict[str, AgentSpec] = {}
for _spec in AGENT_REGISTRY:
    _LOOKUP[_spec.provider.lower()] = _spec
    _LOOKUP[_spec.display_name.lower()] = _spec
    for _al in _spec.aliases:
        _LOOKUP[_al.lower()] = _spec

_DYNAMIC_PALETTE = (
    "#9d95ff",
    "#38bdf8",
    "#34d399",
    "#fbbf24",
    "#f472b6",
    "#fb923c",
    "#a78bfa",
    "#22d3ee",
)


def resolve_agent_spec(provider_or_name: str) -> AgentSpec:
    """Resolve any registered agent name/alias, or synthesize an adaptive spec for unknown agents."""
    raw = (provider_or_name or "").strip()
    key = raw.lower()
    if key in _LOOKUP:
        return _LOOKUP[key]

    # Normalized token fallback (strip spaces, hyphens, underscores)
    compact = key.replace(" ", "").replace("-", "").replace("_", "")
    for k, spec in _LOOKUP.items():
        if k.replace(" ", "").replace("-", "").replace("_", "") == compact:
            return spec

    # Synthesize adaptive spec for any arbitrary future/custom agent
    clean_name = raw or "Custom Agent"
    words = [w for w in clean_name.replace("-", " ").replace("_", " ").split() if w]
    if len(words) >= 2:
        mono = (words[0][0] + words[1][0]).upper()
    elif words:
        mono = words[0][:2].upper()
    else:
        mono = "AI"
    digest = hashlib.md5(key.encode("utf-8", errors="ignore")).digest()
    color = _DYNAMIC_PALETTE[digest[0] % len(_DYNAMIC_PALETTE)]
    return AgentSpec(
        provider=key or "custom",
        display_name=clean_name,
        monogram=mono,
        brand_color=color,
        icon_style="monogram_hex",
    )


def expand_log_dir(raw_path: str) -> str:
    """Expand ~ and Windows %VAR% environment paths."""
    return os.path.expandvars(os.path.expanduser(raw_path))
