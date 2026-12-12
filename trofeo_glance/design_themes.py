"""Company-distinct Design Languages (VoltAgent/awesome-design-md) + Cement White Frosted Glass."""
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
    accent: str
    prompt_fg: str
    pill_bg: str
    pill_fg: str
    card_wash: str
    bar_glow: str


# Task status font colors NEVER change with theme:
UNIVERSAL_STATUS_COLORS: dict[AgentStatus, StatusStyle] = {
    AgentStatus.WORKING: StatusStyle("#1A73E8", "#1557B0", "#E8F0FE", "#174EA6", "#F3F8FF", "#1A73E8"),
    AgentStatus.NEEDS_APPROVAL: StatusStyle("#EA580C", "#C2410C", "#FFEDD5", "#9A3412", "#FFF7ED", "#EA580C"),
    AgentStatus.NEEDS_INPUT: StatusStyle("#9333EA", "#7E22CE", "#F3E8FF", "#6B21A8", "#FAF5FF", "#9333EA"),
    AgentStatus.ERROR: StatusStyle("#D93025", "#B31412", "#FCE8E6", "#A50E0E", "#FEF2F2", "#D93025"),
    AgentStatus.DONE: StatusStyle("#188038", "#137333", "#E6F4EA", "#0D652D", "#F2FBF5", "#188038"),
    AgentStatus.STALE: StatusStyle("#B06000", "#92400E", "#FEF3C7", "#78350F", "#FFFBEB", "#B06000"),
    AgentStatus.IDLE: StatusStyle("#5F6368", "#5F6368", "#F1F3F4", "#3C4043", "#FFFFFF", "#DADCE0"),
}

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
    # Structural company design-language traits (makes every theme unmistakably distinct!)
    radius: int = 24
    bg_pattern: str = "blobs"         # blobs | google_aurora | dots | grid | stripe_mesh | paper_rules | figma_canvas | scanlines | radial_glow
    chrome_style: str = "none"        # none | google_4bar | macos_dots | claude_spine | figma_handles | vercel_crosshair | linear_beam | stripe_mesh | notion_callout | spotify_eq | terminal_cyber | sky_glass
    font_style: str = "sans"          # sans | editorial_serif | mono_tech
    bar_style: str = "capsule"        # capsule | segmented | sharp | google_4
    frost_override: Optional[float] = None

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
            "radius": self.radius,
            "bg_pattern": self.bg_pattern,
            "chrome_style": self.chrome_style,
            "font_style": self.font_style,
            "bar_style": self.bar_style,
            "frost_override": self.frost_override,
        }


