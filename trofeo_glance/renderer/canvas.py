"""1920x462 Adaptive Frosted-Glass Renderer (2x2 Sub-Grid, Auto-Fit Fonts, Ring/Sparkline & Structured Agent Digest)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import math
import os
import threading
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..agent_registry import resolve_agent_spec
from ..collectors.utils import format_clean_digest
from ..config import default_agent_display, default_board_display
from ..design_themes import DesignTheme, get_design_theme
from ..models import AgentState, AgentStatus, DisplaySnapshot, format_elapsed
from ..pet_engine import PetEngine
from ..quota_engine import format_tokens
from .icons import (
    render_agent_icon,
    render_gps_pin_icon,
    render_status_glyph,
    render_weather_icon,
)
from .theme import blend_hex, hex_to_rgba
from .v3_widgets import draw_urgent_banner, render_v3_widget
from .widget_icons import DEFAULT_WIDGET_ICONS, render_widget_icon

WIDTH = 1920
HEIGHT = 462
_LAYER_TLS = threading.local()
_TYPO_TLS = threading.local()
_METRICS_LOCK = threading.RLock()
_TEXT_WIDTH_CACHE: dict[tuple[Any, int, str], float] = {}
_TEXT_HEIGHT_CACHE: dict[tuple[Any, int, str], float] = {}
_TRUNCATE_CACHE: dict[tuple[Any, int, str, float], str] = {}
_WRAP_CACHE: dict[tuple[Any, int, str, float], tuple[str, ...]] = {}


def _font_cache_id(font: ImageFont.ImageFont) -> tuple[Any, int]:
    return (getattr(font, "path", None) or id(font), int(getattr(font, "size", 0) or 0))

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_KINOKU_NO_START = set("，。、！？；：）)】」』.,!?;:)]}")

_CJK_BOLD_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\Dengb.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
)
_CJK_REG_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
)
_LATIN_BOLD_CANDIDATES = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\bahnschrift.ttf",
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
)
_SERIF_LATIN_CANDIDATES = (
    r"C:\Windows\Fonts\georgiab.ttf",
    r"C:\Windows\Fonts\timesbd.ttf",
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    r"C:\Windows\Fonts\STSONG.TTF",
)
_SERIF_CJK_CANDIDATES = (
    r"C:\Windows\Fonts\STSONG.TTF",
    "/System/Library/Fonts/Songti.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
)
_MONO_CANDIDATES = (
    r"C:\Windows\Fonts\CascadiaMono.ttf",
    r"C:\Windows\Fonts\consolab.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    r"C:\Windows\Fonts\consola.ttf",
)


def _pick_font_path(candidates: tuple[str, ...]) -> Optional[str]:
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


@lru_cache(maxsize=256)
def _load_font_raw(kind: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    table = {
        "cjk_bold": _CJK_BOLD_CANDIDATES,
        "cjk_reg": _CJK_REG_CANDIDATES,
        "latin_bold": _LATIN_BOLD_CANDIDATES,
        "serif_bold": _SERIF_LATIN_CANDIDATES,
        "serif_cjk": _SERIF_CJK_CANDIDATES,
        "mono": _MONO_CANDIDATES,
    }
    path = _pick_font_path(table.get(kind, _CJK_REG_CANDIDATES))
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _typo_scale() -> float:
    return max(0.75, min(1.55, float(getattr(_TYPO_TLS, "scale", 1.0) or 1.0)))


def _typo_bold() -> bool:
    return bool(getattr(_TYPO_TLS, "bold", False))


def _load_font(kind: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    eff_kind = "cjk_bold" if (_typo_bold() and kind == "cjk_reg") else kind
    eff_size = max(10, min(140, int(round(size * _typo_scale()))))
    return _load_font_raw(eff_kind, eff_size)


def _font_lh(font: ImageFont.ImageFont, mult: float = 1.32, floor: int = 16) -> int:
    return max(floor, int(round(float(getattr(font, "size", 16) or 16) * mult)))


def _has_cjk(text: str) -> bool:
    return any(ord(ch) > 127 for ch in (text or ""))


def _theme_num_font(theme: DesignTheme, size: int, raw: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    loader = _load_font_raw if raw else _load_font
    if theme.font_style == "editorial_serif":
        return loader("serif_bold", size)
    if theme.font_style == "mono_tech":
        return loader("mono", size)
    return loader("latin_bold", size)


def _theme_text_font(theme: DesignTheme, text: str, size: int, raw: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    loader = _load_font_raw if raw else _load_font
    if _has_cjk(text):
        if theme.font_style == "editorial_serif":
            return loader("serif_cjk", size)
        return loader("cjk_bold", size)
    if theme.font_style == "editorial_serif":
        return loader("serif_bold", size)
    if theme.font_style == "mono_tech":
        return loader("mono", size)
    return loader("cjk_bold", size)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> float:
    if not text:
        return 0.0
    fid, fsz = _font_cache_id(font)
    key = (fid, fsz, text)
    with _METRICS_LOCK:
        cached = _TEXT_WIDTH_CACHE.get(key)
        if cached is not None:
            return cached
    box = font.getbbox(text) if hasattr(font, "getbbox") else draw.textbbox((0, 0), text, font=font)
    val = float(box[2] - box[0])
    with _METRICS_LOCK:
        if len(_TEXT_WIDTH_CACHE) >= 4096:
            _TEXT_WIDTH_CACHE.clear()
        _TEXT_WIDTH_CACHE[key] = val
    return val


def _text_height(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> float:
    if not text:
        return 0.0
    fid, fsz = _font_cache_id(font)
    key = (fid, fsz, text)
    with _METRICS_LOCK:
        cached = _TEXT_HEIGHT_CACHE.get(key)
        if cached is not None:
            return cached
    box = font.getbbox(text) if hasattr(font, "getbbox") else draw.textbbox((0, 0), text, font=font)
    val = float(box[3] - box[1])
    with _METRICS_LOCK:
        if len(_TEXT_HEIGHT_CACHE) >= 4096:
            _TEXT_HEIGHT_CACHE.clear()
        _TEXT_HEIGHT_CACHE[key] = val
    return val


def _fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    theme: DesignTheme,
    max_px: int,
    min_px: int,
    max_w: float,
    max_h: float = 999.0,
    prefer_num: bool = True,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Adaptively shrink font size so text never clips or overflows inside any cell."""
    sc = _typo_scale()
    s_max = max(10, min(140, int(round(max_px * sc))))
    s_min = max(10, min(s_max, int(round(min_px * min(sc, 1.15)))))
    use_num = prefer_num and not _has_cjk(text)
    for sz in range(s_max, s_min - 1, -2):
        f = _theme_num_font(theme, sz, raw=True) if use_num else _theme_text_font(theme, text, sz, raw=True)
        if _text_width(draw, text, f) <= max_w and _text_height(draw, text, f) <= max_h:
            return f
    return _theme_num_font(theme, s_min, raw=True) if use_num else _theme_text_font(theme, text, s_min, raw=True)


def _truncate_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: float
) -> str:
    if not text:
        return text
    fid, fsz = _font_cache_id(font)
    key = (fid, fsz, text, round(float(max_w), 1))
    with _METRICS_LOCK:
        cached = _TRUNCATE_CACHE.get(key)
        if cached is not None:
            return cached
    if _text_width(draw, text, font) <= max_w:
        res = text
    else:
        ell = "…"
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _text_width(draw, text[:mid] + ell, font) <= max_w:
                lo = mid
            else:
                hi = mid - 1
        res = (text[:lo].rstrip() + ell) if lo > 0 else ell
    with _METRICS_LOCK:
        if len(_TRUNCATE_CACHE) >= 2048:
            _TRUNCATE_CACHE.clear()
        _TRUNCATE_CACHE[key] = res
    return res


def _wrap_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_w: float,
) -> list[str]:
    clean = " ".join((text or "").split())
    if not clean:
        return []
    fid, fsz = _font_cache_id(font)
    key = (fid, fsz, clean, round(float(max_w), 1))
    with _METRICS_LOCK:
        cached = _WRAP_CACHE.get(key)
        if cached is not None:
            return list(cached)
    lines: list[str] = []
    cur = ""
    for ch in clean:
        cand = cur + ch
        if _text_width(draw, cand, font) <= max_w or not cur:
            cur = cand
        else:
            if ch in _KINOKU_NO_START and len(cur) > 1:
                lines.append(cur[:-1])
                cur = cur[-1] + ch
                continue
            if ch.isalnum() and " " in cur:
                head, tail = cur.rsplit(" ", 1)
                if len(tail) <= 14:
                    lines.append(head)
                    cur = tail + ch
                    continue
            lines.append(cur)
            cur = ch.lstrip()
    if cur:
        lines.append(cur)
    with _METRICS_LOCK:
        if len(_WRAP_CACHE) >= 1024:
            _WRAP_CACHE.clear()
        _WRAP_CACHE[key] = tuple(lines)
    return lines


