"""Built-in VoltAgent/awesome-design-md themes + Cement White Frosted Glass default + online DESIGN.md importer."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Optional
from urllib.request import Request, urlopen

from .models import AgentStatus

_CUSTOM_THEMES_PATH = Path(__file__).resolve().parent.parent / "custom_themes.json"


@dataclass(frozen=True)
class StatusStyle:
    accent: str       # Theme-independent headline & glyph color
    prompt_fg: str    # Theme-independent prompt text color (never follows theme)
    pill_bg: str      # Status badge background
    pill_fg: str      # Status badge text color
    card_wash: str    # Subtle urgent card tint
    bar_glow: str     # Top bar color


# Task status typography colors NEVER change with theme:
UNIVERSAL_STATUS_COLORS: dict[AgentStatus, StatusStyle] = {
    AgentStatus.WORKING: StatusStyle(
        accent="#1A73E8",
        prompt_fg="#1557B0",
        pill_bg="#E8F0FE",
        pill_fg="#174EA6",
        card_wash="#F3F8FF",
        bar_glow="#1A73E8",
    ),
    AgentStatus.NEEDS_APPROVAL: StatusStyle(
        accent="#EA580C",
        prompt_fg="#C2410C",
        pill_bg="#FFEDD5",
        pill_fg="#9A3412",
        card_wash="#FFF7ED",
        bar_glow="#EA580C",
    ),
    AgentStatus.NEEDS_INPUT: StatusStyle(
        accent="#9333EA",
        prompt_fg="#7E22CE",
        pill_bg="#F3E8FF",
        pill_fg="#6B21A8",
        card_wash="#FAF5FF",
        bar_glow="#9333EA",
    ),
    AgentStatus.ERROR: StatusStyle(
        accent="#D93025",
        prompt_fg="#B31412",
        pill_bg="#FCE8E6",
        pill_fg="#A50E0E",
        card_wash="#FEF2F2",
        bar_glow="#D93025",
    ),
    AgentStatus.DONE: StatusStyle(
        accent="#188038",
        prompt_fg="#137333",
        pill_bg="#E6F4EA",
        pill_fg="#0D652D",
        card_wash="#F2FBF5",
        bar_glow="#188038",
    ),
    AgentStatus.STALE: StatusStyle(
        accent="#B06000",
        prompt_fg="#92400E",
        pill_bg="#FEF3C7",
        pill_fg="#78350F",
        card_wash="#FFFBEB",
        bar_glow="#B06000",
    ),
    AgentStatus.IDLE: StatusStyle(
        accent="#5F6368",
        prompt_fg="#5F6368",
        pill_bg="#F1F3F4",
        pill_fg="#3C4043",
        card_wash="#FFFFFF",
        bar_glow="#DADCE0",
    ),
}

# For dark-mode themes keep exact same vivid status font hues, tuned pill contrast for dark glass
DARK_STATUS_COLORS: dict[AgentStatus, StatusStyle] = {
    AgentStatus.WORKING: StatusStyle("#4DA3FF", "#60A5FA", "#172554", "#93C5FD", "#141D2E", "#4DA3FF"),
    AgentStatus.NEEDS_APPROVAL: StatusStyle("#FF8709", "#FB923C", "#431407", "#FDBA74", "#261910", "#FF8709"),
    AgentStatus.NEEDS_INPUT: StatusStyle("#C084FC", "#D8B4FE", "#3B0764", "#E9D5FF", "#20142E", "#C084FC"),
    AgentStatus.ERROR: StatusStyle("#FF5F57", "#F87171", "#450A0A", "#FCA5A5", "#291416", "#FF5F57"),
    AgentStatus.DONE: StatusStyle("#34D399", "#4ADE80", "#052E16", "#86EFAC", "#12241C", "#34D399"),
    AgentStatus.STALE: StatusStyle("#FBBF24", "#FCD34D", "#451A03", "#FDE68A", "#241E12", "#FBBF24"),
    AgentStatus.IDLE: StatusStyle("#9CA3AF", "#9CA3AF", "#1F2937", "#D1D5DB", "#181B20", "#4B5563"),
}


@dataclass(frozen=True)
class DesignTheme:
    theme_id: str
    name: str
    subtitle: str
    source_slug: str
    is_dark: bool
    bg: str
    bg_blob1: str
    bg_blob2: str
    card: str
    card_elevated: str
    border: str
    divider: str
    ink_primary: str
    ink_secondary: str
    ink_muted: str
    track_bg: str
    accent_primary: str
    quota_high: str
    quota_mid: str
    quota_low: str

    def status_style(self, st: AgentStatus) -> StatusStyle:
        return (DARK_STATUS_COLORS if self.is_dark else UNIVERSAL_STATUS_COLORS)[st]

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme_id": self.theme_id,
            "name": self.name,
            "subtitle": self.subtitle,
            "source_slug": self.source_slug,
            "is_dark": self.is_dark,
            "bg": self.bg,
            "bg_blob1": self.bg_blob1,
            "bg_blob2": self.bg_blob2,
            "card": self.card,
            "card_elevated": self.card_elevated,
            "border": self.border,
            "divider": self.divider,
            "ink_primary": self.ink_primary,
            "ink_secondary": self.ink_secondary,
            "ink_muted": self.ink_muted,
            "track_bg": self.track_bg,
            "accent_primary": self.accent_primary,
            "quota_high": self.quota_high,
            "quota_mid": self.quota_mid,
            "quota_low": self.quota_low,
        }


BUILTIN_THEMES: tuple[DesignTheme, ...] = (
    DesignTheme(
        theme_id="cement_frost",
        name="水泥白磨砂 (默认 · 匹配白色喷漆)",
        subtitle="柔和暖水泥白 + 磨砂玻璃通透光泽，专为利民白色烤漆边框调校",
        source_slug="custom/cement-frost",
        is_dark=False,
        bg="#E9EAE6",
        bg_blob1="#DDE4ED",
        bg_blob2="#F4F3EF",
        card="#F8F8F6",
        card_elevated="#EFF1ED",
        border="#FFFFFF",
        divider="#DCDEE0",
        ink_primary="#1E2328",
        ink_secondary="#555C64",
        ink_muted="#7E858D",
        track_bg="#DFE3E8",
        accent_primary="#1A73E8",
        quota_high="#188038",
        quota_mid="#E37400",
        quota_low="#D93025",
    ),
    DesignTheme(
        theme_id="google_gemini",
        name="Google Gemini 晴空亮白",
        subtitle="来自 awesome-design-md/gemini · 柔和天雾白与 Google 蓝光晕",
        source_slug="gemini",
        is_dark=False,
        bg="#EDF2FA",
        bg_blob1="#D3E3FD",
        bg_blob2="#E8F0FE",
        card="#FFFFFF",
        card_elevated="#F4F7FC",
        border="#FFFFFF",
        divider="#E1E7F0",
        ink_primary="#1F2937",
        ink_secondary="#4B5563",
        ink_muted="#6B7280",
        track_bg="#E2E8F0",
        accent_primary="#1A73E8",
        quota_high="#188038",
        quota_mid="#E37400",
        quota_low="#D93025",
    ),
    DesignTheme(
        theme_id="apple",
        name="Apple Ceramic 陶瓷白",
        subtitle="来自 awesome-design-md/apple · 极致纯净毛玻璃与克制留白",
        source_slug="apple",
        is_dark=False,
        bg="#F5F5F7",
        bg_blob1="#E2E8F4",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F2F2F5",
        border="#FFFFFF",
        divider="#E5E5EA",
        ink_primary="#1D1D1F",
        ink_secondary="#515154",
        ink_muted="#86868B",
        track_bg="#E5E5EA",
        accent_primary="#0071E3",
        quota_high="#28A745",
        quota_mid="#FF9500",
        quota_low="#FF3B30",
    ),
    DesignTheme(
        theme_id="claude",
        name="Claude 暖象牙陶土",
        subtitle="来自 awesome-design-md/claude · 温暖象牙纸张质感 + 赤陶橙",
        source_slug="claude",
        is_dark=False,
        bg="#F4F1EA",
        bg_blob1="#EDE2D5",
        bg_blob2="#FAF8F3",
        card="#FAF8F4",
        card_elevated="#EFECE4",
        border="#FFFFFF",
        divider="#E4DFD4",
        ink_primary="#1C1917",
        ink_secondary="#57534E",
        ink_muted="#78716C",
        track_bg="#E7E2D8",
        accent_primary="#D97757",
        quota_high="#15803D",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="anthropic",
        name="Anthropic 燕麦纸韵",
        subtitle="来自 awesome-design-md/anthropic · 高级燕麦灰白与编辑排版",
        source_slug="anthropic",
        is_dark=False,
        bg="#F0EFEA",
        bg_blob1="#E6DFD3",
        bg_blob2="#F8F7F4",
        card="#FAF9F5",
        card_elevated="#EEEDE7",
        border="#FFFFFF",
        divider="#DFDDD4",
        ink_primary="#141413",
        ink_secondary="#53524C",
        ink_muted="#828078",
        track_bg="#E3E1D8",
        accent_primary="#CC785C",
        quota_high="#16A34A",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="openai",
        name="OpenAI 极简画廊白",
        subtitle="来自 awesome-design-md/openai · 冷静单色画廊风格",
        source_slug="openai",
        is_dark=False,
        bg="#EFEFEF",
        bg_blob1="#E0E4E8",
        bg_blob2="#FAFAFA",
        card="#FFFFFF",
        card_elevated="#F5F5F5",
        border="#FFFFFF",
        divider="#E5E5E5",
        ink_primary="#0D0D0D",
        ink_secondary="#525252",
        ink_muted="#737373",
        track_bg="#E5E5E5",
        accent_primary="#10A37F",
        quota_high="#10A37F",
        quota_mid="#D97706",
        quota_low="#EF4444",
    ),
    DesignTheme(
        theme_id="deepseek",
        name="DeepSeek 冰穹玻璃蓝",
        subtitle="来自 awesome-design-md/deepseek · 淡天蓝磨砂玻璃与鲸蓝点缀",
        source_slug="deepseek",
        is_dark=False,
        bg="#EAF0FA",
        bg_blob1="#D6E4FF",
        bg_blob2="#F5F8FF",
        card="#FFFFFF",
        card_elevated="#F0F5FF",
        border="#FFFFFF",
        divider="#DCE6F7",
        ink_primary="#111827",
        ink_secondary="#4B5563",
        ink_muted="#6B7280",
        track_bg="#DDE6F5",
        accent_primary="#4D6BFE",
        quota_high="#16A34A",
        quota_mid="#EA580C",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="perplexity",
        name="Perplexity 青瓷纸感",
        subtitle="来自 awesome-design-md/perplexity · 米白底色 + 青黛点缀",
        source_slug="perplexity",
        is_dark=False,
        bg="#F3F3EE",
        bg_blob1="#DCECED",
        bg_blob2="#FAFBF7",
        card="#FCFCF9",
        card_elevated="#EFF2EE",
        border="#FFFFFF",
        divider="#E2E5DF",
        ink_primary="#13343B",
        ink_secondary="#495E63",
        ink_muted="#6D8085",
        track_bg="#DEE4E3",
        accent_primary="#20808D",
        quota_high="#15803D",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="notion",
        name="Notion 暖白手账",
        subtitle="来自 awesome-design-md/notion · 轻盈米白工作区质感",
        source_slug="notion",
        is_dark=False,
        bg="#F7F6F3",
        bg_blob1="#E9E7DF",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F4F3EE",
        border="#FFFFFF",
        divider="#E6E4DD",
        ink_primary="#37352F",
        ink_secondary="#6B6860",
        ink_muted="#9B9A97",
        track_bg="#E8E6E0",
        accent_primary="#2383E2",
        quota_high="#0F7B6C",
        quota_mid="#D9730D",
        quota_low="#E03E3E",
    ),
    DesignTheme(
        theme_id="vercel",
        name="Vercel Geist 锐白",
        subtitle="来自 awesome-design-md/vercel · 纯净冷灰白与高对比排版",
        source_slug="vercel",
        is_dark=False,
        bg="#FAFAFA",
        bg_blob1="#EAEAEA",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F4F4F5",
        border="#FFFFFF",
        divider="#E4E4E7",
        ink_primary="#171717",
        ink_secondary="#525252",
        ink_muted="#737373",
        track_bg="#E5E5E5",
        accent_primary="#0070F3",
        quota_high="#16A34A",
        quota_mid="#F5A623",
        quota_low="#EE0000",
    ),
    DesignTheme(
        theme_id="stripe",
        name="Stripe 晴雾蓝白",
        subtitle="来自 awesome-design-md/stripe · 优雅金融级白底与靛蓝渐变",
        source_slug="stripe",
        is_dark=False,
        bg="#F6F9FC",
        bg_blob1="#E3E8F8",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F2F6FA",
        border="#FFFFFF",
        divider="#E3E8EE",
        ink_primary="#0A2540",
        ink_secondary="#425466",
        ink_muted="#697386",
        track_bg="#E3E8EE",
        accent_primary="#635BFF",
        quota_high="#00A66C",
        quota_mid="#D97706",
        quota_low="#DF1B41",
    ),
    DesignTheme(
        theme_id="figma",
        name="Figma 工作室浅灰",
        subtitle="来自 awesome-design-md/figma · 创意工坊浅灰画布",
        source_slug="figma",
        is_dark=False,
        bg="#F2F2F2",
        bg_blob1="#E6E1F9",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F5F5F5",
        border="#FFFFFF",
        divider="#E5E5E5",
        ink_primary="#1E1E1E",
        ink_secondary="#5C5C5C",
        ink_muted="#8C8C8C",
        track_bg="#E5E5E5",
        accent_primary="#0D99FF",
        quota_high="#14AE5C",
        quota_mid="#FFA629",
        quota_low="#F24822",
    ),
    DesignTheme(
        theme_id="mistral",
        name="Mistral 暖阳法式极简",
        subtitle="来自 awesome-design-md/mistral.ai · 暖沙白底与琥珀金",
        source_slug="mistral.ai",
        is_dark=False,
        bg="#FAF6EE",
        bg_blob1="#F5E5C8",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F6F0E4",
        border="#FFFFFF",
        divider="#EAE0CF",
        ink_primary="#1E1B18",
        ink_secondary="#5C5346",
        ink_muted="#8A7E6E",
        track_bg="#EAE2D3",
        accent_primary="#F54E00",
        quota_high="#15803D",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="airbnb",
        name="Airbnb 柔珊瑚白",
        subtitle="来自 awesome-design-md/airbnb · 通透纯白卡片与柔和珊瑚点缀",
        source_slug="airbnb",
        is_dark=False,
        bg="#F7F7F7",
        bg_blob1="#FFE4E6",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F7F7F7",
        border="#FFFFFF",
        divider="#EBEBEB",
        ink_primary="#222222",
        ink_secondary="#595959",
        ink_muted="#717171",
        track_bg="#EBEBEB",
        accent_primary="#FF385C",
        quota_high="#008A05",
        quota_mid="#E07912",
        quota_low="#C13515",
    ),
    DesignTheme(
        theme_id="huggingface",
        name="Hugging Face 亮白实验室",
        subtitle="来自 awesome-design-md/huggingface · 明亮科研白 + 暖黄高亮",
        source_slug="huggingface",
        is_dark=False,
        bg="#F4F5F7",
        bg_blob1="#FEF3C7",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F8F9FA",
        border="#FFFFFF",
        divider="#E5E7EB",
        ink_primary="#111827",
        ink_secondary="#4B5563",
        ink_muted="#6B7280",
        track_bg="#E5E7EB",
        accent_primary="#FF9D00",
        quota_high="#16A34A",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="v0",
        name="v0 纸感灰白",
        subtitle="来自 awesome-design-md/v0 · 极简灰白画布 + 锐利排版",
        source_slug="v0",
        is_dark=False,
        bg="#F2F2F0",
        bg_blob1="#E4E4E0",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F6F6F4",
        border="#FFFFFF",
        divider="#E4E4E1",
        ink_primary="#18181B",
        ink_secondary="#52525B",
        ink_muted="#71717A",
        track_bg="#E4E4E7",
        accent_primary="#18181B",
        quota_high="#16A34A",
        quota_mid="#D97706",
        quota_low="#DC2626",
    ),
    DesignTheme(
        theme_id="linear",
        name="Linear 精密深空",
        subtitle="来自 awesome-design-md/linear.app · 幽暗金属玻璃 + 霓虹紫蓝",
        source_slug="linear.app",
        is_dark=True,
        bg="#0B0C10",
        bg_blob1="#1D2240",
        bg_blob2="#161822",
        card="#14161D",
        card_elevated="#1B1E28",
        border="#2B3040",
        divider="#232734",
        ink_primary="#F7F8F8",
        ink_secondary="#B4BCD0",
        ink_muted="#7A8299",
        track_bg="#232734",
        accent_primary="#5E6AD2",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
    DesignTheme(
        theme_id="cursor",
        name="Cursor 暗夜石板",
        subtitle="来自 awesome-design-md/cursor · 开发者暗灰磨砂界面",
        source_slug="cursor",
        is_dark=True,
        bg="#111214",
        bg_blob1="#1E293B",
        bg_blob2="#181A1F",
        card="#181A1F",
        card_elevated="#20232A",
        border="#2D313B",
        divider="#262932",
        ink_primary="#F3F4F6",
        ink_secondary="#9CA3AF",
        ink_muted="#6B7280",
        track_bg="#262932",
        accent_primary="#38BDF8",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
    DesignTheme(
        theme_id="supabase",
        name="Supabase 翡翠暗夜",
        subtitle="来自 awesome-design-md/supabase · 深碳灰底色 + 翡翠绿",
        source_slug="supabase",
        is_dark=True,
        bg="#121212",
        bg_blob1="#103325",
        bg_blob2="#181818",
        card="#1A1A1A",
        card_elevated="#222222",
        border="#2E2E2E",
        divider="#272727",
        ink_primary="#EDEDED",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#27272A",
        accent_primary="#3ECF8E",
        quota_high="#3ECF8E",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
    DesignTheme(
        theme_id="voltagent",
        name="VoltAgent 虚空极光",
        subtitle="来自 awesome-design-md/voltagent · 极夜黑底 + 翡翠终端",
        source_slug="voltagent",
        is_dark=True,
        bg="#0A0E12",
        bg_blob1="#0D3326",
        bg_blob2="#111820",
        card="#11161C",
        card_elevated="#171E26",
        border="#24303C",
        divider="#1D2731",
        ink_primary="#F1F5F9",
        ink_secondary="#94A3B8",
        ink_muted="#64748B",
        track_bg="#1E293B",
        accent_primary="#10B981",
        quota_high="#10B981",
        quota_mid="#F59E0B",
        quota_low="#EF4444",
    ),
    DesignTheme(
        theme_id="raycast",
        name="Raycast 炭黑绯红",
        subtitle="来自 awesome-design-md/raycast · 沉稳暗灰磨砂 + 绯红点缀",
        source_slug="raycast",
        is_dark=True,
        bg="#121214",
        bg_blob1="#3B1219",
        bg_blob2="#1A1A1E",
        card="#19191C",
        card_elevated="#222227",
        border="#2E2E35",
        divider="#27272E",
        ink_primary="#F4F4F5",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#27272A",
        accent_primary="#FF6363",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF6363",
    ),
    DesignTheme(
        theme_id="midjourney",
        name="Midjourney 午夜靛蓝",
        subtitle="来自 awesome-design-md/midjourney · 靛蓝夜色玻璃质感",
        source_slug="midjourney",
        is_dark=True,
        bg="#0C0F1D",
        bg_blob1="#1E2547",
        bg_blob2="#14182C",
        card="#13172B",
        card_elevated="#1B213D",
        border="#2C345E",
        divider="#232A4D",
        ink_primary="#F3F4F6",
        ink_secondary="#A5B4FC",
        ink_muted="#818CF8",
        track_bg="#232A4D",
        accent_primary="#818CF8",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
    DesignTheme(
        theme_id="spotify",
        name="Spotify 炭绿音乐厅",
        subtitle="来自 awesome-design-md/spotify · 经典深炭灰 + 律动绿",
        source_slug="spotify",
        is_dark=True,
        bg="#121212",
        bg_blob1="#13331F",
        bg_blob2="#181818",
        card="#181818",
        card_elevated="#222222",
        border="#2E2E2E",
        divider="#282828",
        ink_primary="#FFFFFF",
        ink_secondary="#B3B3B3",
        ink_muted="#7A7A7A",
        track_bg="#2A2A2A",
        accent_primary="#1DB954",
        quota_high="#1DB954",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
    DesignTheme(
        theme_id="xai",
        name="xAI 极简星际黑",
        subtitle="来自 awesome-design-md/x.ai · 极简纯黑高对比",
        source_slug="x.ai",
        is_dark=True,
        bg="#09090B",
        bg_blob1="#1E1E24",
        bg_blob2="#121216",
        card="#121215",
        card_elevated="#1A1A1E",
        border="#2A2A30",
        divider="#222228",
        ink_primary="#FAFAFA",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#27272A",
        accent_primary="#E4E4E7",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
    ),
)

_THEME_MAP: dict[str, DesignTheme] = {t.theme_id: t for t in BUILTIN_THEMES}


def _load_custom_themes() -> dict[str, DesignTheme]:
    out: dict[str, DesignTheme] = {}
    if _CUSTOM_THEMES_PATH.exists():
        try:
            raw = json.loads(_CUSTOM_THEMES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("theme_id"):
                        dt = DesignTheme(**item)
                        out[dt.theme_id] = dt
        except Exception:
            pass
    return out


def list_all_themes() -> list[DesignTheme]:
    merged = dict(_THEME_MAP)
    merged.update(_load_custom_themes())
    return list(merged.values())


def get_design_theme(theme_id: str) -> DesignTheme:
    custom = _load_custom_themes()
    if theme_id in custom:
        return custom[theme_id]
    if theme_id in _THEME_MAP:
        return _THEME_MAP[theme_id]
    # Alias mapping for backward compatibility
    if theme_id == "obsidian":
        return _THEME_MAP["linear"]
    if theme_id == "google_light":
        return _THEME_MAP["google_gemini"]
    return _THEME_MAP["cement_frost"]


def _lum(hex_c: str) -> float:
    s = hex_c.lstrip("#")
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def import_design_md_theme(slug_or_url: str) -> DesignTheme:
    """Download any DESIGN.md from VoltAgent/awesome-design-md and convert to DesignTheme."""
    raw_in = slug_or_url.strip()
    if raw_in.startswith(("http://", "https://")):
        url = raw_in
        slug = raw_in.rstrip("/").split("/")[-2] if raw_in.endswith(".md") else raw_in.rstrip("/").split("/")[-1]
    else:
        slug = raw_in.strip("/")
        url = f"https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/design-md/{slug}/DESIGN.md"

    req = Request(url, headers={"User-Agent": "TrofeoGlance/2.0"})
    text = urlopen(req, timeout=12).read().decode("utf-8", errors="ignore")
    hexes = re.findall(r"#[0-9a-fA-F]{6}", text)
    # Deduplicate while preserving order
    uniq: list[str] = []
    for h in hexes:
        hu = h.upper()
        if hu not in uniq:
            uniq.append(hu)

    lights = [h for h in uniq if _lum(h) > 0.78]
    darks = [h for h in uniq if _lum(h) < 0.24]
    accents = [h for h in uniq if 0.24 <= _lum(h) <= 0.78]

    is_dark = len(darks) > len(lights) and text.lower().find("dark") < 600 and len(lights) < 3
    if is_dark:
        bg = darks[0] if darks else "#0E1117"
        card = darks[1] if len(darks) > 1 else "#161B22"
        accent = accents[0] if accents else "#58A6FF"
        dt = DesignTheme(
            theme_id=f"md_{re.sub(r'[^a-z0-9_]', '_', slug.lower())}",
            name=f"{slug} (awesome-design-md)",
            subtitle=f"在线导入自 VoltAgent/awesome-design-md/{slug}",
            source_slug=slug,
            is_dark=True,
            bg=bg,
            bg_blob1=accent,
            bg_blob2=card,
            card=card,
            card_elevated="#1F242D",
            border="#30363D",
            divider="#262C36",
            ink_primary="#F0F6FC",
            ink_secondary="#B1BAC4",
            ink_muted="#8B949E",
            track_bg="#262C36",
            accent_primary=accent,
            quota_high="#34D399",
            quota_mid="#FBBF24",
            quota_low="#FF5F57",
        )
    else:
        bg = lights[0] if lights else "#EAEAE6"
        card = lights[1] if len(lights) > 1 else "#FFFFFF"
        accent = accents[0] if accents else "#1A73E8"
        dt = DesignTheme(
            theme_id=f"md_{re.sub(r'[^a-z0-9_]', '_', slug.lower())}",
            name=f"{slug} (awesome-design-md)",
            subtitle=f"在线导入自 VoltAgent/awesome-design-md/{slug}",
            source_slug=slug,
            is_dark=False,
            bg=bg,
            bg_blob1=accents[1] if len(accents) > 1 else "#DCE5F2",
            bg_blob2="#FFFFFF",
            card=card,
            card_elevated="#F3F4F6",
            border="#FFFFFF",
            divider="#E2E5EA",
            ink_primary="#1F2937",
            ink_secondary="#4B5563",
            ink_muted="#6B7280",
            track_bg="#E2E8F0",
            accent_primary=accent,
            quota_high="#188038",
            quota_mid="#E37400",
            quota_low="#D93025",
        )

    existing = _load_custom_themes()
    existing[dt.theme_id] = dt
    _CUSTOM_THEMES_PATH.write_text(
        json.dumps([t.to_dict() for t in existing.values()], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return dt
