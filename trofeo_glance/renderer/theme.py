"""Theme compatibility shim re-exporting DesignTheme & color helpers."""
from __future__ import annotations

from ..design_themes import (
    BUILTIN_THEMES,
    DARK_STATUS_COLORS,
    UNIVERSAL_STATUS_COLORS,
    DesignTheme,
    StatusStyle,
    get_design_theme,
    import_design_md_theme,
    list_all_themes,
)


def get_theme(name: str) -> DesignTheme:
    return get_design_theme(name)


ThemePalette = DesignTheme


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    s = h.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def hex_to_rgba(h: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = hex_to_rgb(h)
    return (r, g, b, alpha)


def blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    fr, fg, fb = hex_to_rgb(fg_hex)
    br, bg, bb = hex_to_rgb(bg_hex)
    r = int(round(fr * alpha + br * (1.0 - alpha)))
    g = int(round(fg * alpha + bg * (1.0 - alpha)))
    b = int(round(fb * alpha + bb * (1.0 - alpha)))
    return f"#{r:02x}{g:02x}{b:02x}"


__all__ = [
    "BUILTIN_THEMES",
    "DARK_STATUS_COLORS",
    "UNIVERSAL_STATUS_COLORS",
    "DesignTheme",
    "StatusStyle",
    "get_theme",
    "get_design_theme",
    "import_design_md_theme",
    "list_all_themes",
    "hex_to_rgb",
    "hex_to_rgba",
    "blend_hex",
]
