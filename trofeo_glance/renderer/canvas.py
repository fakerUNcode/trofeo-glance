"""1920x462 Cross-platform Company-Design-Language Frosted Glass Renderer & Widget Thumbnailer."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import math
import os
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..agent_registry import resolve_agent_spec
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

WIDTH = 1920
HEIGHT = 462

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_KINOKU_NO_START = set("，。、！？；：）)】」』.,!?;:)]}")

# Cross-platform font search lists (Windows + macOS + Linux fallback)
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


@lru_cache(maxsize=128)
def _load_font(kind: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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


def _has_cjk(text: str) -> bool:
    return any(ord(ch) > 127 for ch in (text or ""))


def _theme_num_font(theme: DesignTheme, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if theme.font_style == "editorial_serif":
        return _load_font("serif_bold", size)
    if theme.font_style == "mono_tech":
        return _load_font("mono", size)
    return _load_font("latin_bold", size)


def _theme_text_font(theme: DesignTheme, text: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Pick theme-styled font that is guaranteed to contain glyphs for `text` (zero □ boxes!)."""
    if _has_cjk(text):
        if theme.font_style == "editorial_serif":
            return _load_font("serif_cjk", size)
        return _load_font("cjk_bold", size)
    if theme.font_style == "editorial_serif":
        return _load_font("serif_bold", size)
    if theme.font_style == "mono_tech":
        return _load_font("mono", size)
    return _load_font("cjk_bold", size)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> float:
    if not text:
        return 0.0
    box = draw.textbbox((0, 0), text, font=font)
    return float(box[2] - box[0])


def _truncate_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: float
) -> str:
    if not text or _text_width(draw, text, font) <= max_w:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_width(draw, text[:mid] + ell, font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


def _wrap_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_w: float,
) -> list[str]:
    clean = " ".join((text or "").split())
    if not clean:
        return []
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
        segs = 14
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


@lru_cache(maxsize=64)
def _build_ambient_backdrop(theme_id: str, blur_r: int) -> tuple[Image.Image, Image.Image]:
    """Build company-distinct ambient canvas & frosted blur layer."""
    theme = get_design_theme(theme_id)
    base = Image.new("RGBA", (WIDTH, HEIGHT), hex_to_rgba(theme.bg))
    pat = theme.bg_pattern

    if pat == "google_aurora":
        # Google 4-color aurora soft washes
        blobs = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        bd = ImageDraw.Draw(blobs)
        bd.ellipse([-120, -160, 620, 440], fill=hex_to_rgba("#4285F4", 95))
        bd.ellipse([480, -120, 1220, 480], fill=hex_to_rgba("#EA4335", 52))
        bd.ellipse([960, -80, 1660, 500], fill=hex_to_rgba("#FBBC04", 62))
        bd.ellipse([1360, -40, 2060, 520], fill=hex_to_rgba("#34A853", 68))
        blobs = blobs.filter(ImageFilter.GaussianBlur(radius=85))
        base = Image.alpha_composite(base, blobs)

    elif pat == "stripe_mesh":
        # Slanted bold iridescent Stripe mesh ribbon sweeping across canvas
        mesh = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        md = ImageDraw.Draw(mesh)
        md.polygon([(0, 260), (WIDTH, 40), (WIDTH, 240), (0, 440)], fill=hex_to_rgba("#635BFF", 110))
        md.polygon([(200, 320), (WIDTH, 110), (WIDTH, 320), (200, 462)], fill=hex_to_rgba("#00D4FF", 90))
        md.polygon([(900, 40), (WIDTH, 0), (WIDTH, 160), (900, 200)], fill=hex_to_rgba("#FF7A59", 75))
        mesh = mesh.filter(ImageFilter.GaussianBlur(radius=65))
        base = Image.alpha_composite(base, mesh)

    elif pat == "figma_canvas":
        # Crisp Figma studio dot-grid
        d = ImageDraw.Draw(base)
        dot_c = hex_to_rgba("#BDBDBD", 190)
        for gy in range(12, HEIGHT, 24):
            for gx in range(12, WIDTH, 24):
                d.rectangle([gx, gy, gx + 1, gy + 1], fill=dot_c)

    elif pat == "grid":
        # Vercel / OpenAI / Supabase architectural grid
        d = ImageDraw.Draw(base)
        gc = hex_to_rgba(theme.divider, 140 if not theme.is_dark else 160)
        for gx in range(0, WIDTH, 48):
            d.line([(gx, 0), (gx, HEIGHT)], fill=gc, width=1)
        for gy in range(0, HEIGHT, 48):
            d.line([(0, gy), (WIDTH, gy)], fill=gc, width=1)

    elif pat == "dots":
        # Linear / Notion precision dot matrix
        d = ImageDraw.Draw(base)
        dc = hex_to_rgba(theme.ink_muted, 85 if theme.is_dark else 75)
        for gy in range(14, HEIGHT, 22):
            for gx in range(14, WIDTH, 22):
                d.ellipse([gx, gy, gx + 2, gy + 2], fill=dc)

    elif pat == "paper_rules":
        # Claude / Anthropic warm book paper with subtle editorial ruled lines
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
        # Soft luminous ambient blobs (Cement Frost / Apple / Radial Glow)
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


