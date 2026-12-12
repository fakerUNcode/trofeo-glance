"""Official brand PNG/SVG logo loader + weather & status icons."""
from __future__ import annotations

from functools import lru_cache
import math
import os
from pathlib import Path
import sys
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from ..agent_registry import resolve_agent_spec
from ..models import AgentStatus
from .theme import hex_to_rgb, hex_to_rgba

_SS = 3


def _icons_png_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "trofeo_glance" / "assets" / "icons_png"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent / "assets" / "icons_png"


_MONOGRAM_FONTS = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\bahnschrift.ttf",
    r"C:\Windows\Fonts\msyhbd.ttc",
)


@lru_cache(maxsize=16)
def _load_badge_font(px_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in _MONOGRAM_FONTS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=px_size)
            except Exception:
                pass
    return ImageFont.load_default()


@lru_cache(maxsize=512)
def render_agent_icon(
    provider: str,
    size: int,
    fg_hex: Optional[str] = None,
    bg_hex: Optional[str] = None,
    is_dark_surface: bool = False,
) -> Image.Image:
    """Render official rasterized brand SVG logo inside a crisp glass tile (fallback to clean monogram)."""
    spec = resolve_agent_spec(provider)
    png_path = _icons_png_dir() / f"{spec.provider}.png"

    # Build clean rounded tile container
    S = size * _SS
    tile = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    rad = int(S * 0.28)

    if png_path.exists():
        # Official brand logo from lobehub/lobe-icons
        logo = Image.open(png_path).convert("RGBA")
        # For monochrome black logos on dark cards, invert RGB to pure crisp white
        if is_dark_surface and spec.provider in ("codex", "cursor", "grok", "copilot", "windsurf", "cline", "kiro", "goose", "junie", "amp"):
            r_c, g_c, b_c, a_c = logo.split()
            # Check average brightness of opaque pixels
            logo_px = logo.load()
            lw, lh = logo.size
            samples = [logo_px[x, y] for y in range(0, lh, 8) for x in range(0, lw, 8) if logo_px[x, y][3] > 60]
            if samples:
                avg_lum = sum((0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2]) for p in samples) / len(samples)
                if avg_lum < 90:
                    white = Image.new("RGBA", logo.size, (245, 247, 250, 255))
                    white.putalpha(a_c)
                    logo = white

        tile_bg = (255, 255, 255, 235) if not is_dark_surface else (32, 36, 44, 230)
        tile_bd = (225, 230, 238, 220) if not is_dark_surface else (64, 72, 86, 200)
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=rad, fill=tile_bg, outline=tile_bd, width=max(2, int(S * 0.025)))
        inner = int(S * 0.72)
        logo_res = logo.resize((inner, inner), Image.Resampling.LANCZOS)
        off = (S - inner) // 2
        tile.alpha_composite(logo_res, (off, off))
        return tile.resize((size, size), Image.Resampling.LANCZOS)

    # Clean typographic badge fallback only for brands without official SVG in lobe-icons
    bg = bg_hex or spec.brand_color
    br, bg_g, bb = hex_to_rgb(bg)
    lum = (0.299 * br + 0.587 * bg_g + 0.114 * bb) / 255.0
    fg = hex_to_rgba(fg_hex or ("#111827" if lum > 0.72 else "#FFFFFF"), 255)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=rad, fill=hex_to_rgba(bg, 255))
    font = _load_badge_font(int(S * 0.38))
    box = d.textbbox((0, 0), spec.monogram, font=font)
    tx = S / 2.0 - (box[2] - box[0]) / 2.0 - box[0]
    ty = S / 2.0 - (box[3] - box[1]) / 2.0 - box[1]
    d.text((tx, ty), spec.monogram, font=font, fill=fg)
    return tile.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=32)