BUILTIN_THEMES: tuple[DesignTheme, ...] = (
    DesignTheme(
        theme_id="cement_frost",
        name="水泥白磨砂",
        subtitle="",
        source_slug="custom/cement-frost",
        is_dark=False,
        bg="#E8E9E4",
        bg_blob1="#D6DFEC",
        bg_blob2="#F5F4EF",
        card="#F8F8F6",
        card_elevated="#EEF0EC",
        border="#FFFFFF",
        divider="#DCDEE0",
        ink_primary="#1E2328",
        ink_secondary="#555C64",
        ink_muted="#7E858D",
        track_bg="#DDE1E6",
        accent_primary="#1A73E8",
        quota_high="#188038",
        quota_mid="#E37400",
        quota_low="#D93025",
        radius=24,
        bg_pattern="blobs",
        chrome_style="none",
        font_style="sans",
        bar_style="capsule",
    ),
    DesignTheme(
        theme_id="google_gemini",
        name="Google Gemini",
        subtitle="",
        source_slug="gemini",
        is_dark=False,
        bg="#E8F0FE",
        bg_blob1="#A8C7FA",
        bg_blob2="#FDE293",
        card="#FFFFFF",
        card_elevated="#E8F0FE",
        border="#FFFFFF",
        divider="#D2E3FC",
        ink_primary="#1F1F1F",
        ink_secondary="#444746",
        ink_muted="#747775",
        track_bg="#D3E3FD",
        accent_primary="#1A73E8",
        quota_high="#1E8E3E",
        quota_mid="#F9AB00",
        quota_low="#D93025",
        radius=32,
        bg_pattern="google_aurora",
        chrome_style="google_4bar",
        font_style="sans",
        bar_style="google_4",
    ),
    DesignTheme(
        theme_id="apple",
        name="Apple Liquid Glass",
        subtitle="",
        source_slug="apple",
        is_dark=False,
        bg="#ECEFF5",
        bg_blob1="#C7D7F5",
        bg_blob2="#F7E4EC",
        card="#FFFFFF",
        card_elevated="#F2F4F8",
        border="#FFFFFF",
        divider="#E5E5EA",
        ink_primary="#1D1D1F",
        ink_secondary="#424245",
        ink_muted="#86868B",
        track_bg="#E5E5EA",
        accent_primary="#0071E3",
        quota_high="#34C759",
        quota_mid="#FF9500",
        quota_low="#FF3B30",
        radius=28,
        bg_pattern="blobs",
        chrome_style="macos_dots",
        font_style="sans",
        bar_style="capsule",
        frost_override=0.66,
    ),
    DesignTheme(
        theme_id="claude",
        name="Claude Paper",
        subtitle="",
        source_slug="claude",
        is_dark=False,
        bg="#F4EFE6",
        bg_blob1="#EBD8C3",
        bg_blob2="#FAF7F2",
        card="#FAF7F2",
        card_elevated="#EFE9DE",
        border="#E4DACB",
        divider="#E4DACB",
        ink_primary="#1F1A17",
        ink_secondary="#594E45",
        ink_muted="#8C7E72",
        track_bg="#E5DDD0",
        accent_primary="#D97757",
        quota_high="#2E7D32",
        quota_mid="#D97706",
        quota_low="#C62828",
        radius=12,
        bg_pattern="paper_rules",
        chrome_style="claude_spine",
        font_style="editorial_serif",
        bar_style="sharp",
        frost_override=0.92,
    ),
    DesignTheme(
        theme_id="anthropic",
        name="Anthropic Oat",
        subtitle="",
        source_slug="anthropic",
        is_dark=False,
        bg="#EFECE5",
        bg_blob1="#E2D9C8",
        bg_blob2="#F7F5F0",
        card="#F9F7F2",
        card_elevated="#EAE6DC",
        border="#DBD5C9",
        divider="#DFD9CC",
        ink_primary="#141413",
        ink_secondary="#52504A",
        ink_muted="#827F77",
        track_bg="#DFDAD0",
        accent_primary="#CC785C",
        quota_high="#15803D",
        quota_mid="#D97706",
        quota_low="#DC2626",
        radius=10,
        bg_pattern="paper_rules",
        chrome_style="claude_spine",
        font_style="editorial_serif",
        bar_style="sharp",
        frost_override=0.94,
    ),
    DesignTheme(
        theme_id="figma",
        name="Figma Canvas",
        subtitle="",
        source_slug="figma",
        is_dark=False,
        bg="#E5E5E5",
        bg_blob1="#D4D4D4",
        bg_blob2="#EFEFEF",
        card="#FFFFFF",
        card_elevated="#F5F5F5",
        border="#D4D4D4",
        divider="#E5E5E5",
        ink_primary="#1E1E1E",
        ink_secondary="#555555",
        ink_muted="#8C8C8C",
        track_bg="#E5E5E5",
        accent_primary="#0D99FF",
        quota_high="#14AE5C",
        quota_mid="#FFA629",
        quota_low="#F24822",
        radius=4,
        bg_pattern="figma_canvas",
        chrome_style="figma_handles",
        font_style="sans",
        bar_style="sharp",
        frost_override=0.95,
    ),
    DesignTheme(
        theme_id="vercel",
        name="Vercel Geist",
        subtitle="",
        source_slug="vercel",
        is_dark=False,
        bg="#FAFAFA",
        bg_blob1="#EAEAEA",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F4F4F5",
        border="#D4D4D8",
        divider="#E4E4E7",
        ink_primary="#000000",
        ink_secondary="#444444",
        ink_muted="#666666",
        track_bg="#E4E4E7",
        accent_primary="#000000",
        quota_high="#0070F3",
        quota_mid="#F5A623",
        quota_low="#EE0000",
        radius=2,
        bg_pattern="grid",
        chrome_style="vercel_crosshair",
        font_style="mono_tech",
        bar_style="sharp",
        frost_override=0.94,
    ),
    DesignTheme(
        theme_id="openai",
        name="OpenAI Editorial",
        subtitle="",
        source_slug="openai",
        is_dark=False,
        bg="#F2F2F2",
        bg_blob1="#E4E4E4",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F7F7F8",
        border="#DCDCDC",
        divider="#EAEAEA",
        ink_primary="#0D0D0D",
        ink_secondary="#4A4A4A",
        ink_muted="#7A7A7A",
        track_bg="#E5E5E5",
        accent_primary="#10A37F",
        quota_high="#10A37F",
        quota_mid="#D97706",
        quota_low="#EF4444",
        radius=8,
        bg_pattern="grid",
        chrome_style="vercel_crosshair",
        font_style="sans",
        bar_style="segmented",
        frost_override=0.92,
    ),
    DesignTheme(
        theme_id="stripe",
        name="Stripe Mesh",
        subtitle="",
        source_slug="stripe",
        is_dark=False,
        bg="#F4F7FB",
        bg_blob1="#635BFF",
        bg_blob2="#00D4FF",
        card="#FFFFFF",
        card_elevated="#F1F5FA",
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
        radius=18,
        bg_pattern="stripe_mesh",
        chrome_style="stripe_mesh",
        font_style="sans",
        bar_style="capsule",
        frost_override=0.80,
    ),
    DesignTheme(
        theme_id="deepseek",
        name="DeepSeek Sky",
        subtitle="",
        source_slug="deepseek",
        is_dark=False,
        bg="#E6EEFA",
        bg_blob1="#B8D2FF",
        bg_blob2="#F4F8FF",
        card="#FFFFFF",
        card_elevated="#EDF3FF",
        border="#FFFFFF",
        divider="#D7E3F7",
        ink_primary="#111827",
        ink_secondary="#4B5563",
        ink_muted="#6B7280",
        track_bg="#D8E3F6",
        accent_primary="#4D6BFE",
        quota_high="#16A34A",
        quota_mid="#EA580C",
        quota_low="#DC2626",
        radius=26,
        bg_pattern="google_aurora",
        chrome_style="sky_glass",
        font_style="sans",
        bar_style="capsule",
        frost_override=0.68,
    ),
    DesignTheme(
        theme_id="notion",
        name="Notion Page",
        subtitle="",
        source_slug="notion",
        is_dark=False,
        bg="#F7F6F3",
        bg_blob1="#EAE7DF",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F1F0EC",
        border="#E5E3DC",
        divider="#E8E6DF",
        ink_primary="#37352F",
        ink_secondary="#6B6860",
        ink_muted="#9B9A97",
        track_bg="#E8E6DF",
        accent_primary="#2383E2",
        quota_high="#0F7B6C",
        quota_mid="#D9730D",
        quota_low="#E03E3E",
        radius=10,
        bg_pattern="dots",
        chrome_style="notion_callout",
        font_style="sans",
        bar_style="sharp",
        frost_override=0.90,
    ),
    DesignTheme(
        theme_id="perplexity",
        name="Perplexity Teal",
        subtitle="",
        source_slug="perplexity",
        is_dark=False,
        bg="#F0F3F2",
        bg_blob1="#CFE5E7",
        bg_blob2="#FAFBF9",
        card="#FCFCF9",
        card_elevated="#EBF1F1",
        border="#D7E4E5",
        divider="#DDE6E6",
        ink_primary="#13343B",
        ink_secondary="#455B60",
        ink_muted="#6D8085",
        track_bg="#DAE3E3",
        accent_primary="#20808D",
        quota_high="#15803D",
        quota_mid="#D97706",
        quota_low="#DC2626",
        radius=14,
        bg_pattern="dots",
        chrome_style="notion_callout",
        font_style="editorial_serif",
        bar_style="capsule",
    ),
    DesignTheme(
        theme_id="mistral",
        name="Mistral Sun",
        subtitle="",
        source_slug="mistral.ai",
        is_dark=False,
        bg="#FAF4E8",
        bg_blob1="#FAD89B",
        bg_blob2="#FFFDF7",
        card="#FFFFFF",
        card_elevated="#F8EFE0",
        border="#F0DFC2",
        divider="#EAE0CF",
        ink_primary="#1E1B18",
        ink_secondary="#5C5346",
        ink_muted="#8A7E6E",
        track_bg="#EAE2D3",
        accent_primary="#F54E00",
        quota_high="#15803D",
        quota_mid="#F59E0B",
        quota_low="#DC2626",
        radius=6,
        bg_pattern="grid",
        chrome_style="claude_spine",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="airbnb",
        name="Airbnb Coral",
        subtitle="",
        source_slug="airbnb",
        is_dark=False,
        bg="#F7F7F7",
        bg_blob1="#FFD7DF",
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
        radius=26,
        bg_pattern="blobs",
        chrome_style="none",
        font_style="sans",
        bar_style="capsule",
    ),
    DesignTheme(
        theme_id="huggingface",
        name="Hugging Face",
        subtitle="",
        source_slug="huggingface",
        is_dark=False,
        bg="#F4F5F7",
        bg_blob1="#FDE68A",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F8F9FA",
        border="#E5E7EB",
        divider="#E5E7EB",
        ink_primary="#111827",
        ink_secondary="#4B5563",
        ink_muted="#6B7280",
        track_bg="#E5E7EB",
        accent_primary="#FF9D00",
        quota_high="#16A34A",
        quota_mid="#D97706",
        quota_low="#DC2626",
        radius=16,
        bg_pattern="dots",
        chrome_style="none",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="v0",
        name="v0 Blueprint",
        subtitle="",
        source_slug="v0",
        is_dark=False,
        bg="#F2F2F0",
        bg_blob1="#E2E2DD",
        bg_blob2="#FFFFFF",
        card="#FFFFFF",
        card_elevated="#F5F5F3",
        border="#D4D4CF",
        divider="#E4E4E1",
        ink_primary="#18181B",
        ink_secondary="#52525B",
        ink_muted="#71717A",
        track_bg="#E4E4E7",
        accent_primary="#18181B",
        quota_high="#16A34A",
        quota_mid="#D97706",
        quota_low="#DC2626",
        radius=4,
        bg_pattern="grid",
        chrome_style="vercel_crosshair",
        font_style="mono_tech",
        bar_style="sharp",
    ),
    DesignTheme(
        theme_id="linear",
        name="Linear Dark",
        subtitle="",
        source_slug="linear.app",
        is_dark=True,
        bg="#08090D",
        bg_blob1="#28305E",
        bg_blob2="#141829",
        card="#11131B",
        card_elevated="#181C28",
        border="#2B3145",
        divider="#202536",
        ink_primary="#F7F8F8",
        ink_secondary="#B4BCD0",
        ink_muted="#7A8299",
        track_bg="#202536",
        accent_primary="#5E6AD2",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
        radius=12,
        bg_pattern="dots",
        chrome_style="linear_beam",
        font_style="mono_tech",
        bar_style="segmented",
        frost_override=0.80,
    ),
    DesignTheme(
        theme_id="cursor",
        name="Cursor Dark",
        subtitle="",
        source_slug="cursor",
        is_dark=True,
        bg="#0F1115",
        bg_blob1="#1D3557",
        bg_blob2="#161920",
        card="#161920",
        card_elevated="#1E222B",
        border="#2E3442",
        divider="#252A36",
        ink_primary="#F3F4F6",
        ink_secondary="#9CA3AF",
        ink_muted="#6B7280",
        track_bg="#252A36",
        accent_primary="#38BDF8",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
        radius=10,
        bg_pattern="scanlines",
        chrome_style="linear_beam",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="supabase",
        name="Supabase Emerald",
        subtitle="",
        source_slug="supabase",
        is_dark=True,
        bg="#0D0F0E",
        bg_blob1="#0F3D2B",
        bg_blob2="#131917",
        card="#151817",
        card_elevated="#1D2220",
        border="#293630",
        divider="#222C27",
        ink_primary="#EDEDED",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#232B27",
        accent_primary="#3ECF8E",
        quota_high="#3ECF8E",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
        radius=8,
        bg_pattern="grid",
        chrome_style="terminal_cyber",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="voltagent",
        name="VoltAgent Terminal",
        subtitle="",
        source_slug="voltagent",
        is_dark=True,
        bg="#070B0E",
        bg_blob1="#0B3B2D",
        bg_blob2="#0F171E",
        card="#0E1419",
        card_elevated="#141D24",
        border="#21353D",
        divider="#1A2930",
        ink_primary="#F1F5F9",
        ink_secondary="#94A3B8",
        ink_muted="#64748B",
        track_bg="#1B2830",
        accent_primary="#10B981",
        quota_high="#10B981",
        quota_mid="#F59E0B",
        quota_low="#EF4444",
        radius=6,
        bg_pattern="scanlines",
        chrome_style="terminal_cyber",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="raycast",
        name="Raycast Crimson",
        subtitle="",
        source_slug="raycast",
        is_dark=True,
        bg="#111113",
        bg_blob1="#4C121D",
        bg_blob2="#1A171C",
        card="#19191D",
        card_elevated="#222228",
        border="#33282E",
        divider="#27272E",
        ink_primary="#F4F4F5",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#27272A",
        accent_primary="#FF6363",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF6363",
        radius=16,
        bg_pattern="radial_glow",
        chrome_style="macos_dots",
        font_style="sans",
        bar_style="capsule",
    ),
    DesignTheme(
        theme_id="midjourney",
        name="Midjourney Indigo",
        subtitle="",
        source_slug="midjourney",
        is_dark=True,
        bg="#0A0D1A",
        bg_blob1="#252E60",
        bg_blob2="#141A33",
        card="#12162A",
        card_elevated="#1A203B",
        border="#2E3766",
        divider="#22294A",
        ink_primary="#F3F4F6",
        ink_secondary="#A5B4FC",
        ink_muted="#818CF8",
        track_bg="#232A4D",
        accent_primary="#818CF8",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
        radius=14,
        bg_pattern="dots",
        chrome_style="linear_beam",
        font_style="mono_tech",
        bar_style="segmented",
    ),
    DesignTheme(
        theme_id="spotify",
        name="Spotify Charcoal",
        subtitle="",
        source_slug="spotify",
        is_dark=True,
        bg="#121212",
        bg_blob1="#144224",
        bg_blob2="#181818",
        card="#181818",
        card_elevated="#242424",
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
        radius=20,
        bg_pattern="radial_glow",
        chrome_style="spotify_eq",
        font_style="sans",
        bar_style="capsule",
    ),
    DesignTheme(
        theme_id="xai",
        name="xAI Monochrome",
        subtitle="",
        source_slug="x.ai",
        is_dark=True,
        bg="#050507",
        bg_blob1="#1C1C22",
        bg_blob2="#101014",
        card="#0E0E11",
        card_elevated="#17171C",
        border="#2B2B33",
        divider="#222228",
        ink_primary="#FAFAFA",
        ink_secondary="#A1A1AA",
        ink_muted="#71717A",
        track_bg="#27272A",
        accent_primary="#E4E4E7",
        quota_high="#34D399",
        quota_mid="#FBBF24",
        quota_low="#FF5F57",
        radius=2,
        bg_pattern="grid",
        chrome_style="vercel_crosshair",
        font_style="mono_tech",
        bar_style="sharp",
    ),
)

