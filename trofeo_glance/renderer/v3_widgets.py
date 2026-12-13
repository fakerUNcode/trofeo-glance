"""v3.0 Audiovisual, Split-Flap, Transit LCD, Living Window, Web Widget, Sticker & Urgent Banner Renderers."""
from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Callable, Optional

from PIL import Image, ImageDraw

from ..backdrop_engine import render_living_window_image
from ..design_themes import DesignTheme
from ..models import AgentStatus, DisplaySnapshot
from .icons import render_agent_icon, render_status_glyph
from .theme import hex_to_rgba

_VINYL_DISC_CACHE: dict[tuple[int, tuple[int, int], int, str, bool], Image.Image] = {}

_SPECTRUM_RAINBOW = (
    "#38BDF8",
    "#60A5FA",
    "#818CF8",
    "#A855F7",
    "#EC4899",
    "#F43F5E",
    "#FB923C",
    "#FBBF24",
    "#34D399",
)


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 60:02d}:{s % 60:02d}"


def _draw_spinning_vinyl(
    canvas: Image.Image,
    cx: int,
    cy: int,
    radius: int,
    cover: Optional[Image.Image],
    angle_deg: float,
    theme: DesignTheme,
    disc_mode: bool = True,
) -> None:
    sz = max(24, radius * 2)
    if not disc_mode:
        if cover is not None:
            sq = cover.resize((sz, sz), Image.Resampling.LANCZOS).convert("RGBA")
            mask = Image.new("L", (sz, sz), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, sz - 1, sz - 1], radius=max(8, sz // 8), fill=255)
            canvas.paste(sq, (cx - radius, cy - radius), mask)
        else:
            d = ImageDraw.Draw(canvas)
            d.rounded_rectangle(
                [cx - radius, cy - radius, cx + radius, cy + radius],
                radius=max(8, sz // 8),
                fill=hex_to_rgba(theme.card_elevated, 240),
                outline=hex_to_rgba(theme.accent_primary, 180),
                width=2,
            )
        return

    cache_key = (
        id(cover) if cover is not None else 0,
        cover.size if cover is not None else (0, 0),
        radius,
        theme.accent_primary,
        disc_mode,
    )
    disc = _VINYL_DISC_CACHE.get(cache_key)
    if disc is None:
        disc = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        dd = ImageDraw.Draw(disc)
        dd.ellipse([0, 0, sz - 1, sz - 1], fill=(20, 22, 28, 255), outline=(64, 68, 78, 255), width=2)
        for ring_r in (int(radius * 0.84), int(radius * 0.72), int(radius * 0.60)):
            if ring_r > 6:
                dd.ellipse(
                    [radius - ring_r, radius - ring_r, radius + ring_r, radius + ring_r],
                    outline=(46, 50, 60, 200),
                    width=1,
                )
        lbl_r = max(10, int(radius * 0.46))
        if cover is not None:
            cov = cover.resize((lbl_r * 2, lbl_r * 2), Image.Resampling.LANCZOS).convert("RGBA")
            cmask = Image.new("L", (lbl_r * 2, lbl_r * 2), 0)
            ImageDraw.Draw(cmask).ellipse([0, 0, lbl_r * 2 - 1, lbl_r * 2 - 1], fill=255)
            disc.paste(cov, (radius - lbl_r, radius - lbl_r), cmask)
        else:
            dd.ellipse(
                [radius - lbl_r, radius - lbl_r, radius + lbl_r, radius + lbl_r],
                fill=hex_to_rgba(theme.accent_primary, 235),
            )
        sp = max(3, int(radius * 0.08))
        dd.ellipse([radius - sp, radius - sp, radius + sp, radius + sp], fill=(18, 20, 24, 255), outline=(235, 238, 245, 200))
        if len(_VINYL_DISC_CACHE) >= 16:
            _VINYL_DISC_CACHE.pop(next(iter(_VINYL_DISC_CACHE)))
        _VINYL_DISC_CACHE[cache_key] = disc

    if abs(angle_deg) > 0.1:
        disc = disc.rotate(-angle_deg, resample=Image.Resampling.BICUBIC)
    canvas.alpha_composite(disc, (cx - radius, cy - radius))


def _draw_spectrum_region(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    bars: list[float],
    peaks: list[float],
    style: str,
    rainbow: bool,
    show_peaks: bool,
    sens: float,
    now_ts: float,
    theme: DesignTheme,
) -> None:
    if w < 24 or h < 16:
        return
    draw = ImageDraw.Draw(canvas)
    raw = bars if bars else [0.0] * 32
    max_v = max(raw) if raw else 0.0
    n_bars = max(10, min(40, w // 12))
    sampled: list[float] = []
    pk_sampled: list[float] = []
    for i in range(n_bars):
        src_i = min(len(raw) - 1, int(i * len(raw) / max(1, n_bars)))
        val = min(1.0, float(raw[src_i]) * sens)
        if max_v < 0.01:
            # Soft ambient idle floor so spectrum stays visually alive without fake noise
            val = 0.06 + 0.04 * abs(math.sin(now_ts * 1.1 + i * 0.45))
        sampled.append(val)
        pk_v = min(1.0, float(peaks[src_i]) * sens) if (peaks and src_i < len(peaks)) else val
        pk_sampled.append(max(val, pk_v))

    def _bar_col(idx: int, alpha: int = 235) -> tuple[int, int, int, int]:
        if rainbow:
            hx = _SPECTRUM_RAINBOW[int(idx * len(_SPECTRUM_RAINBOW) / max(1, n_bars)) % len(_SPECTRUM_RAINBOW)]
            return hex_to_rgba(hx, alpha)
        return hex_to_rgba(theme.accent_primary, alpha)

    if style == "wave":
        pts: list[tuple[float, float]] = []
        mid_y = y + h * 0.52
        for i, v in enumerate(sampled):
            px = x + (i / max(1, n_bars - 1)) * w
            sign = 1.0 if i % 2 == 0 else -1.0
            py = mid_y + sign * v * (h * 0.44)
            pts.append((px, py))
        if len(pts) >= 2:
            draw.line(pts, fill=hex_to_rgba(theme.accent_primary, 240), width=3, joint="curve")
        return

    if style == "particles":
        step = max(6, w // n_bars)
        for i, v in enumerate(sampled):
            cx = x + i * step + step // 2
            dots = max(1, int(v * max(2, h // 10)))
            col = _bar_col(i, 230)
            for d_i in range(dots):
                cy = y + h - 4 - d_i * 8
                if cy < y + 2:
                    break
                draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=col)
        return

    gap = 4 if n_bars <= 28 else 3
    bw = max(3, (w - (n_bars - 1) * gap) // n_bars)
    total_used_w = n_bars * bw + (n_bars - 1) * gap
    ox = x + max(0, (w - total_used_w) // 2)

    if style == "mirror":
        mid_y = y + h // 2
        half_h = max(6, h // 2 - 2)
        for i, v in enumerate(sampled):
            bh = max(3, int(v * half_h))
            bx = ox + i * (bw + gap)
            col = _bar_col(i, 225)
            draw.rounded_rectangle([bx, mid_y - bh, bx + bw, mid_y + bh], radius=max(2, bw // 3), fill=col)
        return

    # Default "bars"
    for i, v in enumerate(sampled):
        bh = max(3, int(v * (h - 4)))
        bx = ox + i * (bw + gap)
        by = y + h - bh
        col = _bar_col(i, 230)
        draw.rounded_rectangle([bx, by, bx + bw, y + h], radius=max(2, bw // 3), fill=col)
        if show_peaks and max_v >= 0.02:
            py = y + h - max(4, int(pk_sampled[i] * (h - 4)))
            draw.rectangle([bx, max(y, py - 3), bx + bw, max(y + 2, py)], fill=hex_to_rgba(theme.ink_primary, 210))


def render_v3_widget(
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
    helpers: dict[str, Callable[..., Any]],
) -> bool:
    """Render any v3.0 audiovisual or extensible widget. Returns True if handled."""
    _composite = helpers["composite"]
    _load_font = helpers["load_font"]
    _fit_font = helpers["fit_font"]
    _truncate = helpers["truncate"]
    _tw = helpers["text_width"]
    _bar = helpers["progress_bar"]
    _lh = helpers.get("line_height") or (lambda f, m=1.32, fl=16: max(fl, int(round(getattr(f, "size", 16) * m))))

    opts: dict[str, Any] = mod.get("opts") or {}
    media: dict[str, Any] = ctx.get("media_state") or {}
    cover: Optional[Image.Image] = ctx.get("media_cover")
    style = str(mod.get("style") or "standard")
    pad = max(12, min(20, int(min(w, h) * 0.08)))
    ix, rx = x + pad, x + w - pad
    bw = max(20, rx - ix)

    if mtype == "media_stage":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        draw = ImageDraw.Draw(canvas)
        title = str(media.get("title") or "").strip() or "等待媒体播放"
        artist = str(media.get("artist") or "").strip() or (str(media.get("app_name") or "SMTC Ready"))
        is_play = bool(media.get("is_playing"))
        prog = float(media.get("progress") or 0.0) * 100.0
        pos_s = float(media.get("position_s") or 0.0)
        dur_s = float(media.get("duration_s") or 0.0)

        show_cov = bool(opts.get("show_cover", True)) and w >= 360 and style != "minimal"
        cov_r = max(34, min(int((h - pad * 2) * 0.44), 120)) if show_cov else 0
        if show_cov:
            if "vinyl_phase_s" in media:
                ang = (float(media["vinyl_phase_s"]) * 18.0) % 360.0
            else:
                ang = (snap.now_ts * 18.0) % 360.0 if is_play else 0.0
            _draw_spinning_vinyl(canvas, ix + cov_r + 4, y + h // 2, cov_r, cover, ang, theme, disc_mode=True)
            tx0 = ix + cov_r * 2 + 24
        else:
            tx0 = ix

        tw_avail = max(80, rx - tx0)
        f_title = _fit_font(draw, title, theme, 30 if h >= 240 else 22, 14, tw_avail - 64, 44, prefer_num=False)
        draw.text((tx0, y + pad), _truncate(draw, title, f_title, tw_avail - 58), font=f_title, fill=hex_to_rgba(theme.ink_primary))

        # Status badge
        badge_txt = "PLAY" if is_play else "PAUSE"
        f_b = _load_font("mono", 12)
        bw_pill = int(_tw(draw, badge_txt, f_b)) + 14
        draw.rounded_rectangle([rx - bw_pill, y + pad + 4, rx, y + pad + 26], radius=10, fill=hex_to_rgba(theme.accent_primary, 40), outline=hex_to_rgba(theme.accent_primary, 180))
        draw.text((rx - bw_pill + 7, y + pad + 8), badge_txt, font=f_b, fill=hex_to_rgba(theme.accent_primary))

        f_art = _load_font("cjk_reg", 17 if h >= 220 else 14)
        sub_line = f"{artist}   {_fmt_mmss(pos_s)} / {_fmt_mmss(dur_s)}" if dur_s > 0 else artist
        cur_y = y + pad + _lh(f_title, 1.25, 26) + 4
        draw.text((tx0, cur_y), _truncate(draw, sub_line, f_art, tw_avail), font=f_art, fill=hex_to_rgba(theme.ink_secondary))
        cur_y += _lh(f_art, 1.4, 22)

        if bool(opts.get("show_lyrics", True)):
            cur_l = str(media.get("lyric") or "").strip()
            next_l = str(media.get("next_lyric") or "").strip()
            if cur_l:
                f_ly = _fit_font(draw, cur_l, theme, 24 if h >= 260 else 18, 13, tw_avail, 36, prefer_num=False)
                draw.text((tx0, cur_y + 2), _truncate(draw, cur_l, f_ly, tw_avail), font=f_ly, fill=hex_to_rgba(theme.accent_primary))
                cur_y += _lh(f_ly, 1.32, 24)
                if next_l and cur_y + 24 < y + h - pad - 40:
                    f_nl = _load_font("cjk_reg", 15)
                    draw.text((tx0, cur_y), _truncate(draw, next_l, f_nl, tw_avail), font=f_nl, fill=hex_to_rgba(theme.ink_muted))
                    cur_y += _lh(f_nl, 1.35, 20)

        prog_h = 16 if bool(opts.get("show_progress", True)) else 0
        if prog_h:
            _bar(draw, tx0, y + h - pad - 8, tw_avail, 6, prog, hex_to_rgba(theme.track_bg), hex_to_rgba(theme.accent_primary), bar_style=theme.bar_style)

        spec_top = max(cur_y + 8, y + int(h * 0.58))
        spec_h = (y + h - pad - (16 if prog_h else 0)) - spec_top
        if bool(opts.get("show_spectrum", True)) and style != "minimal" and spec_h >= 24:
            _draw_spectrum_region(
                canvas, tx0, spec_top, tw_avail, spec_h,
                media.get("bars") or [], media.get("peaks") or [],
                "bars", True, True, 1.0, snap.now_ts, theme,
            )
        return True

    if mtype == "media_vinyl":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        draw = ImageDraw.Draw(canvas)
        is_play = bool(media.get("is_playing"))
        title = str(media.get("title") or "No Media")
        artist = str(media.get("artist") or "SMTC")
        disc_r = max(24, min(int(min(w, h) * 0.34), 108))
        cx = x + pad + disc_r + 6 if w >= h * 1.4 else x + w // 2
        cy = y + h // 2 if w >= h * 1.4 else y + pad + disc_r + 4
        if "vinyl_phase_s" in media:
            ang = (float(media["vinyl_phase_s"]) * 20.0) % 360.0
        else:
            ang = (snap.now_ts * 20.0) % 360.0 if is_play else 0.0
        _draw_spinning_vinyl(canvas, cx, cy, disc_r, cover, ang, theme, disc_mode=(style != "cover"))

        tx = (cx + disc_r + 18) if w >= h * 1.4 else ix
        ty = (y + pad + 12) if w >= h * 1.4 else (cy + disc_r + 12)
        tw_a = max(40, rx - tx)
        if bool(opts.get("show_title", True)) and ty + 20 < y + h:
            f_t = _fit_font(draw, title, theme, 24, 13, tw_a, 34, prefer_num=False)
            draw.text((tx, ty), _truncate(draw, title, f_t, tw_a), font=f_t, fill=hex_to_rgba(theme.ink_primary))
            ty += _lh(f_t, 1.32, 24)
        if bool(opts.get("show_artist", True)) and ty + 18 < y + h:
            f_a = _load_font("cjk_reg", 15)
            draw.text((tx, ty), _truncate(draw, artist, f_a, tw_a), font=f_a, fill=hex_to_rgba(theme.ink_secondary))
        if bool(opts.get("show_progress", True)):
            _bar(draw, tx, y + h - pad - 8, tw_a, 6, float(media.get("progress") or 0.0) * 100.0, hex_to_rgba(theme.track_bg), hex_to_rgba(theme.accent_primary), bar_style=theme.bar_style)
        return True

    if mtype == "audio_spectrum":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        draw = ImageDraw.Draw(canvas)
        top_y = y + pad
        if bool(opts.get("show_title", False)):
            f_t = _load_font("cjk_bold", 16)
            lbl = str(mod.get("label") or "音频频谱")
            draw.text((ix, top_y), lbl, font=f_t, fill=hex_to_rgba(theme.ink_secondary))
            top_y += 26
        try:
            sens = max(0.3, min(3.5, float(opts.get("sensitivity") or 1.0)))
        except Exception:
            sens = 1.0
        _draw_spectrum_region(
            canvas, ix, top_y, bw, max(20, y + h - pad - top_y),
            media.get("bars") or [], media.get("peaks") or [],
            style if style in ("bars", "mirror", "wave", "particles") else "bars",
            bool(opts.get("rainbow", True)),
            bool(opts.get("show_peaks", True)),
            sens, snap.now_ts, theme,
        )
        return True

    if mtype == "lyrics_bar":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        draw = ImageDraw.Draw(canvas)
        top_y = y + pad
        if bool(opts.get("show_title", True)):
            t_s = str(media.get("title") or "歌词同步")
            a_s = str(media.get("artist") or "")
            hdr = f"{t_s} · {a_s}" if a_s else t_s
            f_h = _load_font("cjk_reg", 15)
            draw.text((ix, top_y), _truncate(draw, hdr, f_h, bw), font=f_h, fill=hex_to_rgba(theme.ink_muted))
            top_y += _lh(f_h, 1.45, 22)
        cur_l = str(media.get("lyric") or "").strip() or (f"♪ {media.get('title')}" if media.get("title") else "等待播放带歌词曲目…")
        next_l = str(media.get("next_lyric") or "").strip()
        rem_h = max(24, y + h - pad - top_y)
        f_cur = _fit_font(draw, cur_l, theme, 32 if style == "hero_single" else 26, 14, bw, max(24, int(rem_h * 0.56)), prefer_num=False)
        cur_h = _lh(f_cur, 1.28, 26)
        cy_l = top_y + (max(0, (rem_h - cur_h) // 2) if (style == "hero_single" or not next_l) else 4)
        fit_cur = _truncate(draw, cur_l, f_cur, bw)
        draw.text((ix, cy_l), fit_cur, font=f_cur, fill=hex_to_rgba(theme.ink_primary if style == "karaoke" else theme.accent_primary))
        if style == "karaoke":
            lp = max(0.0, min(1.0, float(media.get("lyric_progress") or 0.5)))
            clip_w = max(1, int(_tw(draw, fit_cur, f_cur) * lp))
            overlay = Image.new("RGBA", (bw, cur_h + 10), (0, 0, 0, 0))
            ImageDraw.Draw(overlay).text((0, 0), fit_cur, font=f_cur, fill=hex_to_rgba(theme.accent_primary))
            canvas.alpha_composite(overlay.crop((0, 0, min(bw, clip_w), cur_h + 10)), (ix, cy_l))
        if next_l and style != "hero_single" and cy_l + cur_h + 18 < y + h - pad:
            f_nx = _load_font("cjk_reg", 16)
            draw.text((ix, cy_l + cur_h + 4), _truncate(draw, next_l, f_nx, bw), font=f_nx, fill=hex_to_rgba(theme.ink_muted))
        return True

    if mtype == "living_window":
        lw_opts = {
            "style": str(opts.get("style") or mod.get("style") or "city_window"),
            "weather_override": str(opts.get("weather_override") or "auto"),
            "time_override": str(opts.get("time_override") or "auto"),
        }
        scenic = render_living_window_image(w, h, snap.weather, snap.now_ts, lw_opts)
        mask = Image.new("L", (w, h), 0)
        rad = min(theme.radius, max(4, min(w, h) // 6))
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=rad, fill=255)
        canvas.paste(scenic, (x, y), mask)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([x, y, x + w - 1, y + h - 1], radius=rad, outline=hex_to_rgba(theme.border, 190), width=2)
        if bool(opts.get("show_badge", True)) and snap.weather:
            wx = snap.weather
            btxt = f"{wx.city} · {wx.condition_zh} {round(wx.temp_c)}°C" if wx.temp_c is not None else wx.city
            f_b = _load_font("cjk_bold", 15)
            bw_p = min(w - 24, int(_tw(draw, btxt, f_b)) + 22)
            draw.rounded_rectangle([x + 12, y + 12, x + 12 + bw_p, y + 40], radius=12, fill=(15, 20, 32, 165), outline=(255, 255, 255, 90))
            draw.text((x + 22, y + 17), _truncate(draw, btxt, f_b, bw_p - 18), font=f_b, fill=(245, 248, 255, 240))
        if bool(opts.get("show_pet", True)) and ctx.get("pet_engine") is not None and ctx.get("pet_enabled", True):
            pe = ctx["pet_engine"]
            st = snap.current_agent.status if snap.current_agent else AgentStatus.IDLE
            th = max(44, min(int(h * 0.36 * float(ctx.get("pet_scale") or 1.0)), 140))
            pim = pe.get_frame(ctx["pet_id"], st, snap.now_ts, th, smooth=bool(ctx.get("smooth_interpolation", True)))
            if pim is not None:
                canvas.alpha_composite(pim, (x + w - pim.width - 16, y + h - pim.height - 10))
        return True

    if mtype == "split_flap_board":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"], tint_hex="#15181F")
        draw = ImageDraw.Draw(canvas)
        dt = datetime.fromtimestamp(snap.now_ts)
        ag = snap.current_agent
        if style == "clock_hero":
            rows = [dt.strftime("%H:%M:%S"), dt.strftime("%Y-%m-%d  %a").upper()]
        elif style == "custom":
            txt = str(opts.get("text") or "TROFEO 9.16 · ON TIME")
            rows = [txt[:20], txt[20:40] if len(txt) > 20 else dt.strftime("%H:%M  READY")]
        else:
            wx_s = f"{round(snap.weather.temp_c)}C" if snap.weather and snap.weather.temp_c is not None else "--C"
            r1 = f"{dt.strftime('%H:%M')}  {wx_s}  {(snap.weather.city if snap.weather else 'HZ')[:8]}"
            r2 = f"{(ag.provider if ag else 'IDLE').upper():<11} {(ag.status.glance_phrase if ag else 'ALL QUIET').upper()}"
            rows = [r1, r2]

        row_h = max(36, (h - pad * 2 - 12) // max(1, len(rows)))
        for ri, row_str in enumerate(rows):
            ry = y + pad + ri * (row_h + 8)
            chars = list(row_str[:max(6, min(22, bw // 30))])
            cw = max(20, min(44, (bw - (len(chars) - 1) * 4) // max(1, len(chars))))
            f_ch = _fit_font(draw, "W", theme, max(20, int(row_h * 0.62)), 14, cw - 4, row_h - 6, prefer_num=True)
            for ci, ch in enumerate(chars):
                cx0 = ix + ci * (cw + 4)
                draw.rounded_rectangle([cx0, ry, cx0 + cw, ry + row_h], radius=5, fill=(28, 32, 40, 245), outline=(64, 70, 84, 220))
                if ch.strip():
                    tw_c = _tw(draw, ch, f_ch)
                    col_c = "#F59E0B" if (ri == 1 and ci >= 12) else "#F5F3EE"
                    draw.text((cx0 + (cw - tw_c) / 2, ry + max(2, (row_h - f_ch.size) // 2 - 2 if hasattr(f_ch, "size") else 4)), ch, font=f_ch, fill=hex_to_rgba(col_c))
                # Mechanical split-flap hinge line
                mid_y = ry + row_h // 2
                draw.line([(cx0 + 1, mid_y), (cx0 + cw - 1, mid_y)], fill=(10, 12, 16, 220), width=2)
        return True

    if mtype == "transit_line_bar":
        _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        draw = ImageDraw.Draw(canvas)
        line_pal = {"shinkansen": "#0072BC", "night_exp": "#D97706"}.get(style, "#76B82A")
        line_col = hex_to_rgba(line_pal)
        src_mode = str(opts.get("data_source") or "auto")
        ag = snap.current_agent
        stations: list[str] = []
        active_idx = 0
        line_name = "AGENT LINE"
        if src_mode == "todo" or (src_mode == "auto" and not (ag and ag.recent_steps)):
            prefs = ctx.get("widget_prefs") or {}
            stations = [str(s) for s in (prefs.get("todo_items") or ["规划目标", "编码实现", "运行测试", "部署上线"])][:5]
            line_name = "FOCUS LINE"
            active_idx = int(snap.now_ts // 15) % max(1, len(stations))
        elif src_mode == "pomodoro":
            stations = ["准备", "专注 I", "专注 II", "冲刺", "休息"]
            line_name = "POMODORO"
            active_idx = (int(snap.now_ts // 300)) % len(stations)
        else:
            if ag and ag.recent_steps:
                stations = list(ag.recent_steps[-5:])
                line_name = f"{ag.display_name.upper()} EXPRESS"
                active_idx = max(0, len(stations) - 1)
            elif ag:
                stations = [ag.task_title or "运行中", ag.status.zh_label]
                line_name = f"{ag.display_name.upper()} EXPRESS"
                active_idx = 0
            else:
                stations = ["当前无任务", "等待启动"]
                line_name = "AGENT LINE"
                active_idx = 0

        if bool(opts.get("show_title", True)):
            draw.rounded_rectangle([ix, y + pad, rx, y + pad + 32], radius=8, fill=line_col)
            f_hdr = _load_font("cjk_bold", 16)
            cur_st = stations[active_idx] if stations else "READY"
            draw.text((ix + 12, y + pad + 6), _truncate(draw, f"{line_name}  ▶  {cur_st}", f_hdr, bw - 24), font=f_hdr, fill=(255, 255, 255, 250))
            track_y = y + pad + 32 + max(36, (h - pad * 2 - 32) // 2)
        else:
            track_y = y + h // 2

        n = max(2, len(stations))
        sx0, sx1 = ix + 24, rx - 24
        draw.rounded_rectangle([sx0, track_y - 5, sx1, track_y + 5], radius=5, fill=hex_to_rgba(theme.track_bg, 220))
        prog_x = sx0 + int((active_idx / max(1, n - 1)) * (sx1 - sx0))
        draw.rounded_rectangle([sx0, track_y - 5, max(sx0 + 6, prog_x), track_y + 5], radius=5, fill=line_col)

        f_st = _load_font("cjk_reg", 14 if bw >= 420 else 12)
        for i, st_name in enumerate(stations):
            nx = sx0 + int((i / max(1, n - 1)) * (sx1 - sx0))
            r_dot = 11 if i == active_idx else 8
            fill_d = (255, 255, 255, 255) if i <= active_idx else hex_to_rgba(theme.card_elevated)
            out_d = line_col if i <= active_idx else hex_to_rgba(theme.ink_muted)
            draw.ellipse([nx - r_dot, track_y - r_dot, nx + r_dot, track_y + r_dot], fill=fill_d, outline=out_d, width=3)
            lbl = _truncate(draw, st_name, f_st, max(64, (sx1 - sx0) // n))
            lw = _tw(draw, lbl, f_st)
            ly = track_y + 18 if (i % 2 == 0 or h >= 220) else track_y - 34
            lx = max(ix, min(rx - lw, nx - lw / 2))
            draw.text((lx, ly), lbl, font=f_st, fill=hex_to_rgba(theme.ink_primary if i == active_idx else theme.ink_secondary))
        return True

    if mtype == "web_widget":
        eng = ctx.get("web_widget_engine")
        trans_bg = bool(opts.get("transparent_bg", False))
        if not trans_bg:
            _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        wid = str(mod.get("id") or f"web_{x}_{y}_{w}_{h}")
        spec = {
            "mode": str(opts.get("mode") or "template"),
            "template": str(opts.get("template") or "neon_clock"),
            "url": str(opts.get("url") or ""),
            "html": str(opts.get("html") or ""),
            "transparent_bg": trans_bg,
            "refresh_ms": opts.get("refresh_ms") or 500,
        }
        state_payload = {
            "now_ts": snap.now_ts,
            "weather": snap.weather.to_dict() if snap.weather else {},
            "telemetry": ctx.get("telemetry") or {},
            "media": {k: v for k, v in media.items() if k not in ("bars", "peaks")},
            "agents": [a.to_dict(snap.now_ts) for a in snap.agents[:3]],
        }
        im = eng.get_frame(wid, spec, w, h, state_payload) if eng is not None else None
        rad = min(theme.radius, max(2, min(w, h) // 6))
        if im is not None:
            resized = im.resize((w, h), Image.Resampling.LANCZOS) if im.size != (w, h) else im
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=rad, fill=255)
            canvas.paste(resized, (x, y), mask)
        else:
            draw = ImageDraw.Draw(canvas)
            f_w = _load_font("cjk_bold", 18)
            f_s = _load_font("cjk_reg", 14)
            msg = f"Web 插件 · {spec['template'] if spec['mode'] == 'template' else (spec['url'] or 'Custom HTML')[:28]}"
            draw.text((ix, y + h // 2 - 20), _truncate(draw, msg, f_w, bw), font=f_w, fill=hex_to_rgba(theme.ink_primary))
            draw.text((ix, y + h // 2 + 8), "离屏 WebView 渲染就绪…", font=f_s, fill=hex_to_rgba(theme.ink_muted))
        return True

    if mtype == "image_sticker":
        if bool(opts.get("show_card", False)):
            _composite(canvas, ctx["blurred"], x, y, w, h, theme, ctx["frost_opacity"])
        b_eng = ctx.get("backdrop_engine")
        asset = str(opts.get("asset_path") or mod.get("asset_path") or "")
        fit_m = "cover" if style == "cover" else "contain"
        im = b_eng.load_sticker_frame(asset, w, h, fit_mode=fit_m, now_ts=snap.now_ts, smooth=bool(ctx.get("smooth_interpolation", True))) if (b_eng and asset) else None
        if im is not None:
            px = x + (w - im.width) // 2
            py = y + (h - im.height) // 2
            canvas.alpha_composite(im, (px, py))
        else:
            draw = ImageDraw.Draw(canvas)
            f_s = _load_font("cjk_reg", 15)
            draw.rounded_rectangle([x + 2, y + 2, x + w - 3, y + h - 3], radius=12, outline=hex_to_rgba(theme.divider, 180), width=2)
            draw.text((ix, y + h // 2 - 10), "请上传 PNG/GIF 贴纸", font=f_s, fill=hex_to_rgba(theme.ink_muted))
        return True

    return False


def draw_urgent_banner(
    canvas: Image.Image,
    banner: Optional[dict[str, Any]],
    theme: DesignTheme,
    helpers: dict[str, Callable[..., Any]],
) -> None:
    """Draw a 5-second slide-in top AI alert pill when urgent agent events occur on non-AI scenes."""
    if not banner:
        return
    _load_font = helpers["load_font"]
    _truncate = helpers["truncate"]
    _tw = helpers["text_width"]

    W = canvas.width
    bw = min(920, W - 80)
    bh = 68
    bx = (W - bw) // 2

    elapsed = float(banner.get("elapsed") or 0.0)
    remaining = float(banner.get("remaining") or 0.0)
    dur = max(1.0, float(banner.get("duration") or 5.0))
    slide_t = 0.35
    if elapsed < slide_t:
        ease = 1.0 - (1.0 - elapsed / slide_t) ** 2
    elif remaining < slide_t:
        ease = max(0.0, remaining / slide_t) ** 2
    else:
        ease = 1.0
    by = int(-bh - 6 + ease * (bh + 20))

    try:
        st_enum = AgentStatus(str(banner.get("status") or "needs_approval"))
    except Exception:
        st_enum = AgentStatus.NEEDS_APPROVAL
    st_style = theme.status_style(st_enum)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=20,
        fill=(18, 22, 32, 238) if theme.is_dark else (255, 255, 255, 245),
        outline=hex_to_rgba(st_style.accent, 235),
        width=2,
    )

    ic = render_agent_icon(str(banner.get("provider") or "antigravity"), 38)
    canvas.alpha_composite(ic, (bx + 16, by + 15))

    glyph = render_status_glyph(st_enum, 20, st_style.accent)
    canvas.alpha_composite(glyph, (bx + 64, by + 14))

    f_hdr = _load_font("cjk_bold", 17)
    f_sub = _load_font("cjk_reg", 15)
    hdr_txt = f"{banner.get('display_name', 'Agent')} · {banner.get('status_label', '需要关注')}  ({banner.get('task_title', '')})"
    draw.text((bx + 90, by + 11), _truncate(draw, hdr_txt, f_hdr, bw - 190), font=f_hdr, fill=hex_to_rgba(st_style.accent))

    pr_txt = str(banner.get("prompt") or banner.get("glance_phrase") or "")
    draw.text((bx + 66, by + 37), _truncate(draw, pr_txt, f_sub, bw - 130), font=f_sub, fill=hex_to_rgba(theme.ink_primary))

    # Countdown pill on right + thin bottom progress bar
    rem_s = f"{max(1, int(math.ceil(remaining)))}s"
    f_cd = _load_font("mono", 14)
    cdw = _tw(draw, rem_s, f_cd)
    draw.text((bx + bw - 18 - cdw, by + 14), rem_s, font=f_cd, fill=hex_to_rgba(theme.ink_muted))

    prog = max(0.0, min(1.0, remaining / dur))
    bar_w = int((bw - 40) * prog)
    draw.rounded_rectangle([bx + 20, by + bh - 6, bx + 20 + max(4, bar_w), by + bh - 2], radius=2, fill=hex_to_rgba(st_style.accent, 220))