def _draw_progress_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    pct: Optional[float],
    track_col: tuple[int, int, int, int],
    fill_col: tuple[int, int, int, int],
    bar_style: str = "capsule",
) -> None:
    if bar_style == "segmented":
        segs = max(6, min(14, w // 14))
        gap = 4
        sw = max(4, (w - (segs - 1) * gap) // segs)
        filled = int(round((max(0.0, min(100.0, pct or 0.0)) / 100.0) * segs))
        for i in range(segs):
            sx = x + i * (sw + gap)
            col = fill_col if i < filled else track_col
            draw.rounded_rectangle([sx, y, sx + sw, y + h], radius=2, fill=col)
        return

    rad = 2 if bar_style == "sharp" else h // 2
    draw.rounded_rectangle([x, y, x + w, y + h], radius=rad, fill=track_col)
    if pct is None or pct <= 0:
        return
    ratio = max(0.0, min(1.0, pct / 100.0))
    fill_w = max(h if rad > 2 else 4, int(round(w * ratio)))
    draw.rounded_rectangle([x, y, x + fill_w, y + h], radius=rad, fill=fill_col)


def _draw_ring_gauge(
    canvas: Image.Image,
    cx: int,
    cy: int,
    radius: int,
    pct: Optional[float],
    track_col: tuple[int, int, int, int],
    fill_col: tuple[int, int, int, int],
    center_text: str,
    text_col: tuple[int, int, int, int],
    theme: DesignTheme,
) -> None:
    """Supersampled anti-aliased ring gauge with centered adaptive metric."""
    SS = 3
    box_s = (radius * 2 + 12) * SS
    ring = Image.new("RGBA", (box_s, box_s), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    pad = 6 * SS
    stroke = max(6, int(radius * 0.24 * SS))
    rd.arc([pad, pad, box_s - pad, box_s - pad], start=0, end=360, fill=track_col, width=stroke)
    val = max(0.0, min(100.0, float(pct or 0.0)))
    if val > 0:
        end_deg = -90 + (val / 100.0) * 360.0
        rd.arc([pad, pad, box_s - pad, box_s - pad], start=-90, end=end_deg, fill=fill_col, width=stroke)
    ring_final = ring.resize((radius * 2 + 12, radius * 2 + 12), Image.Resampling.LANCZOS)
    canvas.alpha_composite(ring_final, (cx - radius - 6, cy - radius - 6))

    draw = ImageDraw.Draw(canvas)
    f_val = _fit_font(draw, center_text, theme, max(16, int(radius * 0.62)), 12, radius * 1.45, radius * 0.9, prefer_num=True)
    box = draw.textbbox((0, 0), center_text, font=f_val)
    tw = box[2] - box[0]
    th = box[3] - box[1]
    draw.text((cx - tw / 2.0 - box[0], cy - th / 2.0 - box[1]), center_text, font=f_val, fill=text_col)


def _draw_sparkline(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    values: list[float],
    line_col: tuple[int, int, int, int],
    fill_col: tuple[int, int, int, int],
) -> None:
    vals = values if len(values) >= 2 else [20.0, 28.0, 22.0, 35.0, 30.0]
    lo = min(vals)
    hi = max(vals)
    span = max(10.0, hi - lo)
    pts: list[tuple[float, float]] = []
    n = len(vals)
    for i, v in enumerate(vals):
        px = x + (i / max(1, n - 1)) * w
        py = y + h - ((v - lo) / span) * (h - 6) - 3
        pts.append((px, py))
    poly = [(x, y + h)] + pts + [(x + w, y + h)]
    draw.polygon(poly, fill=fill_col)
    draw.line(pts, fill=line_col, width=3, joint="curve")


@lru_cache(maxsize=64)
def _build_ambient_backdrop(theme_id: str, blur_r: int) -> tuple[Image.Image, Image.Image]:
    theme = get_design_theme(theme_id)
    base = Image.new("RGBA", (WIDTH, HEIGHT), hex_to_rgba(theme.bg))
    pat = theme.bg_pattern

    if pat == "google_aurora":
        blobs = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        bd = ImageDraw.Draw(blobs)
        bd.ellipse([-120, -160, 620, 440], fill=hex_to_rgba("#4285F4", 95))
        bd.ellipse([480, -120, 1220, 480], fill=hex_to_rgba("#EA4335", 52))
        bd.ellipse([960, -80, 1660, 500], fill=hex_to_rgba("#FBBC04", 62))
        bd.ellipse([1360, -40, 2060, 520], fill=hex_to_rgba("#34A853", 68))
        blobs = blobs.filter(ImageFilter.GaussianBlur(radius=85))
        base = Image.alpha_composite(base, blobs)
    elif pat == "stripe_mesh":
        mesh = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        md = ImageDraw.Draw(mesh)
        md.polygon([(0, 260), (WIDTH, 40), (WIDTH, 240), (0, 440)], fill=hex_to_rgba("#635BFF", 110))
        md.polygon([(200, 320), (WIDTH, 110), (WIDTH, 320), (200, 462)], fill=hex_to_rgba("#00D4FF", 90))
        md.polygon([(900, 40), (WIDTH, 0), (WIDTH, 160), (900, 200)], fill=hex_to_rgba("#FF7A59", 75))
        mesh = mesh.filter(ImageFilter.GaussianBlur(radius=65))
        base = Image.alpha_composite(base, mesh)
    elif pat == "figma_canvas":
        d = ImageDraw.Draw(base)
        dot_c = hex_to_rgba("#BDBDBD", 190)
        for gy in range(12, HEIGHT, 24):
            for gx in range(12, WIDTH, 24):
                d.rectangle([gx, gy, gx + 1, gy + 1], fill=dot_c)
    elif pat == "grid":
        d = ImageDraw.Draw(base)
        gc = hex_to_rgba(theme.divider, 140 if not theme.is_dark else 160)
        for gx in range(0, WIDTH, 48):
            d.line([(gx, 0), (gx, HEIGHT)], fill=gc, width=1)
        for gy in range(0, HEIGHT, 48):
            d.line([(0, gy), (WIDTH, gy)], fill=gc, width=1)
    elif pat == "dots":
        d = ImageDraw.Draw(base)
        dc = hex_to_rgba(theme.ink_muted, 85 if theme.is_dark else 75)
        for gy in range(14, HEIGHT, 22):
            for gx in range(14, WIDTH, 22):
                d.ellipse([gx, gy, gx + 2, gy + 2], fill=dc)
    elif pat == "paper_rules":
        d = ImageDraw.Draw(base)
        rc = hex_to_rgba(theme.divider, 130)
        for gy in range(28, HEIGHT, 36):
            d.line([(0, gy), (WIDTH, gy)], fill=rc, width=1)
    elif pat == "scanlines":
        d = ImageDraw.Draw(base)
        sc = hex_to_rgba(theme.accent_primary, 24)
        for gy in range(0, HEIGHT, 6):
            d.line([(0, gy), (WIDTH, gy)], fill=sc, width=1)
    else:
        blobs = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        bd = ImageDraw.Draw(blobs)
        b1_a = 155 if not theme.is_dark else 135
        b2_a = 165 if not theme.is_dark else 110
        bd.ellipse([-120, -140, 620, 420], fill=hex_to_rgba(theme.bg_blob1, b1_a))
        bd.ellipse([660, -80, 1460, 480], fill=hex_to_rgba(theme.bg_blob2, b2_a))
        bd.ellipse([1340, 40, 2060, 520], fill=hex_to_rgba(theme.bg_blob1, b1_a))
        blobs = blobs.filter(ImageFilter.GaussianBlur(radius=75))
        base = Image.alpha_composite(base, blobs)

    blurred = base.filter(ImageFilter.GaussianBlur(radius=max(1, blur_r))) if blur_r > 0 else base
    return base, blurred


@lru_cache(maxsize=96)
def _rounded_mask(w: int, h: int, r: int) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=r, fill=255)
    return m


@lru_cache(maxsize=64)
def _frosted_overlay(w: int, h: int, fill_c: str, alpha_int: int) -> Image.Image:
    return Image.new("RGBA", (w, h), hex_to_rgba(fill_c, alpha_int))


def _composite_frosted_panel(
    canvas: Image.Image,
    blurred_bg: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    theme: DesignTheme,
    frost_opacity: float,
    tint_hex: Optional[str] = None,
    border_hex: Optional[str] = None,
    border_w: int = 2,
    is_hero: bool = False,
    borderless: bool = False,
    radius_override: Optional[int] = None,
    allow_transparent: bool = False,
) -> None:
    r = min(radius_override if radius_override is not None else theme.radius, max(2, min(w, h) // 5))
    tl_ov = getattr(_LAYER_TLS, "override", None)
    if isinstance(tl_ov, dict):
        frost_opacity = float(tl_ov.get("opacity", frost_opacity))
        borderless = borderless or bool(tl_ov.get("borderless", False))
        if tl_ov.get("radius") is not None:
            r = min(int(tl_ov["radius"]), max(2, min(w, h) // 5))
        if tl_ov.get("allow_transparent"):
            allow_transparent = True
    draw = ImageDraw.Draw(canvas)
    shadow_a = 38 if not theme.is_dark else 95
    if not borderless and theme.chrome_style not in ("figma_handles", "vercel_crosshair"):
        draw.rounded_rectangle(
            [x + 2, y + 5, x + w + 2, y + h + 5],
            radius=r,
            fill=(140, 148, 160, shadow_a) if not theme.is_dark else (0, 0, 0, shadow_a),
        )

    eff_op = frost_opacity if allow_transparent else (theme.frost_override if theme.frost_override is not None else frost_opacity)
    min_op = 0.0 if allow_transparent else 0.35
    patch = blurred_bg.crop((x, y, x + w, y + h))
    if patch.mode != "RGBA":
        patch = patch.convert("RGBA")
    alpha_int = int(round(max(min_op, min(0.96, eff_op)) * 255))
    fill_c = tint_hex or theme.card
    overlay = _frosted_overlay(w, h, fill_c, alpha_int)
    glass = Image.alpha_composite(patch, overlay)

    mask = _rounded_mask(w, h, r)
    canvas.paste(glass, (x, y), mask)

    if not borderless:
        bd_col = border_hex or theme.border
        bd_alpha = 225 if not theme.is_dark else 165
        draw.rounded_rectangle(
            [x, y, x + w - 1, y + h - 1],
            radius=r,
            outline=hex_to_rgba(bd_col, bd_alpha),
            width=border_w,
        )

    cs = theme.chrome_style
    if cs == "google_4bar":
        cols = ("#4285F4", "#EA4335", "#FBBC04", "#34A853")
        seg_pad = 16 if w < 300 else (24 if not is_hero else 32)
        seg_w = max(6, (w - seg_pad * 2 - 18) // 4)
        for i, gc in enumerate(cols):
            sx = x + seg_pad + i * (seg_w + 6)
            draw.rounded_rectangle([sx, y + 6, sx + seg_w, y + 10], radius=2, fill=hex_to_rgba(gc))
    elif cs == "claude_spine":
        draw.rounded_rectangle([x + 6, y + 12, x + 11, y + h - 12], radius=2, fill=hex_to_rgba(theme.accent_primary))
    elif cs == "figma_handles" and is_hero:
        sel = hex_to_rgba("#0D99FF")
        draw.rectangle([x, y, x + w - 1, y + h - 1], outline=sel, width=2)
        hs = 8
        for hx, hy in [(x - 3, y - 3), (x + w - 5, y - 3), (x - 3, y + h - 5), (x + w - 5, y + h - 5)]:
            draw.rectangle([hx, hy, hx + hs, hy + hs], fill=(255, 255, 255, 255), outline=sel, width=2)
        if w > 350:
            f_dim = _load_font("mono", 14)
            dim_txt = f"{w} × {h}"
            dw = int(_text_width(draw, dim_txt, f_dim)) + 14
            dx0 = x + (w - dw) // 2
            draw.rounded_rectangle([dx0, y + h - 11, dx0 + dw, y + h + 8], radius=4, fill=sel)
            draw.text((dx0 + 7, y + h - 10), dim_txt, font=f_dim, fill=(255, 255, 255, 255))
    elif cs == "vercel_crosshair":
        ch = hex_to_rgba(theme.ink_muted, 180)
        for cx, cy in [(x, y), (x + w - 1, y)]:
            draw.line([(cx - 6, cy), (cx + 6, cy)], fill=ch, width=1)
            draw.line([(cx, cy - 6), (cx, cy + 6)], fill=ch, width=1)
    elif cs == "linear_beam" and is_hero:
        draw.line([(x + 28, y + 1), (x + w - 28, y + 1)], fill=hex_to_rgba(theme.accent_primary, 210), width=2)
    elif cs == "terminal_cyber":
        draw.line([(x + 14, y + 1), (x + min(110, w - 14), y + 1)], fill=hex_to_rgba(theme.accent_primary, 240), width=3)
    elif cs == "split_flap":
        draw.line([(x + 8, y + h // 2), (x + w - 8, y + h // 2)], fill=(12, 14, 18, 130), width=1)
        for rx_p in (x + 10, x + w - 14):
            draw.ellipse([rx_p, y + 10, rx_p + 4, y + 14], fill=(120, 126, 138, 190))
    elif cs == "transit_header":
        draw.rounded_rectangle([x + 12, y + 5, x + w - 12, y + 9], radius=2, fill=hex_to_rgba(theme.accent_primary, 230))


def _quota_color(pct: Optional[float], theme: DesignTheme) -> str:
    if pct is None:
        return theme.ink_muted
    if pct >= 50.0:
        return theme.quota_high
    if pct >= 20.0:
        return theme.quota_mid
    return theme.quota_low


def _compute_module_rects(x: int, y: int, cw: int, avail_h: int, n_m: int) -> list[tuple[int, int, int, int]]:
    """Compute adaptive sub-grid rectangles for 1..4 modules (4 -> exact 2x2 square grid!)."""
    gap = 12
    if n_m <= 1:
        return [(x, y, cw, avail_h)]
    if n_m == 2:
        if cw > avail_h * 1.45:
            hw = (cw - gap) // 2
            return [(x, y, hw, avail_h), (x + hw + gap, y, cw - hw - gap, avail_h)]
        hh = (avail_h - gap) // 2
        return [(x, y, cw, hh), (x, y + hh + gap, cw, avail_h - hh - gap)]
    if n_m == 3:
        if cw >= 320:
            hh = (avail_h - gap) // 2
            hw = (cw - gap) // 2
            return [
                (x, y, cw, hh),
                (x, y + hh + gap, hw, avail_h - hh - gap),
                (x + hw + gap, y + hh + gap, cw - hw - gap, avail_h - hh - gap),
            ]
        rh = (avail_h - 2 * gap) // 3
        return [
            (x, y, cw, rh),
            (x, y + rh + gap, cw, rh),
            (x, y + 2 * (rh + gap), cw, avail_h - 2 * (rh + gap)),
        ]
    # n_m >= 4: clean 2x2 square grid (take top 4)
    hw = (cw - gap) // 2
    hh = (avail_h - gap) // 2
    rw = cw - hw - gap
    bh = avail_h - hh - gap
    return [
        (x, y, hw, hh),
        (x + hw + gap, y, rw, hh),
        (x, y + hh + gap, hw, bh),
        (x + hw + gap, y + hh + gap, rw, bh),
    ]


def _default_layout() -> list[dict[str, Any]]:
    return [
        {"id": "col_left", "weight": 0.22, "modules": [{"type": "clock_date", "icon": "clock"}, {"type": "weather_gps", "icon": "globe"}]},
        {"id": "col_center", "weight": 0.54, "modules": [{"type": "agent_stage"}]},
        {"id": "col_right", "weight": 0.24, "modules": [{"type": "agent_board"}]},
    ]


def render_frame(
    snapshot: DisplaySnapshot,
    theme_name: str = "cement_frost",
    *,
    layout: Optional[list[dict[str, Any]]] = None,
    layout_mode: str = "columns",
    freeform_layers: Optional[list[dict[str, Any]]] = None,
    backdrop: Optional[dict[str, Any]] = None,
    backdrop_engine: Optional[Any] = None,
    media_state: Optional[dict[str, Any]] = None,
    media_cover: Optional[Image.Image] = None,
    web_widget_engine: Optional[Any] = None,
    urgent_banner: Optional[dict[str, Any]] = None,
    frost_blur: int = 12,
    frost_opacity: float = 0.74,
    pet_engine: Optional[PetEngine] = None,
    pet_enabled: bool = True,
    pet_id: str = "default_futaba",
    pet_position: str = "agent_br",
    pet_anchor: str = "br",
    pet_scale: float = 1.0,
    telemetry: Optional[dict[str, Any]] = None,
    widget_prefs: Optional[dict[str, Any]] = None,
    agent_display: Optional[dict[str, Any]] = None,
    board_display: Optional[dict[str, Any]] = None,
    smooth_interpolation: bool = True,
    font_scale: float = 1.0,
    font_bold: bool = False,
) -> Image.Image:
    """Render 1920x462 adaptive frosted-glass dashboard (Columns or Freeform Layers)."""
    theme = get_design_theme(theme_name)
    if backdrop_engine is not None:
        base, blurred = backdrop_engine.get_backdrop(
            backdrop,
            theme,
            frost_blur,
            snapshot.weather,
            snapshot.now_ts,
            _build_ambient_backdrop,
            smooth=bool(smooth_interpolation),
        )
    else:
        base, blurred = _build_ambient_backdrop(theme.theme_id, frost_blur)
    canvas = base.copy()

    ag_cfg = default_agent_display()
    if isinstance(agent_display, dict):
        ag_cfg.update(agent_display)
    bd_cfg = default_board_display()
    if isinstance(board_display, dict):
        bd_cfg.update(board_display)

    ctx = {
        "snapshot": snapshot,
        "theme": theme,
        "blurred": blurred,
        "frost_opacity": frost_opacity,
        "pet_engine": pet_engine,
        "pet_enabled": bool(pet_enabled),
        "pet_id": pet_id,
        "pet_position": pet_position,
        "pet_anchor": pet_anchor,
        "pet_scale": pet_scale,
        "telemetry": telemetry or {},
        "widget_prefs": widget_prefs or {},
        "agent_display": ag_cfg,
        "board_display": bd_cfg,
        "media_state": media_state or {},
        "media_cover": media_cover,
        "backdrop_engine": backdrop_engine,
        "web_widget_engine": web_widget_engine,
        "smooth_interpolation": bool(smooth_interpolation),
        "font_scale": max(0.75, min(1.50, float(font_scale or 1.0))),
        "font_bold": bool(font_bold),
    }

    active_status = snapshot.current_agent.status if snapshot.current_agent else AgentStatus.IDLE

    if layout_mode == "freeform" and isinstance(freeform_layers, list) and len(freeform_layers) > 0:
        if any(isinstance(ly, dict) and ly.get("type") == "pet_companion" for ly in freeform_layers):
            ctx["suppress_embedded_pet"] = True
        ordered = sorted(
            [ly for ly in freeform_layers if isinstance(ly, dict)],
            key=lambda l: int(l.get("z") or 0),
        )
        for ly in ordered:
            lw = max(60, min(WIDTH, int(ly.get("w") or 320)))
            lh = max(40, min(HEIGHT, int(ly.get("h") or 180)))
            lx = max(0, min(WIDTH - lw, int(ly.get("x") or 0)))
            ly_y = max(0, min(HEIGHT - lh, int(ly.get("y") or 0)))
            layer_op = float(ly.get("opacity") if ly.get("opacity") is not None else 1.0)
            ctx["layer_override"] = {
                "opacity": frost_opacity * max(0.0, min(1.0, layer_op)),
                "borderless": bool(ly.get("borderless", False)),
                "radius": int(ly["radius"]) if ly.get("radius") is not None else None,
                "allow_transparent": ly.get("opacity") is not None and float(ly["opacity"]) < 0.99,
            }
            _render_module(canvas, lx, ly_y, lw, lh, ly, ctx)
        ctx.pop("layer_override", None)
    else:
        cols = layout if (isinstance(layout, list) and len(layout) >= 1) else _default_layout()
        total_w = sum(max(0.08, float(c.get("weight") or 0.25)) for c in cols)
        pad_x = 18
        pad_y = 16
        gutter = 16
        avail_w = WIDTH - pad_x * 2 - gutter * (len(cols) - 1)
        avail_h = HEIGHT - pad_y * 2
        cur_x = pad_x
        for idx_c, col in enumerate(cols):
            w_ratio = max(0.08, float(col.get("weight") or 0.25)) / total_w
            cw = (WIDTH - pad_x - cur_x) if idx_c == len(cols) - 1 else int(round(avail_w * w_ratio))
            mods = (col.get("modules") or [{"type": "custom_text"}])[:4]
            rects = _compute_module_rects(cur_x, pad_y, cw, avail_h, len(mods))
            ctx["cur_col_idx"] = idx_c
            for mod, (mx, my, mw, mh) in zip(mods, rects):
                _render_module(canvas, mx, my, mw, mh, mod, ctx)
            _paste_pet_if_targeted(canvas, f"col:{idx_c}", cur_x, pad_y, cw, avail_h, active_status, ctx)
            cur_x += cw + gutter

    if urgent_banner:
        draw_urgent_banner(
            canvas,
            urgent_banner,
            theme,
            {"load_font": _load_font, "truncate": _truncate_text, "text_width": _text_width},
        )

    return canvas.convert("RGB")


def render_widget_thumbnail(
    widget_type: str,
    theme_name: str = "cement_frost",
    pet_engine: Optional[PetEngine] = None,
    telemetry: Optional[dict[str, Any]] = None,
) -> Image.Image:
    from .theme import hex_to_rgba as _rgba
    from ..models import AgentQuota, QuotaWindow, WeatherInfo

    theme = get_design_theme(theme_name)
    now = 1797050000.0
    demo_agent = AgentState(
        agent_id="thumb-codex",
        provider="codex",
        display_name="Codex",
        status=AgentStatus.WORKING,
        task_title="重构路由与权限校验",
        important_prompt="修改文件 router.py",
        elapsed_s=240,
        model_name="gpt-5.3-codex",
        workspace="api-gateway",
        step_count=14,
        current_step_label="Step 14",
        quota=AgentQuota(
            has_limit=True,
            five_hour=QuotaWindow("5小时额度", 78.0, reset_text="2h 18m"),
            weekly=QuotaWindow("本周额度", 64.0, reset_text="3天 5时"),
            source="官方",
        ),
        updated_at=now,
    )
    snap = DisplaySnapshot(
        now_ts=now,
        weather=WeatherInfo(city="杭州市", temp_c=16.0, temp_min_c=9.0, temp_max_c=20.0, condition_zh="晴", icon_key="sun", location_source="gps", updated_at=now),
        agents=[demo_agent],
        active_index=0,
        usb_connected=True,
    )
    base, blurred = _build_ambient_backdrop(theme.theme_id, 10)
    W_T, H_T = 420, 210
    card = Image.new("RGBA", (W_T, H_T), _rgba(theme.bg))
    card.paste(base.crop((0, 0, W_T, H_T)), (0, 0))
    ctx = {
        "snapshot": snap,
        "theme": theme,
        "blurred": blurred.crop((0, 0, W_T, H_T)),
        "frost_opacity": 0.78,
        "pet_engine": pet_engine,
        "pet_enabled": True,
        "pet_id": "default_futaba",
        "pet_position": "dedicated" if widget_type == "pet_companion" else "hidden",
        "pet_anchor": "br",
        "pet_scale": 1.0,
        "telemetry": telemetry or {"cpu_pct": 24, "cpu_freq_ghz": 3.8, "cpu_history": [16, 22, 19, 31, 24, 28, 24], "mem_pct": 42, "mem_used_gb": 26.8, "mem_total_gb": 64.0, "disk_pct": 54, "disk_free_gb": 420, "net_up_kbps": 180, "net_down_kbps": 2400, "battery_pct": 88, "battery_plugged": True, "uptime_s": 36000, "proc_count": 185, "top_proc": "Antigravity (12%)", "git_branch": "main", "git_dirty": 2, "gpu_util": 35, "gpu_temp": 52, "gpu_mem_pct": 28, "gpu_name": "RTX GPU"},
        "widget_prefs": {"pomodoro_min": 25, "countdown_title": "Release", "countdown_date": "2026-12-31", "world_city": "Tokyo", "world_tz_offset": 9, "todo_items": ["重构双屏状态", "发布 Release"], "custom_note": "Stay focused.", "stock_symbol": "NVDA +2.4%"},
        "agent_display": default_agent_display(),
        "board_display": default_board_display(),
    }
    _render_module(card, 10, 10, W_T - 20, H_T - 20, {"type": widget_type}, ctx)
    return card.convert("RGB").resize((320, 160), Image.Resampling.LANCZOS)


def _place_pet_rect(
    x: int, y: int, w: int, h: int, pet_w: int, pet_h: int, anc: str
) -> tuple[int, int, int, int]:
    pad_x, pad_y = 14, 10
    if anc == "bl":
        px, py = x + pad_x, y + h - pet_h - pad_y
    elif anc == "tr":
        px, py = x + w - pet_w - pad_x, y + pad_y
    elif anc == "tl":
        px, py = x + pad_x, y + pad_y
    elif anc == "center":
        px, py = x + (w - pet_w) // 2, y + (h - pet_h) // 2
    else:
        px, py = x + w - pet_w - pad_x, y + h - pet_h - pad_y
    px = max(x + 4, px)
    py = max(y + 4, py)
    return (px, py, px + pet_w, py + pet_h)


def _compute_pet_rect(
    target_slots: tuple[str, ...],
    x: int,
    y: int,
    w: int,
    h: int,
    status: AgentStatus,
    snap: DisplaySnapshot,
    ctx: dict[str, Any],
) -> Optional[tuple[int, int, int, int]]:
    """Return exact (px0, py0, px1, py1) occupied by pet in this card, or None if elsewhere/hidden."""
    if ctx.get("suppress_embedded_pet") or not ctx.get("pet_enabled", True) or ctx["pet_position"] == "hidden":
        return None
    if ctx["pet_position"] not in target_slots or ctx["pet_engine"] is None:
        return None
    target_h = max(44, min(int(h * 0.40 * ctx["pet_scale"]), 160))
    pet_img = ctx["pet_engine"].get_frame(
        ctx["pet_id"], status, snap.now_ts, target_h, smooth=bool(ctx.get("smooth_interpolation", True))
    )
    if pet_img is None:
        return None
    return _place_pet_rect(x, y, w, h, pet_img.width, pet_img.height, str(ctx.get("pet_anchor") or "br"))


def _paste_pet_if_targeted(
    canvas: Image.Image,
    target_slot: str,
    x: int,
    y: int,
    w: int,
    h: int,
    status: AgentStatus,
    ctx: dict[str, Any],
) -> None:
    if ctx.get("suppress_embedded_pet") or not ctx.get("pet_enabled", True) or ctx["pet_position"] == "hidden":
        return
    if ctx["pet_position"] != target_slot or ctx["pet_engine"] is None:
        return
    snap: DisplaySnapshot = ctx["snapshot"]
    target_h = max(44, min(int(h * 0.40 * ctx["pet_scale"]), 160))
    pet_img = ctx["pet_engine"].get_frame(
        ctx["pet_id"], status, snap.now_ts, target_h, smooth=bool(ctx.get("smooth_interpolation", True))
    )
    if pet_img is None:
        return
    rect = _place_pet_rect(x, y, w, h, pet_img.width, pet_img.height, str(ctx.get("pet_anchor") or "br"))
    canvas.alpha_composite(pet_img, (rect[0], rect[1]))


def _render_module(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    mod: dict[str, Any],
    ctx: dict[str, Any],
) -> None:
    mtype = str(mod.get("type") or "custom_text")
    snap: DisplaySnapshot = ctx["snapshot"]
    theme: DesignTheme = ctx["theme"]

    def _layer_composite(c, b, px, py, pw, ph, th, op, **kw):
        ov = ctx.get("layer_override")
        if isinstance(ov, dict):
            op = ov.get("opacity", op)
            kw.setdefault("borderless", bool(ov.get("borderless", False)))
            if ov.get("radius") is not None:
                kw.setdefault("radius_override", ov["radius"])
            if ov.get("allow_transparent"):
                kw.setdefault("allow_transparent", True)
        return _composite_frosted_panel(c, b, px, py, pw, ph, th, op, **kw)

    v3_helpers = {
        "composite": _layer_composite,
        "load_font": _load_font,
        "fit_font": _fit_font,
        "truncate": _truncate_text,
        "text_width": _text_width,
        "progress_bar": _draw_progress_bar,
        "line_height": _font_lh,
    }
    opts = mod.get("opts") or {}
    prev_scale = getattr(_TYPO_TLS, "scale", 1.0)
    prev_bold = getattr(_TYPO_TLS, "bold", False)
    mod_scale = opts.get("font_scale")
    try:
        eff_scale = float(mod_scale) if mod_scale not in (None, "", "auto") else float(ctx.get("font_scale", 1.0))
    except (TypeError, ValueError):
        eff_scale = float(ctx.get("font_scale", 1.0))
    mod_bold = opts.get("font_bold")
    if mod_bold in (True, "true", "1", 1):
        eff_bold = True
    elif mod_bold in (False, "false", "0", 0):
        eff_bold = False
    else:
        eff_bold = bool(ctx.get("font_bold", False))
    _TYPO_TLS.scale = max(0.75, min(1.50, eff_scale))
    _TYPO_TLS.bold = eff_bold
    _LAYER_TLS.override = ctx.get("layer_override")
    try:
        if render_v3_widget(canvas, x, y, w, h, mtype, mod, snap, theme, ctx, v3_helpers):
            return

        if mtype == "clock_date":
            _draw_clock_date(canvas, x, y, w, h, mod, snap, theme, ctx)
        elif mtype == "weather_gps":
            _draw_weather_gps(canvas, x, y, w, h, mod, snap, theme, ctx)
        elif mtype == "agent_stage":
            _draw_agent_stage(canvas, x, y, w, h, snap, theme, ctx)
        elif mtype == "agent_board":
            _draw_agent_board(canvas, x, y, w, h, snap, theme, ctx)
        elif mtype == "pet_companion":
            _draw_pet_companion(canvas, x, y, w, h, mod, snap, theme, ctx)
        else:
            _draw_info_widget(canvas, x, y, w, h, mtype, mod, snap, theme, ctx)
    finally:
        _LAYER_TLS.override = None
        _TYPO_TLS.scale = prev_scale
        _TYPO_TLS.bold = prev_bold


def _draw_clock_date(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    mod: dict[str, Any],
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    opts: dict[str, Any] = mod.get("opts") or {}
    style = str(mod.get("style") or "standard")

    dt = datetime.fromtimestamp(snap.now_ts)
    use_12h = bool(opts.get("format_12h", False))
    hm = dt.strftime("%I:%M") if use_12h else dt.strftime("%H:%M")
    sec = dt.strftime(":%S")
    show_sec = bool(opts.get("show_seconds", True)) and w >= 175 and style != "minimal"
    show_date = bool(opts.get("show_date", True)) and style != "minimal"
    show_wd = bool(opts.get("show_weekday", True))
    show_usb = bool(opts.get("show_usb_dot", True)) and style == "standard"

    parts = []
    if show_date:
        parts.append(f"{dt.month}月{dt.day}日")
    if show_wd:
        parts.append(_WEEKDAYS_ZH[dt.weekday()])
    if use_12h:
        parts.append("AM" if dt.hour < 12 else "PM")
    date_str = " · ".join(parts)

    pad = max(12, min(26, int(min(w, h) * 0.08)))
    ix = x + pad
    sec_reserve = max(44, int(52 * _typo_scale())) if show_sec else 0
    avail_time_w = max(60, w - pad * 2 - sec_reserve)
    f_time = _fit_font(draw, hm, theme, min(92, int(h * 0.46)), 24, avail_time_w, h * 0.52, prefer_num=True)
    t_box = draw.textbbox((0, 0), hm, font=f_time)
    hm_w = t_box[2] - t_box[0]
    hm_vis_h = t_box[3] - t_box[1]

    f_date = _fit_font(draw, date_str, theme, 22 if h >= 240 else 18, 12, w - pad * 2, 36, prefer_num=False) if date_str else None
    date_h = _font_lh(f_date, 1.25) if f_date else 0
    usb_reserve = 28 if (show_usb and h >= 220 and w >= 190) else 0
    extra_h = (date_h + 12) if date_str else 0
    avail_top_h = max(10, h - pad - usb_reserve - hm_vis_h - extra_h)
    top_y = y + max(pad // 2, int(avail_top_h * (0.48 if style == "centered" else 0.34))) - t_box[1]
    time_x = int(x + (w - hm_w - sec_reserve) / 2) if style in ("centered", "minimal") else ix
    draw.text((time_x, top_y), hm, font=f_time, fill=hex_to_rgba(theme.ink_primary))
    real_bottom = draw.textbbox((time_x, top_y), hm, font=f_time)[3]
    if show_sec:
        f_sec = _load_font_raw("mono", max(13, int(hm_vis_h * 0.36)))
        sec_box = draw.textbbox((0, 0), sec, font=f_sec)
        sec_h = sec_box[3] - sec_box[1]
        draw.text((time_x + hm_w + 6, real_bottom - sec_h - sec_box[1]), sec, font=f_sec, fill=hex_to_rgba(theme.accent_primary))

    if date_str and f_date is not None:
        dw = _text_width(draw, date_str, f_date)
        dx = int(x + (w - dw) / 2) if style == "centered" else ix
        date_y = min(y + h - usb_reserve - date_h - 4, real_bottom + 12)
        draw.text((dx, date_y), _truncate_text(draw, date_str, f_date, w - pad * 2), font=f_date, fill=hex_to_rgba(theme.ink_secondary))

    if show_usb and h >= 220 and w >= 190:
        f_tiny = _load_font("cjk_reg", 14)
        dot_col = theme.quota_high if snap.usb_connected else theme.ink_muted
        draw.ellipse([ix, y + h - 26, ix + 8, y + h - 18], fill=hex_to_rgba(dot_col))
        draw.text((ix + 14, y + h - 32), "USB" if snap.usb_connected else "HTTP", font=f_tiny, fill=hex_to_rgba(theme.ink_muted))

    st = snap.current_agent.status if snap.current_agent else AgentStatus.IDLE
    _paste_pet_if_targeted(canvas, "clock_br", x, y, w, h, st, ctx)


def _draw_weather_gps(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    mod: dict[str, Any],
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    opts: dict[str, Any] = mod.get("opts") or {}
    style = str(mod.get("style") or "standard")

    wx = snap.weather
    pad = max(14, min(24, int(min(w, h) * 0.08)))
    ix = x + pad
    micro = w < 240 or style == "compact"
    show_wicon = bool(opts.get("show_weather_icon", True)) and style != "minimal"
    show_cond = bool(opts.get("show_condition", True)) and style != "minimal"
    show_city = bool(opts.get("show_city", True)) and style != "minimal"
    show_pin = bool(opts.get("show_gps_pin", True)) and show_city
    show_mm = bool(opts.get("show_minmax", True)) and (not micro) and style != "minimal"

    icon_sz = max(32, min(78, int(min(w * 0.24, h * 0.36)))) if show_wicon else 0
    if micro and icon_sz:
        icon_sz = min(icon_sz, 44)
    top_y = y + max(pad, int(h * (0.10 if h < 240 else 0.16)))
    if show_wicon:
        w_icon = render_weather_icon(wx.icon_key, icon_sz, is_dark=theme.is_dark)
        canvas.alpha_composite(w_icon, (ix, top_y))

    temp_str = f"{round(wx.temp_c)}°" if wx.temp_c is not None else "--°"
    tx = ix + (icon_sz + 10 if show_wicon else 0)
    avail_t_w = max(55, (x + w - pad) - tx - (46 if show_cond else 0))
    f_temp = _fit_font(draw, temp_str, theme, 66 if not show_wicon else (56 if not micro else 40), 22, avail_t_w, max(36, int(h * 0.44)), prefer_num=True)
    draw.text((tx, top_y + 2), temp_str, font=f_temp, fill=hex_to_rgba(theme.ink_primary))
    tw = _text_width(draw, temp_str, f_temp)
    if show_cond and (x + w - pad) - (tx + tw + 8) >= 28:
        cond_txt = wx.condition_zh or "阴"
        f_cond = _fit_font(draw, cond_txt, theme, 22 if not micro else 17, 12, (x + w - pad) - (tx + tw + 8), 36, prefer_num=False)
        draw.text((tx + tw + 8, top_y + max(4, (icon_sz or 48) // 3)), cond_txt, font=f_cond, fill=hex_to_rgba(theme.ink_secondary))

    if show_city or show_mm:
        f_meta = _fit_font(draw, "杭州市 99°/99°", theme, 16 if micro else 19, 12, max(80, w - pad * 2 - 24), 28, prefer_num=False)
        meta_h = _font_lh(f_meta, 1.2)
        pin_y = y + h - pad - meta_h
        cx_text = ix
        if show_pin:
            pin = render_gps_pin_icon(18, theme.accent_primary if wx.location_source == "gps" else theme.ink_muted)
            canvas.alpha_composite(pin, (ix + 2, pin_y + max(0, (meta_h - 18) // 2)))
            cx_text = ix + 24
        city_p = wx.city if show_city else ""
        mm_p = f"{round(wx.temp_min_c)}°/{round(wx.temp_max_c)}°" if (show_mm and wx.temp_min_c is not None and wx.temp_max_c is not None) else ""
        full_line = "  ".join(p for p in (city_p, mm_p) if p)
        if full_line:
            city_line = _truncate_text(draw, full_line, f_meta, (x + w - pad) - cx_text)
            draw.text((cx_text, pin_y), city_line, font=f_meta, fill=hex_to_rgba(theme.ink_secondary))


def _draw_agent_stage(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    agents = snap.agents
    ag_cfg: dict[str, Any] = ctx["agent_display"]
    layout_mode = str(ag_cfg.get("layout_mode") or "auto")

    if not agents:
        st = theme.status_style(AgentStatus.IDLE)
        _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"], is_hero=True)
        draw = ImageDraw.Draw(canvas)
        idle_txt = "当前无任务"
        sub_txt = "等待智能体启动"
        f_idle = _fit_font(draw, idle_txt, theme, 44 if h >= 220 else 30, 20, w - 120, 64, prefer_num=False)
        f_sub = _load_font("cjk_reg", 16 if h >= 220 else 13)
        tw_i = _text_width(draw, idle_txt, f_idle)
        th_i = _font_lh(f_idle, 1.2)
        g_sz = min(44, max(28, int(th_i * 0.85)))
        total_w = g_sz + 14 + tw_i
        sx = int(x + max(20, (w - total_w) / 2))
        sy = int(y + max(16, (h - th_i - 26) / 2))
        glyph = render_status_glyph(AgentStatus.IDLE, g_sz, st.accent)
        canvas.alpha_composite(glyph, (sx, sy + max(0, (th_i - g_sz) // 2)))
        draw.text((sx + g_sz + 14, sy), idle_txt, font=f_idle, fill=hex_to_rgba(theme.ink_primary))
        if h >= 160:
            sw = _text_width(draw, sub_txt, f_sub)
            draw.text((int(x + (w - sw) / 2), sy + th_i + 8), sub_txt, font=f_sub, fill=hex_to_rgba(theme.ink_muted))
        _paste_pet_if_targeted(canvas, "agent_br", x, y, w, h, AgentStatus.IDLE, ctx)
        return

    col_idx = ctx.get("cur_col_idx", -1)
    col_slot = f"col:{col_idx}" if col_idx >= 0 else ""

    if len(agents) == 1 or layout_mode == "single" or w < 460:
        ag = snap.current_agent or agents[0]
        pet_rect = _compute_pet_rect(("agent_br", col_slot), x, y, w, h, ag.status, snap, ctx)
        _draw_single_agent_card(canvas, x, y, w, h, ag, snap, theme, ctx, pet_rect=pet_rect)
        _paste_pet_if_targeted(canvas, "agent_br", x, y, w, h, ag.status, ctx)
        return

    n = len(agents)
    pair_start = (snap.active_index % n) if n > 2 else 0
    left_ag = agents[pair_start]
    right_ag = agents[(pair_start + 1) % n]

    split_gap = 12
    half_w = (w - split_gap) // 2
    show_rail = n > 2
    pane_h = h - (36 if show_rail else 0)

    # Check exact pet overlap per split pane (supports agent_br or col:N placement)
    anc = str(ctx.get("pet_anchor") or "br")
    rx, rw = x + half_w + split_gap, w - half_w - split_gap
    left_pet_rect = None
    right_pet_rect = None
    if bool(ctx.get("pet_enabled", True)):
        if ctx["pet_position"] == "agent_br":
            right_pet_rect = _compute_pet_rect(("agent_br",), rx, y, rw, pane_h, right_ag.status, snap, ctx)
        elif ctx["pet_position"] == col_slot:
            col_rect = _compute_pet_rect((col_slot,), x, y, w, h, active_status_for_col := left_ag.status, snap, ctx)
            if col_rect is not None:
                if col_rect[0] < x + half_w:
                    left_pet_rect = col_rect
                if col_rect[2] > rx:
                    right_pet_rect = col_rect

    _draw_split_agent_pane(canvas, x, y, half_w, pane_h, left_ag, snap, theme, ctx, pet_rect=left_pet_rect, is_hero=True)
    _draw_split_agent_pane(canvas, rx, y, rw, pane_h, right_ag, snap, theme, ctx, pet_rect=right_pet_rect, is_hero=False)

    if show_rail:
        draw = ImageDraw.Draw(canvas)
        rail_y = y + h - 26
        dot_x = x + 16
        for i, a in enumerate(agents):
            a_st = theme.status_style(a.status)
            is_vis = i in (pair_start, (pair_start + 1) % n)
            dw = 30 if is_vis else 12
            draw.rounded_rectangle(
                [dot_x, rail_y + 2, dot_x + dw, rail_y + 12],
                radius=2 if theme.radius <= 6 else 5,
                fill=hex_to_rgba(a_st.accent if is_vis else theme.track_bg),
            )
            dot_x += dw + 8

        f_cnt = _load_font("mono", 17)
        cnt_txt = f"{pair_start + 1}-{(pair_start + 1) % n + 1} / {n}"
        cw = _text_width(draw, cnt_txt, f_cnt)
        draw.text((x + w - cw - 16, rail_y - 2), cnt_txt, font=f_cnt, fill=hex_to_rgba(theme.ink_muted))

        prog_w = 180
        prog_x = int(x + w - cw - prog_w - 32)
        _draw_progress_bar(
            draw, prog_x, rail_y + 3, prog_w, 8,
            snap.carousel_progress * 100.0,
            hex_to_rgba(theme.track_bg), hex_to_rgba(theme.accent_primary),
            bar_style=theme.bar_style,
        )

    _paste_pet_if_targeted(canvas, "agent_br", x + half_w + split_gap, y, w - half_w - split_gap, pane_h, right_ag.status, ctx)


def _resolve_agent_header_lines(agent: AgentState, ag_cfg: dict[str, Any]) -> tuple[str, str]:
    """Return (primary_headline, secondary_subline) honoring primary_header & toggle switches."""
    proj = agent.workspace if ag_cfg.get("show_project_name", True) else ""
    chat = agent.task_title if ag_cfg.get("show_chat_title", True) else ""
    ag_name = agent.display_name if ag_cfg.get("show_agent_name", True) else ""
    pref = str(ag_cfg.get("primary_header") or "project")

    if pref == "chat":
        order = [chat, proj, ag_name]
    elif pref == "agent":
        order = [ag_name, proj, chat]
    else:
        order = [proj, ag_name, chat]

    non_empty = [s for s in order if s]
    primary = non_empty[0] if non_empty else agent.display_name
    sec_parts = [s for s in non_empty[1:] if s != primary]
    if ag_cfg.get("show_step") and (agent.current_step_label or agent.step_count):
        sec_parts.append(agent.current_step_label or f"Step {agent.step_count}")
    if ag_cfg.get("show_elapsed", True) and agent.elapsed_s > 0:
        sec_parts.append(format_elapsed(agent.elapsed_s))
    return primary, " · ".join(sec_parts)


def _line_bounds_avoiding_pet(
    base_x: int,
    full_w: float,
    line_y: int,
    line_h: int,
    pet_rect: Optional[tuple[int, int, int, int]],
    card_center_x: float,
) -> tuple[int, float]:
    """Use full card width unless a pet sprite vertically overlaps this exact line."""
    if pet_rect is None:
        return base_x, full_w
    px0, py0, px1, py1 = pet_rect
    # No vertical overlap -> full width!
    if (line_y + line_h) <= (py0 - 6) or line_y >= (py1 + 6):
        return base_x, full_w
    pet_cx = (px0 + px1) / 2.0
    if pet_cx >= card_center_x:
        # Pet is on the right -> trim right margin cleanly
        avail = max(80.0, (px0 - 12) - base_x)
        return base_x, min(full_w, avail)
    # Pet is on the left -> shift line start past pet
    new_x = max(base_x, px1 + 12)
    avail = max(80.0, (base_x + full_w) - new_x)
    return new_x, avail


def _draw_structured_digest(
    draw: ImageDraw.ImageDraw,
    ix: int,
    cy: int,
    max_w: float,
    bottom_limit: int,
    agent: AgentState,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ag_cfg: dict[str, Any],
    compact: bool = False,
    pet_rect: Optional[tuple[int, int, int, int]] = None,
) -> None:
    """Space-filling adaptive digest: expands across freed width/height when pet is elsewhere."""
    st = theme.status_style(agent.status)
    show_chat = ag_cfg.get("show_chat_title", True)
    show_prompt = ag_cfg.get("show_prompt", True)
    card_cx = ix + max_w / 2.0

    f_tag = _load_font("cjk_bold", 14 if compact else 16)
    f_task = _theme_text_font(theme, agent.task_title or "", 19 if compact else 23)
    f_act = _load_font("cjk_reg", 18 if compact else 21)
    f_step = _load_font("cjk_reg", 15 if compact else 17)
    tag_h = _font_lh(f_tag, 1.45, floor=22)
    task_step = _font_lh(f_task, 1.38, floor=24)
    act_step = _font_lh(f_act, 1.40, floor=24)
    step_h = _font_lh(f_step, 1.35, floor=20)

    # 1. Task block (wraps up to 2 lines if space permits)
    if show_chat and agent.task_title and cy + task_step <= bottom_limit:
        lx, lw = _line_bounds_avoiding_pet(ix, max_w, cy, task_step, pet_rect, card_cx)
        tag_txt = "任务"
        tw = _text_width(draw, tag_txt, f_tag) + 14
        draw.rounded_rectangle([lx, cy + 2, int(lx + tw), cy + tag_h], radius=6, fill=hex_to_rgba(theme.card_elevated))
        draw.text((lx + 7, cy + max(2, (tag_h - f_tag.size) // 2 - 2 if hasattr(f_tag, "size") else 3)), tag_txt, font=f_tag, fill=hex_to_rgba(theme.ink_secondary))

        task_clean = format_clean_digest(agent.task_title, 180)
        first_w = max(60.0, lw - tw - 10)
        t_lines = _wrap_lines(draw, task_clean, f_task, first_w)
        if t_lines:
            draw.text((int(lx + tw + 10), cy), t_lines[0], font=f_task, fill=hex_to_rgba(theme.ink_primary))
            cy += task_step
            if len(t_lines) > 1 and cy + task_step <= bottom_limit:
                lx2, lw2 = _line_bounds_avoiding_pet(ix, max_w, cy, task_step, pet_rect, card_cx)
                rem_t = _truncate_text(draw, " ".join(t_lines[1:]), f_task, lw2)
                draw.text((lx2, cy), rem_t, font=f_task, fill=hex_to_rgba(theme.ink_primary))
                cy += task_step
            else:
                cy += 4

    # 2. Action / Status Prompt block (dynamically wraps across ALL available lines!)
    if show_prompt and agent.important_prompt and cy + act_step <= bottom_limit:
        act_label = {
            AgentStatus.NEEDS_APPROVAL: "审批",
            AgentStatus.NEEDS_INPUT: "提问",
            AgentStatus.ERROR: "报错",
            AgentStatus.DONE: "结果",
            AgentStatus.STALE: "停滞",
        }.get(agent.status, "动作")

        lx, lw = _line_bounds_avoiding_pet(ix, max_w, cy, act_step, pet_rect, card_cx)
        aw = _text_width(draw, act_label, f_tag) + 14
        draw.rounded_rectangle([lx, cy + 2, int(lx + aw), cy + tag_h], radius=6, fill=hex_to_rgba(st.pill_bg))
        draw.text((lx + 7, cy + max(2, (tag_h - f_tag.size) // 2 - 2 if hasattr(f_tag, "size") else 3)), act_label, font=f_tag, fill=hex_to_rgba(st.pill_fg))

        digest = format_clean_digest(agent.important_prompt, 320)
        line_step = act_step
        rem_text = digest
        first_line = True
        max_act_lines = 4 if compact else 5
        drawn_lines = 0
        while rem_text and drawn_lines < max_act_lines and (cy + line_step) <= bottom_limit + 4:
            cur_x, cur_w = _line_bounds_avoiding_pet(ix, max_w, cy, line_step, pet_rect, card_cx)
            if first_line:
                draw_x = int(cur_x + aw + 10)
                avail_w = max(50.0, cur_w - aw - 10)
            else:
                draw_x = cur_x
                avail_w = cur_w

            is_last_slot = (drawn_lines + 1 >= max_act_lines) or (cy + line_step * 2 > bottom_limit + 4)
            wrapped_step = _wrap_lines(draw, rem_text, f_act, avail_w)
            if not wrapped_step:
                break
            if is_last_slot and len(wrapped_step) > 1:
                line_out = _truncate_text(draw, rem_text, f_act, avail_w)
                rem_text = ""
            else:
                line_out = wrapped_step[0]
                rem_text = " ".join(wrapped_step[1:]).strip()
            draw.text((draw_x, cy), line_out, font=f_act, fill=hex_to_rgba(st.prompt_fg))
            cy += line_step
            first_line = False
            drawn_lines += 1

    # 3. Recent Steps Timeline (fills remaining freed vertical space automatically!)
    steps = [s for s in (agent.recent_steps or []) if s]
    if show_prompt and ag_cfg.get("show_recent_steps", True) and steps and (bottom_limit - cy) >= step_h + 12:
        cy += 4
        lx_div, lw_div = _line_bounds_avoiding_pet(ix, max_w, cy, 8, pet_rect, card_cx)
        draw.line([(lx_div, cy), (lx_div + lw_div, cy)], fill=hex_to_rgba(theme.divider), width=1)
        cy += 8
        for step_txt in steps:
            if cy + step_h > bottom_limit + 2:
                break
            sx, sw = _line_bounds_avoiding_pet(ix, max_w, cy, step_h, pet_rect, card_cx)
            s_clean = _truncate_text(draw, f"· {format_clean_digest(step_txt, 90)}", f_step, sw)
            draw.text((sx, cy), s_clean, font=f_step, fill=hex_to_rgba(theme.ink_muted))
            cy += step_h


def _draw_single_agent_card(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    agent: AgentState,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
    pet_rect: Optional[tuple[int, int, int, int]] = None,
) -> None:
    ag_cfg: dict[str, Any] = ctx["agent_display"]
    st = theme.status_style(agent.status)
    spec = resolve_agent_spec(agent.provider)
    tint = st.card_wash if agent.status.is_urgent else None
    border = st.accent if agent.status.is_urgent else None
    _composite_frosted_panel(
        canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"],
        tint_hex=tint, border_hex=border, border_w=3 if agent.status.is_urgent else 2, is_hero=True,
    )
    draw = ImageDraw.Draw(canvas)

    if theme.chrome_style not in ("google_4bar", "figma_handles", "claude_spine"):
        bar_col = st.accent if agent.status.is_urgent else spec.brand_color
        draw.rounded_rectangle([x + 28, y + 7, x + w - 28, y + 11], radius=2, fill=hex_to_rgba(bar_col))

    compact = w < 480 or h < 240
    ix = x + (20 if compact else 32)
    right_edge = x + w - (20 if compact else 32)
    cy = y + (16 if compact else 26)

    # Header identity row
    primary_txt, sub_txt = _resolve_agent_header_lines(agent, ag_cfg)
    has_icon = bool(ag_cfg.get("show_brand_icon", True))
    badge_sz = (40 if compact else 56) if has_icon else 0
    if has_icon:
        badge = render_agent_icon(agent.provider, badge_sz, is_dark_surface=theme.is_dark)
        canvas.alpha_composite(badge, (ix, cy))

    tx = ix + (badge_sz + 14 if has_icon else 0)
    f_head = _fit_font(draw, primary_txt, theme, 22 if compact else 30, 15, max(80, right_edge - tx - 10), 44, prefer_num=False)
    draw.text((tx, cy - 2), _truncate_text(draw, primary_txt, f_head, max(80, right_edge - tx - 10)), font=f_head, fill=hex_to_rgba(theme.ink_primary))

    head_h = _font_lh(f_head, 1.18, floor=26)
    sub_h = 0
    if sub_txt and not compact:
        f_sub = _load_font("cjk_reg", 17)
        sub_fit = _truncate_text(draw, sub_txt, f_sub, max(80, right_edge - tx - 10))
        draw.text((tx, cy + head_h), sub_fit, font=f_sub, fill=hex_to_rgba(theme.ink_muted))
        sub_h = _font_lh(f_sub, 1.25, floor=22)
    cy += max(badge_sz + 12, head_h + sub_h + 10) if (has_icon or not compact) else max(36, head_h + 8)

    # Status hero row
    show_phrase = bool(ag_cfg.get("show_status_phrase", True))
    show_badge = bool(ag_cfg.get("show_status_badge", True))
    if show_phrase or show_badge:
        phase = (snap.now_ts * 2.2) % (2 * math.pi)
        g_sz = 32 if compact else 48
        glyph = render_status_glyph(agent.status, g_sz, st.accent, phase_rad=phase)
        canvas.alpha_composite(glyph, (ix, cy + 4))
        sx = ix + g_sz + 12

        row_h = g_sz + 14
        if show_phrase:
            phrase = agent.status.glance_phrase
            f_phr = _fit_font(draw, phrase, theme, 36 if compact else 54, 20, max(60, right_edge - sx - (95 if show_badge else 10)), 72, prefer_num=True)
            draw.text((sx, cy - 2), phrase, font=f_phr, fill=hex_to_rgba(st.accent))
            sx += int(_text_width(draw, phrase, f_phr)) + 14
            row_h = max(row_h, _font_lh(f_phr, 1.20, floor=40))

        if show_badge:
            f_zh = _load_font("cjk_bold", 16 if compact else 22)
            zh_txt = agent.status.zh_label
            zw = _text_width(draw, zh_txt, f_zh)
            if sx + zw + 26 <= right_edge:
                bh = max(28 if compact else 38, _font_lh(f_zh, 1.45))
                draw.rounded_rectangle([sx, cy + 6, int(sx + zw + 26), cy + 6 + bh], radius=min(20, theme.radius), fill=hex_to_rgba(st.pill_bg))
                draw.text((sx + 13, cy + 6 + max(2, (bh - f_zh.size) // 2 - 2 if hasattr(f_zh, "size") else 4)), zh_txt, font=f_zh, fill=hex_to_rgba(st.pill_fg))
        cy += row_h + 10

    if compact:
        return

    _draw_structured_digest(draw, ix, cy + 4, w - 64, y + h - 16, agent, snap, theme, ag_cfg, compact=False, pet_rect=pet_rect)


def _draw_split_agent_pane(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    agent: AgentState,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
    pet_rect: Optional[tuple[int, int, int, int]] = None,
    is_hero: bool = False,
) -> None:
    ag_cfg: dict[str, Any] = ctx["agent_display"]
    st = theme.status_style(agent.status)
    spec = resolve_agent_spec(agent.provider)
    tint = st.card_wash if agent.status.is_urgent else None
    border = st.accent if agent.status.is_urgent else None
    _composite_frosted_panel(
        canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"],
        tint_hex=tint, border_hex=border, border_w=3 if agent.status.is_urgent else 2, is_hero=is_hero,
    )
    draw = ImageDraw.Draw(canvas)

    if theme.chrome_style not in ("google_4bar", "figma_handles", "claude_spine"):
        draw.rounded_rectangle([x + 20, y + 6, x + w - 20, y + 10], radius=2, fill=hex_to_rgba(st.accent if agent.status.is_urgent else spec.brand_color))

    ix = x + 20
    right_edge = x + w - 20
    cy = y + 20

    primary_txt, sub_txt = _resolve_agent_header_lines(agent, ag_cfg)
    has_icon = bool(ag_cfg.get("show_brand_icon", True))
    badge_sz = 46 if has_icon else 0
    if has_icon:
        badge = render_agent_icon(agent.provider, badge_sz, is_dark_surface=theme.is_dark)
        canvas.alpha_composite(badge, (ix, cy))

    tx = ix + (badge_sz + 12 if has_icon else 0)
    f_proj = _fit_font(draw, primary_txt, theme, 24, 14, max(70, right_edge - tx), 38, prefer_num=False)
    draw.text((tx, cy - 2), _truncate_text(draw, primary_txt, f_proj, right_edge - tx), font=f_proj, fill=hex_to_rgba(theme.ink_primary))

    proj_h = _font_lh(f_proj, 1.2, floor=24)
    sub_h = 0
    if sub_txt:
        f_sub = _load_font("cjk_reg", 15)
        draw.text((tx, cy + proj_h), _truncate_text(draw, sub_txt, f_sub, right_edge - tx), font=f_sub, fill=hex_to_rgba(theme.ink_muted))
        sub_h = _font_lh(f_sub, 1.25, floor=20)
    cy += max(badge_sz + 12, proj_h + sub_h + 10)

    show_phrase = bool(ag_cfg.get("show_status_phrase", True))
    show_badge = bool(ag_cfg.get("show_status_badge", True))
    if show_phrase or show_badge:
        phase = (snap.now_ts * 2.2) % (2 * math.pi)
        narrow = w < 440
        g_sz = 32 if narrow else 38
        glyph = render_status_glyph(agent.status, g_sz, st.accent, phase_rad=phase)
        canvas.alpha_composite(glyph, (ix, cy + 4))
        sx = ix + g_sz + 10

        row_h = g_sz + 12
        if show_phrase:
            phrase = agent.status.glance_phrase
            f_phrase = _fit_font(draw, phrase, theme, 32 if narrow else 38, 20, max(60, right_edge - sx - (82 if show_badge else 8)), 54, prefer_num=True)
            draw.text((sx, cy), phrase, font=f_phrase, fill=hex_to_rgba(st.accent))
            sx += int(_text_width(draw, phrase, f_phrase)) + 12
            row_h = max(row_h, _font_lh(f_phrase, 1.22, floor=36))

        if show_badge:
            f_zh = _load_font("cjk_bold", 16 if narrow else 18)
            zh_txt = agent.status.zh_label
            zw = _text_width(draw, zh_txt, f_zh)
            if sx + zw + 22 <= right_edge:
                bh = max(30, _font_lh(f_zh, 1.45))
                draw.rounded_rectangle([sx, cy + 6, int(sx + zw + 22), cy + 6 + bh], radius=min(16, theme.radius), fill=hex_to_rgba(st.pill_bg))
                draw.text((sx + 11, cy + 6 + max(2, (bh - f_zh.size) // 2 - 2 if hasattr(f_zh, "size") else 3)), zh_txt, font=f_zh, fill=hex_to_rgba(st.pill_fg))
        cy += row_h + 10

    _draw_structured_digest(draw, ix, cy, w - 40, y + h - 14, agent, snap, theme, ag_cfg, compact=True, pet_rect=pet_rect)


def _draw_agent_board(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    bd_cfg: dict[str, Any] = ctx["board_display"]
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)

    pad = max(14, min(24, int(min(w, h) * 0.08)))
    ix = x + pad
    right_edge = x + w - pad
    inner_w = right_edge - ix

    title_x = ix
    if theme.chrome_style == "macos_dots":
        for di, dc in enumerate(("#FF5F57", "#FEBC2E", "#28C840")):
            dx = ix + di * 16
            draw.ellipse([dx, y + 24, dx + 10, y + 34], fill=hex_to_rgba(dc))
        title_x = ix + 56

    f_hdr = _fit_font(draw, "Board", theme, 20 if w < 300 else 22, 15, max(60, inner_w - 60), 32, prefer_num=False)
    f_pill = _load_font("cjk_bold", 15)
    draw.text((title_x, y + 16), "Board", font=f_hdr, fill=hex_to_rgba(theme.ink_primary))

    agent = snap.current_agent
    if agent is None:
        f_idle = _fit_font(draw, "当前无任务", theme, 24, 15, inner_w, 38, prefer_num=False)
        iw = _text_width(draw, "当前无任务", f_idle)
        ih = _font_lh(f_idle, 1.2)
        draw.text((int(x + (w - iw) / 2), int(y + (h - ih) / 2)), "当前无任务", font=f_idle, fill=hex_to_rgba(theme.ink_muted))
        _paste_pet_if_targeted(canvas, "board_br", x, y, w, h, AgentStatus.IDLE, ctx)
        return

    if bd_cfg.get("show_agent_badge", True) and w >= 240:
        spec = resolve_agent_spec(agent.provider)
        ag_name = _truncate_text(draw, agent.display_name, f_pill, max(60, inner_w - 110))
        nw = _text_width(draw, ag_name, f_pill)
        px0 = int(right_edge - nw - 32)
        p_bg = blend_hex(spec.brand_color, theme.card, 0.15)
        p_fg = spec.brand_color if theme.is_dark else blend_hex(spec.brand_color, "#111827", 0.72)
        draw.rounded_rectangle([px0, y + 18, right_edge, y + 46], radius=min(14, theme.radius), fill=hex_to_rgba(p_bg))
        draw.ellipse([px0 + 10, y + 28, px0 + 18, y + 36], fill=hex_to_rgba(spec.brand_color))
        draw.text((px0 + 23, y + 21), ag_name, font=f_pill, fill=hex_to_rgba(p_fg))

    cy = y + max(50, _font_lh(f_hdr, 1.5) + 22)

    # Build visible metadata rows dynamically
    meta_rows: list[tuple[str, str, str]] = []
    if bd_cfg.get("show_project", False) and agent.workspace:
        meta_rows.append(("当前项目", agent.workspace, theme.ink_primary))
    if bd_cfg.get("show_model", True):
        meta_rows.append(("当前模型", agent.model_name or agent.display_name, theme.ink_primary))
    if bd_cfg.get("show_step", True):
        step_v = agent.current_step_label or (f"Step {agent.step_count}" if agent.step_count else "运行中")
        meta_rows.append(("工作 Step", step_v, theme.status_style(agent.status).accent))

    if meta_rows and h >= 180:
        f_lbl = _load_font("cjk_reg", 15 if h >= 280 else 13)
        row_h = max(24, _font_lh(f_lbl, 1.65))
        max_rows = max(1, (y + h - 90 - cy) // row_h)
        vis_rows = meta_rows[:max_rows]
        meta_h = len(vis_rows) * row_h + 12
        draw.rounded_rectangle(
            [ix, cy, right_edge, cy + meta_h],
            radius=min(14, theme.radius),
            fill=hex_to_rgba(theme.card_elevated, 220),
            outline=hex_to_rgba(theme.divider),
            width=1,
        )
        lbl_max_w = max(64, int(inner_w * 0.36))
        for ri, (lbl, val, vcol) in enumerate(vis_rows):
            ry = cy + 6 + ri * row_h
            draw.text((ix + 12, ry + 2), lbl, font=f_lbl, fill=hex_to_rgba(theme.ink_muted))
            f_val = _fit_font(draw, val, theme, 17 if h >= 280 else 14, 11, max(50, inner_w - lbl_max_w - 20), row_h - 4, prefer_num=False)
            v_fit = _truncate_text(draw, val, f_val, max(50, inner_w - lbl_max_w - 20))
            vw = _text_width(draw, v_fit, f_val)
            draw.text((right_edge - 12 - vw, ry + 1), v_fit, font=f_val, fill=hex_to_rgba(vcol))
        cy += meta_h + 10

    if h < 230:
        return

    q = agent.quota
    q_avail = y + h - 16 - cy
    show_5h = bool(bd_cfg.get("show_quota_5h", True))
    show_7d = bool(bd_cfg.get("show_quota_7d", True))
    show_rst = bool(bd_cfg.get("show_reset_time", True))

    blocks = []
    if q.has_limit:
        if show_5h:
            blocks.append(("limit", "5小时剩余额度", q.five_hour, q.source))
        if show_7d:
            blocks.append(("limit", "本周剩余额度", q.weekly, "" if show_5h else q.source))
    else:
        if show_5h:
            blocks.append(("usage", "5小时实测用量", (q.tokens_5h, f"{q.steps_5h} 步"), ""))
        if show_7d:
            blocks.append(("usage", "本周7天实测用量", (q.tokens_7d, f"{q.steps_7d} 步"), ""))

    if not blocks or q_avail < 64:
        return

    gap = 10
    box_h = (q_avail - gap * (len(blocks) - 1)) // len(blocks)
    for idx_b, (kind, lbl, data, src_txt) in enumerate(blocks):
        wy = cy + idx_b * (box_h + gap)
        draw.rounded_rectangle(
            [ix, wy, right_edge, wy + box_h],
            radius=min(14, theme.radius),
            fill=hex_to_rgba(theme.card_elevated, 220),
            outline=hex_to_rgba(theme.divider),
            width=1,
        )
        f_wl = _load_font("cjk_bold", 17 if box_h >= 100 else 15)
        f_rst = _load_font("cjk_reg", 15)

        if kind == "limit":
            win = data
            if win is None:
                draw.text((ix + 12, wy + 12), lbl, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
                draw.text((ix + 12, wy + 44), "—", font=f_rst, fill=hex_to_rgba(theme.ink_muted))
                continue
            rem = win.resolved_remaining()
            col = _quota_color(rem, theme)
            pct_s = f"{round(rem)}%" if rem is not None else "--%"
            f_pct = _fit_font(draw, pct_s, theme, 36 if box_h >= 105 else 28, 20, 110, 44, prefer_num=True)
            draw.text((ix + 12, wy + 12), win.label or lbl, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
            pw = _text_width(draw, pct_s, f_pct)
            draw.text((right_edge - 12 - pw, wy + 6), pct_s, font=f_pct, fill=hex_to_rgba(col))
            bar_y = wy + min(56, int(box_h * 0.52))
            _draw_progress_bar(draw, ix + 12, bar_y, inner_w - 24, 10, rem, hex_to_rgba(theme.track_bg), hex_to_rgba(col), bar_style=theme.bar_style)
            if show_rst and box_h >= 92:
                rst = _truncate_text(draw, win.resolved_reset_text(snap.now_ts), f_rst, inner_w - 90)
                draw.text((ix + 12, bar_y + 20), rst, font=f_rst, fill=hex_to_rgba(theme.ink_muted))
                if src_txt:
                    srw = _text_width(draw, src_txt, f_rst)
                    draw.text((right_edge - 12 - srw, bar_y + 20), src_txt, font=f_rst, fill=hex_to_rgba(theme.ink_muted))
        else:
            tok_val, steps_lbl = data
            val_txt = f"{format_tokens(tok_val)} tok" if tok_val else "—"
            draw.text((ix + 12, wy + 12), lbl, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
            f_big = _fit_font(draw, val_txt, theme, 32 if box_h >= 105 else 24, 18, inner_w - 24, 42, prefer_num=True)
            draw.text((ix + 12, wy + max(36, int(box_h * 0.36))), val_txt, font=f_big, fill=hex_to_rgba(theme.accent_primary))
            if show_rst and box_h >= 92:
                draw.text((ix + 12, wy + box_h - 28), steps_lbl, font=f_rst, fill=hex_to_rgba(theme.ink_muted))

    _paste_pet_if_targeted(canvas, "board_br", x, y, w, h, agent.status, ctx)


def _draw_pet_companion(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    mod: dict[str, Any],
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    opts: dict[str, Any] = mod.get("opts") or {}
    ov = ctx.get("layer_override")
    is_borderless_free = isinstance(ov, dict) and bool(ov.get("borderless", False)) and float(ov.get("opacity", 1.0)) <= 0.05
    show_card = bool(opts.get("show_card", not is_borderless_free))
    if show_card:
        _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    if not ctx.get("pet_enabled", True):
        if show_card:
            f_off = _load_font("cjk_reg", 18)
            draw.text((x + 20, y + h // 2 - 10), "—", font=f_off, fill=hex_to_rgba(theme.ink_muted))
        return
    ag = snap.current_agent
    st = ag.status if ag else AgentStatus.IDLE
    pe: Optional[PetEngine] = ctx["pet_engine"]
    if pe is not None:
        pet = pe.load_pet(ctx["pet_id"])
        default_sn = False if is_borderless_free else True
        show_name = bool(opts.get("show_name", default_sn)) and bool(pet) and h >= 170
        base_ratio = 0.88 if not show_card else (0.64 if show_name else 0.78)
        scale_mul = 1.0 if is_borderless_free else ctx["pet_scale"]
        target_h = max(36, min(h - 4, int(min(w, h) * base_ratio * scale_mul)))
        im = pe.get_frame(
            ctx["pet_id"], st, snap.now_ts, target_h, smooth=bool(ctx.get("smooth_interpolation", True))
        )
        if im is not None:
            if im.width > w - 4:
                scale_w = max(0.2, (w - 4) / float(im.width))
                im = im.resize((max(24, int(im.width * scale_w)), max(24, int(im.height * scale_w))), Image.Resampling.LANCZOS)
            px = x + (w - im.width) // 2
            py = y + (h - im.height) // 2 - (10 if show_name else 0)
            canvas.alpha_composite(im, (max(x, px), max(y, py)))
        if show_name and pet:
            f_nm = _load_font("cjk_bold", 16)
            nm = _truncate_text(draw, pet.display_name, f_nm, w - 24)
            nw = _text_width(draw, nm, f_nm)
            draw.text((x + (w - nw) / 2, y + h - _font_lh(f_nm, 1.35) - 6), nm, font=f_nm, fill=hex_to_rgba(theme.ink_secondary))


def _draw_info_widget(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    mtype: str,
    mod: dict[str, Any],
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    """Geometry-aware parameter & info-stream widget supporting custom icons & bar/ring/sparkline/minimal styles."""
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    tel: dict[str, Any] = ctx["telemetry"]
    prefs: dict[str, Any] = ctx["widget_prefs"]

    pad = max(12, min(22, int(min(w, h) * 0.08)))
    ix = x + pad
    rx = x + w - pad
    bw = rx - ix
    micro = w < 250 or h < 220

    opts: dict[str, Any] = mod.get("opts") or {}
    icon_key = str(mod.get("icon") or DEFAULT_WIDGET_ICONS.get(mtype, "sparkle"))
    style = str(mod.get("style") or "bar")
    custom_lbl = str(mod.get("label") or "").strip()
    show_icon = bool(opts.get("show_icon", True)) and icon_key != "none"
    show_title = bool(opts.get("show_title", True))
    show_sub = bool(opts.get("show_sub", True))

    def draw_hdr(default_title: str, tag: str = "", accent: Optional[str] = None) -> int:
        title = (custom_lbl or default_title) if show_title else ""
        ic_sz = (18 if micro else 22) if show_icon else 0
        if ic_sz > 0:
            ic_img = render_widget_icon(icon_key, ic_sz, accent or theme.accent_primary)
            canvas.alpha_composite(ic_img, (ix, y + pad))
        tx = ix + (ic_sz + 7 if ic_sz > 0 else 0)
        hdr_h = ic_sz
        if title:
            f_title = _fit_font(draw, title, theme, 16 if micro else 18, 12, max(40, rx - tx - (45 if tag and not micro else 0)), 28, prefer_num=False)
            draw.text((tx, y + pad - 1), title, font=f_title, fill=hex_to_rgba(theme.ink_secondary))
            t_used = _text_width(draw, title, f_title)
            hdr_h = max(hdr_h, _font_lh(f_title, 1.25))
        else:
            t_used = 0.0
        if tag and not micro:
            f_tag = _fit_font(draw, tag, theme, 15, 11, max(36, rx - tx - t_used - 10), 24, prefer_num=False)
            tw = _text_width(draw, tag, f_tag)
            if tx + t_used + tw + 10 <= rx:
                draw.text((rx - tw, y + pad + 1), tag, font=f_tag, fill=hex_to_rgba(theme.ink_muted))
                hdr_h = max(hdr_h, _font_lh(f_tag, 1.25))
        if not show_icon and not title and not tag:
            return y + pad
        return y + pad + max(26 if micro else 32, hdr_h + 6)

    def render_metric_widget(
        title: str,
        val_text: str,
        pct: Optional[float],
        col_hex: str,
        tag: str = "",
        sub_text: str = "",
        history: Optional[list[float]] = None,
    ) -> None:
        top_cy = draw_hdr(title, tag, col_hex)
        rem_h = (y + h - pad) - top_cy

        if style == "ring" and pct is not None:
            rad = max(24, min(int(rem_h * 0.44), int(bw * 0.36), 62))
            ring_cx = x + w // 2
            ring_cy = top_cy + rem_h // 2 - (8 if sub_text and rem_h > 110 else 0)
            _draw_ring_gauge(
                canvas,
                ring_cx,
                ring_cy,
                rad,
                pct,
                hex_to_rgba(theme.track_bg),
                hex_to_rgba(col_hex),
                val_text,
                hex_to_rgba(col_hex),
                theme,
            )
            if sub_text and rem_h > 110:
                f_s = _load_font("cjk_reg", 14)
                st_fit = _truncate_text(draw, sub_text, f_s, bw)
                sw = _text_width(draw, st_fit, f_s)
                draw.text((x + (w - sw) / 2, y + h - pad - 18), st_fit, font=f_s, fill=hex_to_rgba(theme.ink_muted))
            return

        if style == "sparkline":
            f_val = _fit_font(draw, val_text, theme, 36 if micro else 46, 20, bw, max(28, int(rem_h * 0.45)), prefer_num=True)
            draw.text((ix, top_cy), val_text, font=f_val, fill=hex_to_rgba(col_hex))
            sp_y = top_cy + int(_text_height(draw, val_text, f_val)) + 10
            sp_h = max(24, (y + h - pad) - sp_y)
            pts = history or [20, 26, 23, 34, 29, 38, float(pct or 32)]
            _draw_sparkline(draw, ix, sp_y, bw, sp_h, pts, hex_to_rgba(col_hex, 240), hex_to_rgba(col_hex, 45))
            return

        if style == "minimal":
            f_val = _fit_font(draw, val_text, theme, 48 if micro else 58, 22, bw, rem_h * 0.72, prefer_num=True)
            vh = _text_height(draw, val_text, f_val)
            draw.text((ix, top_cy + max(0, (rem_h - vh) // 2 - 4)), val_text, font=f_val, fill=hex_to_rgba(col_hex))
            return

        # Default "bar"
        f_val = _fit_font(draw, val_text, theme, 42 if micro else 52, 22, bw, max(30, int(rem_h * 0.56)), prefer_num=True)
        draw.text((ix, top_cy + 2), val_text, font=f_val, fill=hex_to_rgba(col_hex))
        if pct is not None:
            if sub_text and rem_h >= 115:
                f_s = _load_font("cjk_reg", 14)
                draw.text((ix, y + h - pad - 36), _truncate_text(draw, sub_text, f_s, bw), font=f_s, fill=hex_to_rgba(theme.ink_muted))
            _draw_progress_bar(draw, ix, y + h - pad - 14, bw, 10, pct, hex_to_rgba(theme.track_bg), hex_to_rgba(col_hex), bar_style=theme.bar_style)
        elif sub_text:
            f_s = _load_font("cjk_reg", 15)
            draw.text((ix, y + h - pad - 20), _truncate_text(draw, sub_text, f_s, bw), font=f_s, fill=hex_to_rgba(theme.ink_muted))

    if mtype == "cpu_monitor":
        pct = float(tel.get("cpu_pct") or 0.0)
        render_metric_widget("CPU", f"{pct:.0f}%", pct, theme.accent_primary, f"{tel.get('cpu_freq_ghz', 0)}G" if show_sub else "", history=tel.get("cpu_history"))
    elif mtype == "memory_monitor":
        pct = float(tel.get("mem_pct") or 0.0)
        col = theme.quota_high if pct < 75 else theme.quota_mid
        sub = f"{tel.get('mem_used_gb', 0)}/{tel.get('mem_total_gb', 0)}G" if show_sub else ""
        render_metric_widget("内存", f"{pct:.0f}%", pct, col, sub, sub_text=f"{tel.get('mem_used_gb', 0)}G" if show_sub else "")
    elif mtype == "gpu_monitor":
        util = tel.get("gpu_util")
        val_t = f"{util:.0f}%" if util is not None else "iGPU"
        sub_t = f"{tel['gpu_temp']:.0f}°C" if (show_sub and tel.get("gpu_temp") is not None) else ""
        render_metric_widget("GPU", val_t, float(util) if util is not None else None, theme.accent_primary, str(tel.get("gpu_name") or "") if show_sub else "", sub_text=sub_t)
    elif mtype == "disk_usage":
        pct = float(tel.get("disk_pct") or 0.0)
        sub = f"剩{tel.get('disk_free_gb', 0)}G" if show_sub else ""
        render_metric_widget("磁盘", f"{pct:.0f}%", pct, theme.ink_primary, sub, sub_text=sub)
    elif mtype == "battery_power":
        bp = tel.get("battery_pct")
        plugged = tel.get("battery_plugged", True)
        render_metric_widget("电源", f"{bp:.0f}%" if bp is not None else "AC", float(bp) if bp is not None else None, theme.quota_high if plugged else theme.quota_mid, ("AC" if plugged else "BAT") if show_sub else "")
    elif mtype == "network_speed":
        top_cy = draw_hdr("网速", accent=theme.quota_high)
        up = float(tel.get("net_up_kbps") or 0.0)
        dn = float(tel.get("net_down_kbps") or 0.0)
        dn_s = f"↓ {dn/1024:.1f}M" if dn >= 1024 else f"↓ {dn:.0f}K"
        up_s = f"↑ {up/1024:.1f}M" if up >= 1024 else f"↑ {up:.0f}K"
        show_dn = bool(opts.get("show_download", True))
        show_up = bool(opts.get("show_upload", True))
        if style == "sparkline":
            f_dn = _fit_font(draw, dn_s, theme, 32 if micro else 38, 16, bw, 44, prefer_num=True)
            draw.text((ix, top_cy), dn_s if show_dn else up_s, font=f_dn, fill=hex_to_rgba(theme.quota_high))
            sp_y = top_cy + int(_text_height(draw, dn_s, f_dn)) + 10
            sp_h = max(24, (y + h - pad) - sp_y)
            _draw_sparkline(draw, ix, sp_y, bw, sp_h, [12, 24, 18, 42, 30, 50, max(10.0, min(100.0, dn / 20.0))], hex_to_rgba(theme.quota_high, 240), hex_to_rgba(theme.quota_high, 45))
        else:
            cur_y = top_cy + 4
            if show_dn:
                f_dn = _fit_font(draw, dn_s, theme, 32 if micro else 38, 16, bw, 46, prefer_num=True)
                draw.text((ix, cur_y), dn_s, font=f_dn, fill=hex_to_rgba(theme.quota_high))
                cur_y += int(_text_height(draw, dn_s, f_dn)) + 14
            if show_up and style != "minimal":
                f_up = _fit_font(draw, up_s, theme, 24 if micro else 28, 14, bw, 36, prefer_num=True)
                draw.text((ix, cur_y), up_s, font=f_up, fill=hex_to_rgba(theme.accent_primary))
    elif mtype == "system_uptime":
        up_h = int((tel.get("uptime_s") or 0) // 3600)
        tag = f"{tel.get('proc_count', 0)} proc" if opts.get("show_procs", True) else ""
        render_metric_widget("运行", f"{up_h}h", None, theme.ink_primary, tag)
    elif mtype == "process_top":
        top_cy = draw_hdr("Top 进程")
        txt = str(tel.get("top_proc") or "—")
        f_p = _fit_font(draw, txt, theme, 22, 14, bw, 36, prefer_num=False)
        draw.text((ix, top_cy + 10), _truncate_text(draw, txt, f_p, bw), font=f_p, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "git_workspace":
        br = tel.get("git_branch") or "main"
        dirty = int(tel.get("git_dirty") or 0)
        sub = (f"{dirty} dirty" if dirty else "clean") if opts.get("show_dirty", True) else ""
        render_metric_widget("Git", br, None, theme.accent_primary, sub_text=sub)
    elif mtype in ("quota_5h", "quota_7d"):
        # Pure remaining percentage widget ONLY (zero steps mixed in; bar/ring/sparkline/minimal all work!)
        is_5h = mtype == "quota_5h"
        prov_filter = str(opts.get("provider") or mod.get("provider") or "auto").lower()
        target_ag = snap.current_agent
        if prov_filter != "auto":
            matched = next((a for a in snap.agents if a.provider == prov_filter), None)
            if matched is not None:
                target_ag = matched
            else:
                from ..collectors.custom_store import CustomStore
                from ..quota_engine import resolve_agent_quota
                from ..agent_registry import resolve_agent_spec

                sp = resolve_agent_spec(prov_filter)
                q_direct = resolve_agent_quota(sp.provider, CustomStore(), now=snap.now_ts)
                target_ag = AgentState(agent_id=sp.provider, provider=sp.provider, display_name=sp.display_name, quota=q_direct)

        default_t = "5小时额度" if is_5h else "本周额度"
        show_ag_tag = bool(opts.get("show_agent_tag", True))
        show_rst = bool(opts.get("show_reset_time", True))
        manual_raw = str(opts.get("manual_pct") if opts.get("manual_pct") is not None else mod.get("manual_pct") or "").strip()
        manual_pct: Optional[float] = None
        if manual_raw != "":
            try:
                manual_pct = max(0.0, min(100.0, float(manual_raw)))
            except ValueError:
                manual_pct = None

        tag_nm = (target_ag.display_name if target_ag else "") if show_ag_tag else ""
        if manual_pct is not None:
            col = _quota_color(manual_pct, theme)
            render_metric_widget(default_t, f"{round(manual_pct)}%", manual_pct, col, tag_nm, sub_text="手动校准" if show_rst else "")
            return

        if target_ag is None:
            render_metric_widget(default_t, "100%", 100.0, theme.quota_high, tag_nm)
            return

        q = target_ag.quota
        win = q.five_hour if is_5h else q.weekly
        rem = win.resolved_remaining() if win is not None else 100.0
        if rem is None:
            rem = 100.0
        col = _quota_color(rem, theme)
        pct_s = f"{round(rem)}%"
        rst_s = (win.resolved_reset_text(snap.now_ts) if win is not None else "满额") if show_rst else ""
        render_metric_widget(default_t, pct_s, rem, col, tag_nm, sub_text=rst_s)
    elif mtype == "quota_summary":
        top_cy = draw_hdr("额度总览")
        f_sub = _load_font("cjk_reg", 15 if micro else 17)
        lines = []
        for a in snap.agents[:3]:
            rem_5 = a.quota.five_hour.resolved_remaining() if a.quota.five_hour else None
            lines.append(f"{a.display_name}: {round(rem_5)}%" if rem_5 is not None else f"{a.display_name}: —")
        if not lines:
            lines = ["—"]
        for i_l, ln in enumerate(lines):
            if top_cy + i_l * 26 + 22 <= y + h - pad:
                draw.text((ix, top_cy + i_l * 26), _truncate_text(draw, ln, f_sub, bw), font=f_sub, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "pomodoro_timer":
        mins = max(1, int(opts.get("minutes") or prefs.get("pomodoro_min") or 25))
        rem = (mins * 60) - (int(snap.now_ts) % (mins * 60))
        pct = (rem / (mins * 60.0)) * 100.0
        render_metric_widget("番茄钟", f"{rem // 60:02d}:{rem % 60:02d}", pct, theme.accent_primary)
    elif mtype == "countdown_target":
        title = str(opts.get("target_name") or prefs.get("countdown_title") or "目标") if opts.get("show_target_name", True) else ""
        target_s = str(opts.get("target_date") or prefs.get("countdown_date") or "2026-12-31")
        try:
            days = max(0, (datetime.strptime(target_s, "%Y-%m-%d").date() - datetime.now().date()).days)
        except Exception:
            days = 0
        render_metric_widget("倒计时", f"{days}d", None, theme.accent_primary, title)
    elif mtype == "world_clock":
        city = str(opts.get("city") or prefs.get("world_city") or "Tokyo") if opts.get("show_city", True) else ""
        try:
            off = int(opts.get("tz_offset") if opts.get("tz_offset") not in (None, "") else (prefs.get("world_tz_offset") or 9))
        except Exception:
            off = 9
        wt = datetime.fromtimestamp(snap.now_ts, tz=timezone.utc) + timedelta(hours=off)
        render_metric_widget("世界钟", wt.strftime("%H:%M"), None, theme.ink_primary, city)
    elif mtype == "todo_focus":
        top_cy = draw_hdr("待办")
        f_sub = _load_font("cjk_reg", 15 if micro else 17)
        for i_t, it in enumerate((prefs.get("todo_items") or ["—"])[:3]):
            if top_cy + i_t * 26 + 20 <= y + h - pad:
                draw.text((ix, top_cy + i_t * 26), _truncate_text(draw, f"• {it}", f_sub, bw), font=f_sub, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "ambient_visualizer":
        top_cy = draw_hdr("律动")
        bars = max(6, min(14, bw // 18))
        bar_w = max(6, (bw - (bars - 1) * 5) // bars)
        cpu = float(tel.get("cpu_pct") or 18.0)
        avail_bh = max(20, y + h - pad - top_cy - 6)
        for bi in range(bars):
            amp = 0.25 + 0.70 * abs(math.sin(snap.now_ts * 3.0 + bi * 0.55)) * min(1.0, 0.35 + cpu / 100.0)
            bh = int(avail_bh * amp)
            bx = ix + bi * (bar_w + 5)
            by = y + h - pad - bh
            draw.rounded_rectangle([bx, by, bx + bar_w, y + h - pad], radius=bar_w // 2, fill=hex_to_rgba(theme.accent_primary, 205))
    else:
        lbl_map = {"media_now_playing": "媒体", "daily_quote": "短句", "custom_text": "便签", "webhook_feed": "Webhook", "stock_crypto": "行情"}
        top_cy = draw_hdr(lbl_map.get(mtype, mtype))
        custom_v = str(opts.get("text") or "").strip()
        txt_map = {
            "media_now_playing": "Audio Ready",
            "daily_quote": custom_v or "Less, but better.",
            "custom_text": custom_v or str(prefs.get("custom_note") or "Trofeo 9.16"),
            "webhook_feed": (snap.current_agent.important_prompt if snap.current_agent else "—"),
            "stock_crypto": custom_v or str(prefs.get("stock_symbol") or "NVDA / BTC"),
        }
        f_sub = _load_font("cjk_reg", 16 if micro else 18)
        lh = _font_lh(f_sub, 1.42, floor=22)
        for i_l, ln in enumerate(_wrap_lines(draw, txt_map.get(mtype, ""), f_sub, bw)[:4]):
            if top_cy + i_l * lh + lh <= y + h - pad + 4:
                draw.text((ix, top_cy + i_l * lh), ln, font=f_sub, fill=hex_to_rgba(theme.ink_primary))