def render_gps_pin_icon(size: int, color_hex: str) -> Image.Image:
    S = size * _SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = hex_to_rgba(color_hex, 255)
    cx = S * 0.5
    cy = S * 0.38
    r = S * 0.28
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
    d.polygon(
        [(cx - r * 0.86, cy + r * 0.42), (cx + r * 0.86, cy + r * 0.42), (cx, S * 0.92)],
        fill=col,
    )
    hole = r * 0.42
    d.ellipse([cx - hole, cy - hole, cx + hole, cy + hole], fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def render_weather_icon(icon_key: str, size: int, is_dark: bool = False) -> Image.Image:
    S = size * _SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    sun_col = (251, 188, 4, 255)
    cloud_col = (189, 193, 198, 255) if is_dark else (148, 163, 184, 255)
    cloud_hi = (232, 234, 237, 255) if is_dark else (196, 206, 220, 255)
    rain_col = (66, 133, 244, 255)
    bolt_col = (251, 188, 4, 255)
    moon_col = (99, 102, 241, 255)
    cx, cy = S * 0.5, S * 0.5

    def draw_sun(sx: float, sy: float, sr: float) -> None:
        d.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=sun_col)
        sw = max(2, int(S * 0.055))
        for k in range(8):
            ang = k * math.pi / 4.0
            d.line(
                [(sx + math.cos(ang) * sr * 1.32, sy + math.sin(ang) * sr * 1.32),
                 (sx + math.cos(ang) * sr * 1.72, sy + math.sin(ang) * sr * 1.72)],
                fill=sun_col,
                width=sw,
            )

    def draw_cloud(ox: float, oy: float, w: float, col: tuple[int, int, int, int]) -> None:
        h = w * 0.42
        d.rounded_rectangle([ox - w * 0.5, oy - h * 0.15, ox + w * 0.5, oy + h * 0.62], radius=int(h * 0.38), fill=col)
        r1 = w * 0.24
        d.ellipse([ox - w * 0.28 - r1, oy - r1 * 1.25, ox - w * 0.28 + r1, oy + r1 * 0.75], fill=col)
        r2 = w * 0.30
        d.ellipse([ox + w * 0.04 - r2, oy - r2 * 1.45, ox + w * 0.04 + r2, oy + r2 * 0.55], fill=col)

    if icon_key == "sun":
        draw_sun(cx, cy, S * 0.21)
    elif icon_key == "night_clear":
        r = S * 0.28
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=moon_col)
        cut = r * 0.85
        d.ellipse([cx - cut * 0.25, cy - r * 1.05, cx + cut * 1.45, cy + r * 0.65], fill=(0, 0, 0, 0))
    elif icon_key == "partly_cloudy":
        draw_sun(S * 0.36, S * 0.36, S * 0.16)
        draw_cloud(S * 0.54, S * 0.58, S * 0.68, cloud_hi)
    elif icon_key == "cloudy":
        draw_cloud(S * 0.44, S * 0.46, S * 0.58, cloud_col)
        draw_cloud(S * 0.55, S * 0.60, S * 0.68, cloud_hi)
    elif icon_key == "rain":
        draw_cloud(S * 0.50, S * 0.43, S * 0.68, cloud_hi)
        sw = max(2, int(S * 0.055))
        for dx in (-0.20, 0.0, 0.20):
            x0 = S * (0.50 + dx)
            d.line([(x0, S * 0.66), (x0 - S * 0.07, S * 0.84)], fill=rain_col, width=sw)
    elif icon_key == "storm":
        draw_cloud(S * 0.50, S * 0.40, S * 0.68, cloud_col)
        d.polygon(
            [(S * 0.53, S * 0.56), (S * 0.42, S * 0.72), (S * 0.51, S * 0.72),
             (S * 0.45, S * 0.88), (S * 0.60, S * 0.67), (S * 0.51, S * 0.67)],
            fill=bolt_col,
        )
    elif icon_key == "snow":
        draw_cloud(S * 0.50, S * 0.42, S * 0.68, cloud_hi)
        r_dot = S * 0.042
        for dx, dy in [(-0.20, 0.72), (0.0, 0.80), (0.20, 0.72)]:
            px, py = S * (0.50 + dx), S * dy
            d.ellipse([px - r_dot, py - r_dot, px + r_dot, py + r_dot], fill=rain_col)
    else:
        sw = max(2, int(S * 0.065))
        for i, y in enumerate((0.34, 0.50, 0.66)):
            pad = 0.18 if i % 2 == 0 else 0.24
            d.line([(S * pad, S * y), (S * (1.0 - pad), S * y)], fill=cloud_col, width=sw)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def render_status_glyph(
    status: AgentStatus,
    size: int,
    fg_hex: str,
    phase_rad: float = 0.0,
) -> Image.Image:
    S = size * _SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fg = hex_to_rgba(fg_hex, 255)
    cx, cy = S / 2.0, S / 2.0
    r = S * 0.36
    stroke = max(2, int(S * 0.11))

    if status == AgentStatus.WORKING:
        for k in range(6):
            ang = phase_rad + k * (math.pi / 3.0)
            d.line(
                [(cx + math.cos(ang) * r * 0.22, cy + math.sin(ang) * r * 0.22),
                 (cx + math.cos(ang) * r, cy + math.sin(ang) * r)],
                fill=fg,
                width=stroke,
            )
    elif status in (AgentStatus.NEEDS_APPROVAL, AgentStatus.NEEDS_INPUT):
        pad = S * 0.12
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=stroke)
        d.line([(cx, S * 0.28), (cx, S * 0.56)], fill=fg, width=stroke)
        dr = S * 0.065
        d.ellipse([cx - dr, S * 0.66 - dr, cx + dr, S * 0.66 + dr], fill=fg)
    elif status == AgentStatus.ERROR:
        pts = [(cx, S * 0.14), (S * 0.86, S * 0.82), (S * 0.14, S * 0.82)]
        d.polygon(pts, outline=fg, width=stroke)
        d.line([(cx, S * 0.38), (cx, S * 0.60)], fill=fg, width=max(2, int(stroke * 0.85)))
        dr = S * 0.052
        d.ellipse([cx - dr, S * 0.69 - dr, cx + dr, S * 0.69 + dr], fill=fg)
    elif status == AgentStatus.DONE:
        pad = S * 0.12
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=stroke)
        d.line(
            [(S * 0.30, S * 0.52), (S * 0.45, S * 0.67), (S * 0.72, S * 0.36)],
            fill=fg,
            width=stroke,
            joint="curve",
        )
    else:
        pad = S * 0.22
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=stroke)
        dr = S * 0.11
        d.ellipse([cx - dr, cy - dr, cx + dr, cy + dr], fill=fg)

    return img.resize((size, size), Image.Resampling.LANCZOS)