@lru_cache(maxsize=64)
def _rounded_mask(w: int, h: int, r: int) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=r, fill=255)
    return m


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
) -> None:
    r = theme.radius
    draw = ImageDraw.Draw(canvas)
    shadow_a = 38 if not theme.is_dark else 95
    if theme.chrome_style not in ("figma_handles", "vercel_crosshair"):
        draw.rounded_rectangle(
            [x + 2, y + 5, x + w + 2, y + h + 5],
            radius=r,
            fill=(140, 148, 160, shadow_a) if not theme.is_dark else (0, 0, 0, shadow_a),
        )

    eff_op = theme.frost_override if theme.frost_override is not None else frost_opacity
    patch = blurred_bg.crop((x, y, x + w, y + h)).convert("RGBA")
    alpha_int = int(round(max(0.35, min(0.96, eff_op)) * 255))
    fill_c = tint_hex or theme.card
    overlay = Image.new("RGBA", (w, h), hex_to_rgba(fill_c, alpha_int))
    glass = Image.alpha_composite(patch, overlay)

    mask = _rounded_mask(w, h, r)
    canvas.paste(glass, (x, y), mask)

    bd_col = border_hex or theme.border
    bd_alpha = 225 if not theme.is_dark else 165
    draw.rounded_rectangle(
        [x, y, x + w - 1, y + h - 1],
        radius=r,
        outline=hex_to_rgba(bd_col, bd_alpha),
        width=border_w,
    )

    # Apply iconic company design-language ornaments
    cs = theme.chrome_style
    if cs == "google_4bar":
        cols = ("#4285F4", "#EA4335", "#FBBC04", "#34A853")
        seg_pad = 24 if not is_hero else 32
        seg_w = max(8, (w - seg_pad * 2 - 18) // 4)
        for i, gc in enumerate(cols):
            sx = x + seg_pad + i * (seg_w + 6)
            draw.rounded_rectangle([sx, y + 6, sx + seg_w, y + 11], radius=3, fill=hex_to_rgba(gc))

    elif cs == "claude_spine":
        # Warm Terracotta book spine bookmark on left edge
        draw.rounded_rectangle([x + 6, y + 14, x + 12, y + h - 14], radius=3, fill=hex_to_rgba(theme.accent_primary))

    elif cs == "figma_handles" and is_hero:
        # Figma #0D99FF selection outline + 4 white square corner handles + blue dimension pill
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
        # Crisp '+' registration crosshairs at top-left & top-right corners
        ch = hex_to_rgba(theme.ink_muted, 180)
        for cx, cy in [(x, y), (x + w - 1, y)]:
            draw.line([(cx - 6, cy), (cx + 6, cy)], fill=ch, width=1)
            draw.line([(cx, cy - 6), (cx, cy + 6)], fill=ch, width=1)

    elif cs == "linear_beam" and is_hero:
        # Luminous specular 1px top highlight beam
        draw.line([(x + 28, y + 1), (x + w - 28, y + 1)], fill=hex_to_rgba(theme.accent_primary, 210), width=2)

    elif cs == "terminal_cyber":
        draw.line([(x + 14, y + 1), (x + 110, y + 1)], fill=hex_to_rgba(theme.accent_primary, 240), width=3)


def _quota_color(pct: Optional[float], theme: DesignTheme) -> str:
    if pct is None:
        return theme.ink_muted
    if pct >= 50.0:
        return theme.quota_high
    if pct >= 20.0:
        return theme.quota_mid
    return theme.quota_low


def _default_layout() -> list[dict[str, Any]]:
    return [
        {"id": "col_left", "weight": 0.22, "modules": [{"type": "clock_date"}, {"type": "weather_gps"}]},
        {"id": "col_center", "weight": 0.54, "modules": [{"type": "agent_stage"}]},
        {"id": "col_right", "weight": 0.24, "modules": [{"type": "agent_board"}]},
    ]


def render_frame(
    snapshot: DisplaySnapshot,
    theme_name: str = "cement_frost",
    *,
    layout: Optional[list[dict[str, Any]]] = None,
    frost_blur: int = 12,
    frost_opacity: float = 0.74,
    pet_engine: Optional[PetEngine] = None,
    pet_id: str = "default_futaba",
    pet_position: str = "agent_br",
    pet_scale: float = 1.0,
    telemetry: Optional[dict[str, Any]] = None,
    widget_prefs: Optional[dict[str, Any]] = None,
) -> Image.Image:
    """Render the full 1920x462 frosted-glass dashboard with distinct company design language."""
    theme = get_design_theme(theme_name)
    base, blurred = _build_ambient_backdrop(theme.theme_id, frost_blur)
    canvas = base.copy()

    cols = layout if (isinstance(layout, list) and len(layout) >= 1) else _default_layout()
    total_w = sum(max(0.08, float(c.get("weight") or 0.25)) for c in cols)
    pad_x = 18
    pad_y = 16
    gutter = 16
    avail_w = WIDTH - pad_x * 2 - gutter * (len(cols) - 1)
    avail_h = HEIGHT - pad_y * 2

    ctx = {
        "snapshot": snapshot,
        "theme": theme,
        "blurred": blurred,
        "frost_opacity": frost_opacity,
        "pet_engine": pet_engine,
        "pet_id": pet_id,
        "pet_position": pet_position,
        "pet_scale": pet_scale,
        "telemetry": telemetry or {},
        "widget_prefs": widget_prefs or {},
    }

    cur_x = pad_x
    for idx_c, col in enumerate(cols):
        w_ratio = max(0.08, float(col.get("weight") or 0.25)) / total_w
        cw = (WIDTH - pad_x - cur_x) if idx_c == len(cols) - 1 else int(round(avail_w * w_ratio))
        mods = col.get("modules") or [{"type": "custom_text"}]
        n_m = len(mods)
        v_gap = 14
        mod_avail_h = avail_h - v_gap * (n_m - 1)
        cur_y = pad_y
        for idx_m, mod in enumerate(mods):
            mh = (pad_y + avail_h - cur_y) if idx_m == n_m - 1 else mod_avail_h // n_m
            _render_module(canvas, cur_x, cur_y, cw, mh, mod, ctx)
            cur_y += mh + v_gap
        cur_x += cw + gutter

    return canvas.convert("RGB")


def render_widget_thumbnail(
    widget_type: str,
    theme_name: str = "cement_frost",
    pet_engine: Optional[PetEngine] = None,
    telemetry: Optional[dict[str, Any]] = None,
) -> Image.Image:
    """Render a crisp 320x160 live preview card for any widget in the Studio picker."""
    from .theme import hex_to_rgba as _rgba
    from ..models import AgentQuota, QuotaWindow, WeatherInfo

    theme = get_design_theme(theme_name)
    now = 1797050000.0
    demo_agent = AgentState(
        agent_id="thumb-codex",
        provider="codex",
        display_name="Codex",
        status=AgentStatus.WORKING,
        task_title="api-gateway",
        important_prompt="正在生成路由单元测试…",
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
    # Use a compact 420x210 crop scaled nicely so typography looks sharp in 320x160
    W_T, H_T = 420, 210
    card = Image.new("RGBA", (W_T, H_T), _rgba(theme.bg))
    patch_bg = base.crop((0, 0, W_T, H_T))
    patch_blur = blurred.crop((0, 0, W_T, H_T))
    card.paste(patch_bg, (0, 0))
    ctx = {
        "snapshot": snap,
        "theme": theme,
        "blurred": patch_blur,
        "frost_opacity": 0.78,
        "pet_engine": pet_engine,
        "pet_id": "default_futaba",
        "pet_position": "dedicated" if widget_type == "pet_companion" else "hidden",
        "pet_scale": 1.0,
        "telemetry": telemetry or {"cpu_pct": 24, "cpu_freq_ghz": 3.8, "mem_pct": 42, "mem_used_gb": 26.8, "mem_total_gb": 64.0, "disk_pct": 54, "disk_free_gb": 420, "net_up_kbps": 180, "net_down_kbps": 2400, "battery_pct": 88, "battery_plugged": True, "uptime_s": 36000, "proc_count": 185, "top_proc": "Antigravity (12%)", "git_branch": "main", "git_dirty": 2, "gpu_util": 35, "gpu_temp": 52, "gpu_mem_pct": 28, "gpu_name": "RTX GPU"},
        "widget_prefs": {"pomodoro_min": 25, "countdown_title": "Release", "countdown_date": "2026-12-31", "world_city": "Tokyo", "world_tz_offset": 9, "todo_items": ["重构双屏状态", "发布 Release"], "custom_note": "Stay focused.", "stock_symbol": "NVDA +2.4%"},
    }
    _render_module(card, 10, 10, W_T - 20, H_T - 20, {"type": widget_type}, ctx)
    return card.convert("RGB").resize((320, 160), Image.Resampling.LANCZOS)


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
    if ctx["pet_position"] != target_slot or ctx["pet_engine"] is None:
        return
    snap: DisplaySnapshot = ctx["snapshot"]
    target_h = max(48, min(int(h * 0.42 * ctx["pet_scale"]), 165))
    pet_img = ctx["pet_engine"].get_frame(ctx["pet_id"], status, snap.now_ts, target_h)
    if pet_img is None:
        return
    px = x + w - pet_img.width - 16
    py = y + h - pet_img.height - 10
    canvas.alpha_composite(pet_img, (max(x + 4, px), max(y + 4, py)))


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

    if mtype == "clock_date":
        _draw_clock_date(canvas, x, y, w, h, snap, theme, ctx)
    elif mtype == "weather_gps":
        _draw_weather_gps(canvas, x, y, w, h, snap, theme, ctx)
    elif mtype == "agent_stage":
        _draw_agent_stage(canvas, x, y, w, h, snap, theme, ctx)
    elif mtype == "agent_board":
        _draw_agent_board(canvas, x, y, w, h, snap, theme, ctx)
    elif mtype == "pet_companion":
        _draw_pet_companion(canvas, x, y, w, h, snap, theme, ctx)
    else:
        _draw_info_widget(canvas, x, y, w, h, mtype, mod, snap, theme, ctx)


def _draw_clock_date(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)

    dt = datetime.fromtimestamp(snap.now_ts)
    hm = dt.strftime("%H:%M")
    sec = dt.strftime(":%S")
    date_str = f"{dt.month}月{dt.day}日 · {_WEEKDAYS_ZH[dt.weekday()]}"

    compact = h < 240
    ix = x + 28
    f_time = _theme_num_font(theme, 74 if compact else 92)
    f_sec = _load_font("mono", 24 if compact else 28)
    f_date = _theme_text_font(theme, date_str, 21 if compact else 24)

    top_y = y + (22 if compact else 40)
    draw.text((ix, top_y), hm, font=f_time, fill=hex_to_rgba(theme.ink_primary))
    hm_w = _text_width(draw, hm, f_time)
    draw.text((ix + hm_w + 8, top_y + (36 if compact else 48)), sec, font=f_sec, fill=hex_to_rgba(theme.accent_primary))
    draw.text((ix, top_y + (96 if compact else 118)), date_str, font=f_date, fill=hex_to_rgba(theme.ink_secondary))

    if not compact:
        f_tiny = _load_font("cjk_reg", 16)
        dot_col = theme.quota_high if snap.usb_connected else theme.ink_muted
        draw.ellipse([ix, y + h - 32, ix + 8, y + h - 24], fill=hex_to_rgba(dot_col))
        draw.text((ix + 15, y + h - 38), "USB" if snap.usb_connected else "HTTP", font=f_tiny, fill=hex_to_rgba(theme.ink_muted))

    st = snap.current_agent.status if snap.current_agent else AgentStatus.IDLE
    _paste_pet_if_targeted(canvas, "clock_br", x, y, w, h, st, ctx)


def _draw_weather_gps(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)

    wx = snap.weather
    compact = h < 240
    ix = x + 24

    icon_sz = 66 if compact else 80
    w_icon = render_weather_icon(wx.icon_key, icon_sz, is_dark=theme.is_dark)
    canvas.alpha_composite(w_icon, (ix, y + (24 if compact else 54)))

    temp_str = f"{round(wx.temp_c)}°" if wx.temp_c is not None else "--°"
    f_temp = _theme_num_font(theme, 52 if compact else 62)
    f_cond = _load_font("cjk_bold", 23 if compact else 25)
    f_meta = _load_font("cjk_reg", 19 if compact else 21)

    tx = ix + icon_sz + 14
    ty = y + (24 if compact else 56)
    draw.text((tx, ty), temp_str, font=f_temp, fill=hex_to_rgba(theme.ink_primary))
    tw = _text_width(draw, temp_str, f_temp)
    cond = _truncate_text(draw, wx.condition_zh or "多云", f_cond, (x + w - 20) - (tx + tw + 10))
    draw.text((tx + tw + 10, ty + (18 if compact else 22)), cond, font=f_cond, fill=hex_to_rgba(theme.ink_secondary))

    pin_y = y + (h - 52 if compact else 184)
    pin = render_gps_pin_icon(20, theme.accent_primary if wx.location_source == "gps" else theme.ink_muted)
    canvas.alpha_composite(pin, (ix + 4, pin_y + 3))

    range_part = ""
    if wx.temp_min_c is not None and wx.temp_max_c is not None:
        range_part = f"  {round(wx.temp_min_c)}° / {round(wx.temp_max_c)}°"
    city_line = _truncate_text(draw, f"{wx.city}{range_part}", f_meta, w - 64)
    draw.text((ix + 30, pin_y), city_line, font=f_meta, fill=hex_to_rgba(theme.ink_secondary))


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

    if not agents:
        st = theme.status_style(AgentStatus.IDLE)
        _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"], is_hero=True)
        draw = ImageDraw.Draw(canvas)
        f_phrase = _theme_num_font(theme, 66)
        glyph = render_status_glyph(AgentStatus.IDLE, 50, st.accent)
        canvas.alpha_composite(glyph, (x + 36, y + (h - 50) // 2))
        draw.text((x + 102, y + (h - 74) // 2), "all quiet.", font=f_phrase, fill=hex_to_rgba(st.accent))
        _paste_pet_if_targeted(canvas, "agent_br", x, y, w, h, AgentStatus.IDLE, ctx)
        return

    if len(agents) == 1:
        _draw_single_agent_card(canvas, x, y, w, h, agents[0], snap, theme, ctx)
        _paste_pet_if_targeted(canvas, "agent_br", x, y, w, h, agents[0].status, ctx)
        return

    n = len(agents)
    pair_start = (snap.active_index % n) if n > 2 else 0
    left_ag = agents[pair_start]
    right_ag = agents[(pair_start + 1) % n]

    split_gap = 12
    half_w = (w - split_gap) // 2
    show_rail = n > 2
    pane_h = h - (36 if show_rail else 0)

    _draw_split_agent_pane(canvas, x, y, half_w, pane_h, left_ag, snap, theme, ctx, reserve_pet=False, is_hero=True)
    _draw_split_agent_pane(canvas, x + half_w + split_gap, y, w - half_w - split_gap, pane_h, right_ag, snap, theme, ctx, reserve_pet=(ctx["pet_position"] == "agent_br"), is_hero=False)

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
) -> None:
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

    ix = x + 32
    right_edge = x + w - 32
    compact = w < 480 or h < 230

    badge_sz = 44 if compact else 58
    badge = render_agent_icon(agent.provider, badge_sz, is_dark_surface=theme.is_dark)
    canvas.alpha_composite(badge, (ix, y + (18 if compact else 26)))

    f_name = _load_font("cjk_bold", 22 if compact else 30)
    f_proj = _load_font("cjk_bold", 16 if compact else 20)
    f_elapsed = _load_font("mono", 16 if compact else 22)

    proj_title = agent.workspace or agent.task_title or agent.display_name
    nx = ix + badge_sz + 14
    draw.text((nx, y + (16 if compact else 22)), agent.display_name, font=f_name, fill=hex_to_rgba(theme.ink_primary))

    if not compact:
        proj_txt = _truncate_text(draw, proj_title, f_proj, w - 300)
        pw = _text_width(draw, proj_txt, f_proj)
        pill_bg = blend_hex(spec.brand_color, theme.card, 0.14)
        pill_fg = spec.brand_color if theme.is_dark else blend_hex(spec.brand_color, "#111827", 0.72)
        draw.rounded_rectangle([nx, y + 62, int(nx + pw + 20), y + 92], radius=min(12, theme.radius), fill=hex_to_rgba(pill_bg))
        draw.text((nx + 10, y + 65), proj_txt, font=f_proj, fill=hex_to_rgba(pill_fg))

    elapsed_txt = format_elapsed(agent.elapsed_s) if agent.elapsed_s > 0 else "just now"
    ew = _text_width(draw, elapsed_txt, f_elapsed)
    draw.text((right_edge - ew, y + (22 if compact else 36)), elapsed_txt, font=f_elapsed, fill=hex_to_rgba(theme.ink_secondary))

    hero_y = y + (78 if compact else 112)
    phase = (snap.now_ts * 2.2) % (2 * math.pi)
    g_sz = 36 if compact else 54
    glyph = render_status_glyph(agent.status, g_sz, st.accent, phase_rad=phase)
    canvas.alpha_composite(glyph, (ix, hero_y + 8))

    f_phrase = _theme_num_font(theme, 38 if compact else 60)
    phrase = agent.status.glance_phrase
    draw.text((ix + g_sz + 14, hero_y - 2), phrase, font=f_phrase, fill=hex_to_rgba(st.accent))
    phr_w = _text_width(draw, phrase, f_phrase)

    f_zh = _load_font("cjk_bold", 18 if compact else 24)
    zh_txt = agent.status.zh_label
    zw = _text_width(draw, zh_txt, f_zh)
    px0 = int(ix + g_sz + 14 + phr_w + 18)
    if px0 + zw + 28 <= right_edge:
        draw.rounded_rectangle([px0, hero_y + (8 if compact else 14), int(px0 + zw + 28), hero_y + (40 if compact else 58)], radius=min(22, theme.radius), fill=hex_to_rgba(st.pill_bg))
        draw.text((px0 + 14, hero_y + (12 if compact else 20)), zh_txt, font=f_zh, fill=hex_to_rgba(st.pill_fg))

    if compact:
        return

    pet_reserve = 138 if ctx["pet_position"] == "agent_br" else 0
    max_text_w = w - 64 - pet_reserve
    f_task = _theme_text_font(theme, agent.task_title or proj_title, 25)
    f_prompt = _load_font("cjk_reg", 23)
    task_txt = _truncate_text(draw, agent.task_title or proj_title, f_task, max_text_w)
    draw.text((ix, y + 198), task_txt, font=f_task, fill=hex_to_rgba(theme.ink_primary))

    wrapped = _wrap_lines(draw, agent.important_prompt or "", f_prompt, max_text_w)
    if len(wrapped) > 2:
        pages = [wrapped[i : i + 2] for i in range(0, len(wrapped), 2)]
        shown = pages[int(snap.now_ts // 5) % len(pages)]
    else:
        shown = wrapped[:2]
    for idx_l, ln in enumerate(shown):
        draw.text((ix, y + 242 + idx_l * 35), ln, font=f_prompt, fill=hex_to_rgba(st.prompt_fg))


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
    reserve_pet: bool = False,
    is_hero: bool = False,
) -> None:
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

    ix = x + 22
    right_edge = x + w - 22
    badge = render_agent_icon(agent.provider, 48, is_dark_surface=theme.is_dark)
    canvas.alpha_composite(badge, (ix, y + 22))

    proj_name = agent.workspace or agent.task_title or agent.display_name
    f_proj = _theme_text_font(theme, proj_name, 24)
    f_sub = _load_font("cjk_reg", 17)
    proj_txt = _truncate_text(draw, proj_name, f_proj, w - 98)
    draw.text((ix + 60, y + 20), proj_txt, font=f_proj, fill=hex_to_rgba(theme.ink_primary))

    elapsed_txt = format_elapsed(agent.elapsed_s) if agent.elapsed_s > 0 else "just now"
    sub_txt = _truncate_text(draw, f"{agent.display_name} · {elapsed_txt}", f_sub, w - 98)
    draw.text((ix + 60, y + 52), sub_txt, font=f_sub, fill=hex_to_rgba(theme.ink_muted))

    hero_y = y + 96
    phase = (snap.now_ts * 2.2) % (2 * math.pi)
    narrow = w < 440
    glyph = render_status_glyph(agent.status, 34 if narrow else 38, st.accent, phase_rad=phase)
    canvas.alpha_composite(glyph, (ix, hero_y + 8))

    f_phrase = _theme_num_font(theme, 34 if narrow else 40)
    phrase = agent.status.glance_phrase
    gx_off = 42 if narrow else 48
    draw.text((ix + gx_off, hero_y + (2 if narrow else 0)), phrase, font=f_phrase, fill=hex_to_rgba(st.accent))
    phr_w = _text_width(draw, phrase, f_phrase)

    f_zh = _load_font("cjk_bold", 17 if narrow else 19)
    zh_txt = agent.status.zh_label
    zw = _text_width(draw, zh_txt, f_zh)
    px0 = int(ix + gx_off + phr_w + 12)
    if px0 + zw + 22 <= right_edge:
        draw.rounded_rectangle([px0, hero_y + 10, int(px0 + zw + 22), hero_y + 42], radius=min(16, theme.radius), fill=hex_to_rgba(st.pill_bg))
        draw.text((px0 + 11, hero_y + 13), zh_txt, font=f_zh, fill=hex_to_rgba(st.pill_fg))

    f_task = _load_font("cjk_bold", 20 if narrow else 21)
    f_prompt = _load_font("cjk_reg", 18 if narrow else 19)
    max_tw = w - 44 - (98 if reserve_pet else 0)
    t_line = _truncate_text(draw, agent.task_title or proj_name, f_task, max_tw)
    draw.text((ix, y + 166), t_line, font=f_task, fill=hex_to_rgba(theme.ink_primary))

    wrapped = _wrap_lines(draw, agent.important_prompt or "", f_prompt, max_tw)
    for idx_l, ln in enumerate(wrapped[:2]):
        if idx_l == 1 and len(wrapped) > 2:
            ln = _truncate_text(draw, ln + "…", f_prompt, max_tw)
        draw.text((ix, y + 204 + idx_l * 30), ln, font=f_prompt, fill=hex_to_rgba(st.prompt_fg))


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
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)

    ix = x + 24
    right_edge = x + w - 24
    inner_w = right_edge - ix

    # Apple theme signature traffic-light dots on Board header
    title_x = ix
    if theme.chrome_style == "macos_dots":
        for di, dc in enumerate(("#FF5F57", "#FEBC2E", "#28C840")):
            dx = ix + di * 18
            draw.ellipse([dx, y + 28, dx + 11, y + 39], fill=hex_to_rgba(dc))
        title_x = ix + 62

    f_hdr = _load_font("cjk_bold", 22)
    f_pill = _load_font("cjk_bold", 17)
    draw.text((title_x, y + 22), "Board", font=f_hdr, fill=hex_to_rgba(theme.ink_primary))

    agent = snap.current_agent
    if agent is None:
        f_idle = _load_font("cjk_reg", 20)
        draw.text((ix, y + h // 2 - 12), "—", font=f_idle, fill=hex_to_rgba(theme.ink_muted))
        _paste_pet_if_targeted(canvas, "board_br", x, y, w, h, AgentStatus.IDLE, ctx)
        return

    spec = resolve_agent_spec(agent.provider)
    ag_name = _truncate_text(draw, agent.display_name, f_pill, max(80, inner_w - 130))
    nw = _text_width(draw, ag_name, f_pill)
    px0 = int(right_edge - nw - 34)
    p_bg = blend_hex(spec.brand_color, theme.card, 0.15)
    p_fg = spec.brand_color if theme.is_dark else blend_hex(spec.brand_color, "#111827", 0.72)
    draw.rounded_rectangle([px0, y + 20, right_edge, y + 50], radius=min(15, theme.radius), fill=hex_to_rgba(p_bg))
    draw.ellipse([px0 + 11, y + 31, px0 + 19, y + 39], fill=hex_to_rgba(spec.brand_color))
    draw.text((px0 + 25, y + 24), ag_name, font=f_pill, fill=hex_to_rgba(p_fg))

    compact = h < 240
    meta_y = y + 62
    meta_h = 68 if compact else 82
    draw.rounded_rectangle(
        [ix, meta_y, right_edge, meta_y + meta_h],
        radius=min(15, theme.radius),
        fill=hex_to_rgba(theme.card_elevated, 220),
        outline=hex_to_rgba(theme.divider),
        width=1,
    )
    f_lbl = _load_font("cjk_reg", 15 if compact else 16)
    raw_model = agent.model_name or agent.display_name
    raw_step = agent.current_step_label or (f"Step {agent.step_count}" if agent.step_count else "运行中")
    f_val_m = _theme_text_font(theme, raw_model, 17 if compact else 19)
    f_val_s = _theme_text_font(theme, raw_step, 17 if compact else 19)
    model_str = _truncate_text(draw, raw_model, f_val_m, inner_w - 105)
    step_str = _truncate_text(draw, raw_step, f_val_s, inner_w - 105)

    draw.text((ix + 14, meta_y + 10), "当前模型", font=f_lbl, fill=hex_to_rgba(theme.ink_muted))
    mw = _text_width(draw, model_str, f_val_m)
    draw.text((right_edge - 14 - mw, meta_y + 8), model_str, font=f_val_m, fill=hex_to_rgba(theme.ink_primary))

    draw.text((ix + 14, meta_y + (38 if compact else 46)), "工作 Step", font=f_lbl, fill=hex_to_rgba(theme.ink_muted))
    sw = _text_width(draw, step_str, f_val_s)
    draw.text((right_edge - 14 - sw, meta_y + (36 if compact else 44)), step_str, font=f_val_s, fill=hex_to_rgba(theme.status_style(agent.status).accent))

    if compact:
        return

    q = agent.quota
    q_y = meta_y + meta_h + 14
    q_avail = y + h - 18 - q_y
    box_h = (q_avail - 10) // 2

    if q.has_limit:
        f_wl = _load_font("cjk_bold", 18)
        f_pct = _theme_num_font(theme, 36)
        f_rst = _load_font("cjk_reg", 16)

        for idx_w, (fb, win) in enumerate((("5小时剩余额度", q.five_hour), ("本周剩余额度", q.weekly))):
            wy = q_y + idx_w * (box_h + 10)
            draw.rounded_rectangle(
                [ix, wy, right_edge, wy + box_h],
                radius=min(15, theme.radius),
                fill=hex_to_rgba(theme.card_elevated, 220),
                outline=hex_to_rgba(theme.divider),
                width=1,
            )
            if win is None:
                draw.text((ix + 14, wy + 16), fb, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
                draw.text((ix + 14, wy + 52), "—", font=f_rst, fill=hex_to_rgba(theme.ink_muted))
                continue
            rem = win.resolved_remaining()
            col = _quota_color(rem, theme)
            pct_s = f"{round(rem)}%" if rem is not None else "--%"
            draw.text((ix + 14, wy + 14), win.label or fb, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
            pw = _text_width(draw, pct_s, f_pct)
            draw.text((right_edge - 14 - pw, wy + 6), pct_s, font=f_pct, fill=hex_to_rgba(col))
            _draw_progress_bar(draw, ix + 14, wy + 58, inner_w - 28, 11, rem, hex_to_rgba(theme.track_bg), hex_to_rgba(col), bar_style=theme.bar_style)
            rst = _truncate_text(draw, win.resolved_reset_text(snap.now_ts), f_rst, inner_w - 105)
            draw.text((ix + 14, wy + 82), rst, font=f_rst, fill=hex_to_rgba(theme.ink_muted))
            if idx_w == 0 and q.source:
                srw = _text_width(draw, q.source, f_rst)
                draw.text((right_edge - 14 - srw, wy + 82), q.source, font=f_rst, fill=hex_to_rgba(theme.ink_muted))
    else:
        f_wl = _load_font("cjk_bold", 18)
        f_big = _theme_num_font(theme, 32)
        f_sub = _load_font("cjk_reg", 16)
        cards = [
            ("5小时实测用量", format_tokens(q.tokens_5h) if q.tokens_5h else "0", f"{q.steps_5h} 步"),
            ("本周7天实测用量", format_tokens(q.tokens_7d) if q.tokens_7d else "0", f"{q.steps_7d} 步"),
        ]
        for idx_w, (lbl, val_txt, sub_txt) in enumerate(cards):
            wy = q_y + idx_w * (box_h + 10)
            draw.rounded_rectangle(
                [ix, wy, right_edge, wy + box_h],
                radius=min(15, theme.radius),
                fill=hex_to_rgba(theme.card_elevated, 220),
                outline=hex_to_rgba(theme.divider),
                width=1,
            )
            draw.text((ix + 14, wy + 14), lbl, font=f_wl, fill=hex_to_rgba(theme.ink_secondary))
            draw.text((ix + 14, wy + 44), f"{val_txt} tok" if val_txt != "0" else "—", font=f_big, fill=hex_to_rgba(theme.accent_primary))
            draw.text((ix + 14, wy + 88), sub_txt, font=f_sub, fill=hex_to_rgba(theme.ink_muted))

    _paste_pet_if_targeted(canvas, "board_br", x, y, w, h, agent.status, ctx)


def _draw_pet_companion(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    snap: DisplaySnapshot,
    theme: DesignTheme,
    ctx: dict[str, Any],
) -> None:
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    ag = snap.current_agent
    st = ag.status if ag else AgentStatus.IDLE
    pe: Optional[PetEngine] = ctx["pet_engine"]
    if pe is not None:
        pet = pe.load_pet(ctx["pet_id"])
        target_h = max(64, int(min(w, h) * 0.68 * ctx["pet_scale"]))
        im = pe.get_frame(ctx["pet_id"], st, snap.now_ts, target_h)
        if im is not None:
            px = x + (w - im.width) // 2
            py = y + (h - im.height) // 2 - 10
            canvas.alpha_composite(im, (px, max(y + 12, py)))
        if pet:
            f_nm = _load_font("cjk_bold", 17)
            nm = _truncate_text(draw, pet.display_name, f_nm, w - 32)
            nw = _text_width(draw, nm, f_nm)
            draw.text((x + (w - nw) / 2, y + h - 34), nm, font=f_nm, fill=hex_to_rgba(theme.ink_secondary))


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
    _composite_frosted_panel(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
    draw = ImageDraw.Draw(canvas)
    tel: dict[str, Any] = ctx["telemetry"]
    prefs: dict[str, Any] = ctx["widget_prefs"]
    ix = x + 22
    rx = x + w - 22
    bw = rx - ix
    compact = h < 230

    f_title = _load_font("cjk_bold", 18)
    f_big = _theme_num_font(theme, 42 if compact else 50)
    f_sub = _load_font("cjk_reg", 17)

    def header(title: str, tag: str = "") -> None:
        draw.text((ix, y + 16), title, font=f_title, fill=hex_to_rgba(theme.ink_secondary))
        if tag:
            tw = _text_width(draw, tag, f_sub)
            draw.text((rx - tw, y + 17), tag, font=f_sub, fill=hex_to_rgba(theme.ink_muted))

    val_y = y + (50 if compact else 68)

    if mtype == "cpu_monitor":
        pct = float(tel.get("cpu_pct") or 0.0)
        header("CPU", f"{tel.get('cpu_freq_ghz', 0)} GHz")
        draw.text((ix, val_y), f"{pct:.0f}%", font=f_big, fill=hex_to_rgba(theme.accent_primary))
        _draw_progress_bar(draw, ix, y + h - 34, bw, 11, pct, hex_to_rgba(theme.track_bg), hex_to_rgba(theme.accent_primary), bar_style=theme.bar_style)
    elif mtype == "memory_monitor":
        pct = float(tel.get("mem_pct") or 0.0)
        header("内存", f"{tel.get('mem_used_gb', 0)}/{tel.get('mem_total_gb', 0)}G")
        draw.text((ix, val_y), f"{pct:.0f}%", font=f_big, fill=hex_to_rgba(theme.quota_high if pct < 75 else theme.quota_mid))
        _draw_progress_bar(draw, ix, y + h - 34, bw, 11, pct, hex_to_rgba(theme.track_bg), hex_to_rgba(theme.quota_high if pct < 75 else theme.quota_mid), bar_style=theme.bar_style)
    elif mtype == "gpu_monitor":
        util = tel.get("gpu_util")
        header("GPU", str(tel.get("gpu_name") or ""))
        txt = f"{util:.0f}%" if util is not None else "iGPU"
        draw.text((ix, val_y), txt, font=f_big, fill=hex_to_rgba(theme.accent_primary))
        if tel.get("gpu_temp") is not None:
            draw.text((ix, y + h - 38), f"{tel['gpu_temp']:.0f}°C · {tel.get('gpu_mem_pct', 0):.0f}%", font=f_sub, fill=hex_to_rgba(theme.ink_muted))
    elif mtype == "network_speed":
        up = float(tel.get("net_up_kbps") or 0.0)
        dn = float(tel.get("net_down_kbps") or 0.0)
        header("网速")
        dn_s = f"{dn/1024:.1f} MB/s" if dn >= 1024 else f"{dn:.0f} KB/s"
        up_s = f"{up/1024:.1f} MB/s" if up >= 1024 else f"{up:.0f} KB/s"
        draw.text((ix, val_y), f"↓ {dn_s}", font=_theme_num_font(theme, 32), fill=hex_to_rgba(theme.quota_high))
        draw.text((ix, val_y + 44), f"↑ {up_s}", font=_theme_num_font(theme, 24), fill=hex_to_rgba(theme.accent_primary))
    elif mtype == "disk_usage":
        pct = float(tel.get("disk_pct") or 0.0)
        header("磁盘", f"剩 {tel.get('disk_free_gb', 0)}G")
        draw.text((ix, val_y), f"{pct:.0f}%", font=f_big, fill=hex_to_rgba(theme.ink_primary))
        _draw_progress_bar(draw, ix, y + h - 34, bw, 11, pct, hex_to_rgba(theme.track_bg), hex_to_rgba(theme.accent_primary), bar_style=theme.bar_style)
    elif mtype == "battery_power":
        bp = tel.get("battery_pct")
        plugged = tel.get("battery_plugged", True)
        header("电源", "AC" if plugged else "BAT")
        draw.text((ix, val_y), f"{bp:.0f}%" if bp is not None else "AC", font=f_big, fill=hex_to_rgba(theme.quota_high if plugged else theme.quota_mid))
    elif mtype == "system_uptime":
        up_h = int((tel.get("uptime_s") or 0) // 3600)
        header("运行", f"{tel.get('proc_count', 0)} proc")
        draw.text((ix, val_y), f"{up_h}h", font=f_big, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "process_top":
        header("Top 进程")
        draw.text((ix, val_y + 8), _truncate_text(draw, str(tel.get("top_proc") or "—"), _load_font("cjk_bold", 22), bw), font=_load_font("cjk_bold", 22), fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "git_workspace":
        br = tel.get("git_branch") or "main"
        dirty = int(tel.get("git_dirty") or 0)
        header("Git")
        draw.text((ix, val_y), br, font=_theme_num_font(theme, 32), fill=hex_to_rgba(theme.accent_primary))
        draw.text((ix, val_y + 48), f"{dirty} dirty" if dirty else "clean", font=f_sub, fill=hex_to_rgba(theme.quota_mid if dirty else theme.quota_high))
    elif mtype == "quota_summary":
        header("额度总览")
        lines = [f"{a.display_name}: {format_tokens(a.quota.tokens_5h)} tok" for a in snap.agents[:3]] or ["—"]
        for i_l, ln in enumerate(lines):
            draw.text((ix, val_y + i_l * 32), _truncate_text(draw, ln, f_sub, bw), font=f_sub, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "pomodoro_timer":
        mins = max(1, int(prefs.get("pomodoro_min") or 25))
        rem = (mins * 60) - (int(snap.now_ts) % (mins * 60))
        header("番茄钟")
        draw.text((ix, val_y), f"{rem // 60:02d}:{rem % 60:02d}", font=f_big, fill=hex_to_rgba(theme.accent_primary))
    elif mtype == "countdown_target":
        title = str(prefs.get("countdown_title") or "目标")
        target_s = str(prefs.get("countdown_date") or "2026-12-31")
        try:
            days = max(0, (datetime.strptime(target_s, "%Y-%m-%d").date() - datetime.now().date()).days)
        except Exception:
            days = 0
        header("倒计时", title)
        draw.text((ix, val_y), f"{days}d", font=f_big, fill=hex_to_rgba(theme.accent_primary))
    elif mtype == "world_clock":
        city = str(prefs.get("world_city") or "Tokyo")
        off = int(prefs.get("world_tz_offset") or 9)
        wt = datetime.fromtimestamp(snap.now_ts, tz=timezone.utc) + timedelta(hours=off)
        header("世界钟", city)
        draw.text((ix, val_y), wt.strftime("%H:%M"), font=f_big, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "todo_focus":
        items = prefs.get("todo_items") or ["—"]
        header("待办")
        for i_t, it in enumerate(items[:3]):
            draw.text((ix, val_y + i_t * 30), _truncate_text(draw, f"• {it}", f_sub, bw), font=f_sub, fill=hex_to_rgba(theme.ink_primary))
    elif mtype == "ambient_visualizer":
        header("律动")
        bars = 12
        bar_w = max(8, (bw - (bars - 1) * 6) // bars)
        cpu = float(tel.get("cpu_pct") or 18.0)
        for bi in range(bars):
            amp = 0.25 + 0.70 * abs(math.sin(snap.now_ts * 3.0 + bi * 0.55)) * min(1.0, 0.35 + cpu / 100.0)
            bh = int((h - 82) * amp)
            bx = ix + bi * (bar_w + 6)
            by = y + h - 22 - bh
            draw.rounded_rectangle([bx, by, bx + bar_w, y + h - 22], radius=bar_w // 2, fill=hex_to_rgba(theme.accent_primary, 200))
    else:
        lbl_map = {
            "media_now_playing": "媒体",
            "daily_quote": "短句",
            "custom_text": "便签",
            "webhook_feed": "Webhook",
            "stock_crypto": "行情",
        }
        header(lbl_map.get(mtype, mtype))
        txt_map = {
            "media_now_playing": "Audio Ready",
            "daily_quote": "Less, but better.",
            "custom_text": str(prefs.get("custom_note") or "Trofeo 9.16"),
            "webhook_feed": (snap.current_agent.important_prompt if snap.current_agent else "—"),
            "stock_crypto": str(prefs.get("stock_symbol") or "NVDA / BTC"),
        }
        for i_l, ln in enumerate(_wrap_lines(draw, txt_map.get(mtype, ""), f_sub, bw)[:3]):
            draw.text((ix, val_y + i_l * 30), ln, font=f_sub, fill=hex_to_rgba(theme.ink_primary))