_THEME_MAP: dict[str, DesignTheme] = {t.theme_id: t for t in BUILTIN_THEMES}


def _load_custom_themes() -> dict[str, DesignTheme]:
    out: dict[str, DesignTheme] = {}
    if _CUSTOM_THEMES_PATH.exists():
        try:
            raw = json.loads(_CUSTOM_THEMES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                fields = set(DesignTheme.__dataclass_fields__)
                for item in raw:
                    if isinstance(item, dict) and item.get("theme_id"):
                        clean = {k: v for k, v in item.items() if k in fields}
                        dt = DesignTheme(**clean)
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
    raw_in = slug_or_url.strip()
    if raw_in.startswith(("http://", "https://")):
        url = raw_in
        slug = raw_in.rstrip("/").split("/")[-2] if raw_in.endswith(".md") else raw_in.rstrip("/").split("/")[-1]
    else:
        slug = raw_in.strip("/")
        url = f"https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/design-md/{slug}/DESIGN.md"

    req = Request(url, headers={"User-Agent": "TrofeoGlance/2.1"})
    text = urlopen(req, timeout=12).read().decode("utf-8", errors="ignore")
    hexes = re.findall(r"#[0-9a-fA-F]{6}", text)
    uniq: list[str] = []
    for h in hexes:
        hu = h.upper()
        if hu not in uniq:
            uniq.append(hu)

    lights = [h for h in uniq if _lum(h) > 0.78]
    darks = [h for h in uniq if _lum(h) < 0.24]
    accents = [h for h in uniq if 0.24 <= _lum(h) <= 0.78]
    is_dark = len(darks) > len(lights) and text.lower().find("dark") < 600 and len(lights) < 3

    low_t = text.lower()
    font_style = "editorial_serif" if "serif" in low_t[:1500] else ("mono_tech" if "mono" in low_t[:1500] else "sans")
    bg_pattern = "grid" if "grid" in low_t else ("dots" if "dot" in low_t else "blobs")

    if is_dark:
        bg = darks[0] if darks else "#0E1117"
        card = darks[1] if len(darks) > 1 else "#161B22"
        accent = accents[0] if accents else "#58A6FF"
        dt = DesignTheme(
            theme_id=f"md_{re.sub(r'[^a-z0-9_]', '_', slug.lower())}",
            name=slug,
            subtitle="",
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
            radius=12,
            bg_pattern=bg_pattern,
            chrome_style="linear_beam",
            font_style=font_style,
            bar_style="segmented",
        )
    else:
        bg = lights[0] if lights else "#EAEAE6"
        card = lights[1] if len(lights) > 1 else "#FFFFFF"
        accent = accents[0] if accents else "#1A73E8"
        dt = DesignTheme(
            theme_id=f"md_{re.sub(r'[^a-z0-9_]', '_', slug.lower())}",
            name=slug,
            subtitle="",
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
            radius=20,
            bg_pattern=bg_pattern,
            chrome_style="none",
            font_style=font_style,
            bar_style="capsule",
        )

    existing = _load_custom_themes()
    existing[dt.theme_id] = dt
    _CUSTOM_THEMES_PATH.write_text(
        json.dumps([t.to_dict() for t in existing.values()], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return dt
