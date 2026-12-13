"""Pluggable Backdrop Engine: Living Weather+Day/Night Window, GIF/Video Backdrops & Stickers."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import math
import os
from pathlib import Path
import threading
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .config import get_app_data_dir
from .design_themes import DesignTheme
from .models import WeatherInfo

WIDTH = 1920
HEIGHT = 462


def hex_to_rgba(hex_c: str, alpha: int = 255) -> tuple[int, int, int, int]:
    s = (hex_c or "#10141E").lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), max(0, min(255, int(alpha)))


def _resolve_asset_path(asset_path: str) -> Optional[Path]:
    raw = (asset_path or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if p.exists():
        return p
    user_dir = get_app_data_dir() / "assets_user"
    cand = user_dir / p.name
    if cand.exists():
        return cand
    cand2 = user_dir / raw
    if cand2.exists():
        return cand2
    return None


def _resolve_time_phase(now_ts: float, time_override: str) -> tuple[str, float]:
    ov = (time_override or "auto").lower()
    if ov == "dawn":
        return "dawn", 6.2
    if ov == "day":
        return "day", 13.0
    if ov == "sunset":
        return "sunset", 18.0
    if ov == "night":
        return "night", 22.5
    dt = datetime.fromtimestamp(now_ts)
    hr = dt.hour + dt.minute / 60.0
    if 5.2 <= hr < 7.8:
        return "dawn", hr
    if 7.8 <= hr < 16.8:
        return "day", hr
    if 16.8 <= hr < 19.3:
        return "sunset", hr
    return "night", hr


def _resolve_weather_kind(weather: Optional[WeatherInfo], weather_override: str) -> str:
    ov = (weather_override or "auto").lower()
    if ov != "auto":
        return ov
    if weather is None:
        return "sun"
    k = (weather.icon_key or "sun").lower()
    if "storm" in k or "thunder" in k:
        return "storm"
    if "rain" in k or "drizzle" in k or "shower" in k:
        return "rain"
    if "snow" in k or "sleet" in k:
        return "snow"
    if "fog" in k or "mist" in k:
        return "fog"
    if "cloud" in k or "overcast" in k:
        return "cloudy"
    return "sun"


@lru_cache(maxsize=24)
def _sky_gradient_image(w: int, h: int, top_rgb: tuple[int, int, int], bot_rgb: tuple[int, int, int]) -> Image.Image:
    t = np.linspace(0.0, 1.0, max(1, h), dtype=np.float32)[:, None, None]
    c1 = np.array(top_rgb, dtype=np.float32)[None, None, :]
    c2 = np.array(bot_rgb, dtype=np.float32)[None, None, :]
    col = np.clip(c1 * (1.0 - t) + c2 * t, 0, 255).astype(np.uint8)
    arr = np.broadcast_to(col, (h, w, 3)).copy()
    return Image.fromarray(arr, mode="RGB").convert("RGBA")


@lru_cache(maxsize=24)
def _living_window_static_base(w: int, h: int, style: str, phase: str, wkind: str) -> Image.Image:
    """Build and cache static sky, sun/moon, skyline/mountains/fuji, fog, and window frame."""
    palettes = {
        "dawn": ((46, 56, 98), (235, 162, 132)),
        "day": ((62, 134, 214), (174, 218, 245)),
        "sunset": ((70, 44, 96), (242, 122, 84)),
        "night": ((11, 16, 36), (30, 46, 86)),
    }
    top_c, bot_c = palettes[phase]
    if wkind in ("rain", "storm", "cloudy", "fog"):
        mul = 0.58 if wkind == "storm" else (0.72 if wkind == "rain" else 0.84)
        top_c = tuple(int(c * mul) for c in top_c)  # type: ignore[assignment]
        bot_c = tuple(int(c * mul) for c in bot_c)  # type: ignore[assignment]

    canvas = _sky_gradient_image(w, h, top_c, bot_c).copy()
    draw = ImageDraw.Draw(canvas)

    # Sun or Moon
    cel_x = int(w * (0.78 if phase != "dawn" else 0.24))
    cel_y = int(h * (0.24 if phase in ("day", "night") else 0.48))
    cel_r = max(16, min(42, int(h * 0.09)))
    if wkind not in ("storm", "rain"):
        if phase == "night":
            draw.ellipse([cel_x - cel_r - 12, cel_y - cel_r - 12, cel_x + cel_r + 12, cel_y + cel_r + 12], fill=(210, 228, 255, 40))
            draw.ellipse([cel_x - cel_r, cel_y - cel_r, cel_x + cel_r, cel_y + cel_r], fill=(246, 248, 232, 235))
        else:
            sun_c = (255, 224, 130, 235) if phase == "day" else (255, 168, 92, 240)
            draw.ellipse([cel_x - cel_r - 16, cel_y - cel_r - 16, cel_x + cel_r + 16, cel_y + cel_r + 16], fill=(255, 210, 120, 55))
            draw.ellipse([cel_x - cel_r, cel_y - cel_r, cel_x + cel_r, cel_y + cel_r], fill=sun_c)

    horizon_y = int(h * 0.66)
    if style == "mountain_sea":
        pts1 = [(0, horizon_y)]
        for mx in range(0, w + 80, 120):
            peak = horizon_y - int(h * (0.14 + 0.12 * math.sin(mx * 0.006 + 1.2) ** 2))
            pts1.append((mx, peak))
        pts1.append((w, horizon_y))
        m_col = (48, 66, 98, 235) if phase != "night" else (20, 28, 52, 240)
        draw.polygon(pts1, fill=m_col)
        sea_col = (34, 72, 118, 245) if phase != "night" else (14, 24, 48, 250)
        draw.rectangle([0, horizon_y, w, h], fill=sea_col)
    elif style == "japanese_eaves":
        fuji_cx = int(w * 0.62)
        fuji_w = int(w * 0.28)
        draw.polygon(
            [(fuji_cx - fuji_w // 2, horizon_y + 20), (fuji_cx - 28, int(h * 0.34)), (fuji_cx + 28, int(h * 0.34)), (fuji_cx + fuji_w // 2, horizon_y + 20)],
            fill=(54, 62, 88, 230),
        )
        draw.polygon(
            [(fuji_cx - 56, int(h * 0.43)), (fuji_cx - 28, int(h * 0.34)), (fuji_cx + 28, int(h * 0.34)), (fuji_cx + 56, int(h * 0.43))],
            fill=(242, 246, 255, 220),
        )
        hill_c = (28, 34, 48, 250)
        draw.rectangle([0, horizon_y + 10, w, h], fill=hill_c)
        eave_h = max(18, int(h * 0.08))
        draw.rectangle([0, 0, w, eave_h], fill=(22, 24, 32, 240))
    else:
        sil_far = (34, 44, 68, 225) if phase != "day" else (96, 128, 164, 190)
        sil_near = (20, 25, 38, 248) if phase != "day" else (58, 78, 104, 235)
        bx = 0
        idx = 0
        while bx < w:
            bw = 42 + ((idx * 37) % 68)
            bh = int(h * (0.20 + ((idx * 53) % 24) / 100.0))
            draw.rectangle([bx, h - bh - 18, bx + bw - 4, h], fill=sil_far)
            bx += bw
            idx += 1

        bx = 0
        idx = 0
        while bx < w:
            bw = 54 + ((idx * 43) % 76)
            bh = int(h * (0.16 + ((idx * 61) % 26) / 100.0))
            by0 = h - bh
            draw.rectangle([bx, by0, bx + bw - 6, h], fill=sil_near)
            if phase in ("night", "sunset", "dawn"):
                lit_c = (255, 214, 120, 210) if phase == "night" else (255, 190, 110, 140)
                for wy in range(by0 + 10, h - 14, 14):
                    for wx in range(bx + 8, bx + bw - 14, 12):
                        if ((wx * 13 + wy * 7 + idx) % 5) in (0, 1):
                            draw.rectangle([wx, wy, wx + 6, wy + 7], fill=lit_c)
            bx += bw
            idx += 1

    if wkind == "fog":
        draw.rectangle([0, int(h * 0.45), w, h], fill=(226, 232, 240, 95))

    if style == "city_window" and w >= 600:
        frame_c = (28, 32, 42, 95) if phase == "night" else (255, 255, 255, 55)
        draw.line([(w // 3, 0), (w // 3, h)], fill=frame_c, width=3)
        draw.line([(2 * w // 3, 0), (2 * w // 3, h)], fill=frame_c, width=3)
        draw.rectangle([0, h - 10, w, h], fill=(24, 28, 36, 140))

    return canvas


def render_living_window_image(
    w: int,
    h: int,
    weather: Optional[WeatherInfo],
    now_ts: float,
    opts: Optional[dict[str, Any]] = None,
) -> Image.Image:
    """Render an animated panoramic Living Window driven by local weather & time of day."""
    cfg = opts or {}
    style = str(cfg.get("style") or "city_window")
    phase, _hr = _resolve_time_phase(now_ts, str(cfg.get("time_override") or "auto"))
    wkind = _resolve_weather_kind(weather, str(cfg.get("weather_override") or "auto"))

    canvas = _living_window_static_base(w, h, style, phase, wkind).copy()
    draw = ImageDraw.Draw(canvas)

    # Gentle twinkling stars at night / dawn
    if phase in ("night", "dawn"):
        alpha_mul = 1.0 if phase == "night" else 0.45
        for i in range(42):
            sx = int(((i * 193 + 47) % 997) / 997.0 * w)
            sy = int(((i * 127 + 29) % 499) / 499.0 * (h * 0.50))
            tw = 0.45 + 0.55 * abs(math.sin(now_ts * 0.75 + i * 0.9))
            a = int(220 * tw * alpha_mul)
            sz = 2 if i % 5 == 0 else 1
            draw.ellipse([sx, sy, sx + sz, sy + sz], fill=(240, 246, 255, a))

    # Calm drifting clouds
    cloud_n = 7 if wkind in ("cloudy", "rain", "storm") else 4
    cloud_a = 130 if phase != "night" else 52
    cloud_rgb = (242, 246, 252) if wkind not in ("storm", "rain") else (140, 152, 168)
    for ci in range(cloud_n):
        cw = int(w * (0.11 + (ci % 3) * 0.04))
        ch = max(18, int(h * (0.08 + (ci % 2) * 0.03)))
        speed = 4.0 + (ci % 3) * 2.0
        cx = int(((ci * 310 + now_ts * speed) % (w + cw * 2)) - cw)
        cy = int(h * (0.10 + (ci % 4) * 0.08))
        draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=ch // 2, fill=(*cloud_rgb, cloud_a))
        draw.ellipse([cx + int(cw * 0.18), cy - ch // 3, cx + int(cw * 0.68), cy + ch // 2], fill=(*cloud_rgb, cloud_a))

    horizon_y = int(h * 0.66)
    cel_x = int(w * (0.78 if phase != "dawn" else 0.24))
    if style == "mountain_sea":
        for ri in range(18):
            ry = horizon_y + 10 + ri * max(4, (h - horizon_y) // 18)
            rx = int(cel_x - 70 + 20 * math.sin(now_ts * 1.0 + ri))
            rw = max(24, 120 - ri * 4)
            draw.line([(rx, ry), (rx + rw, ry)], fill=(255, 240, 200, 110 if phase != "night" else 85), width=2)
    elif style == "japanese_eaves":
        eave_h = max(18, int(h * 0.08))
        for lx in range(int(w * 0.14), w, max(180, w // 5)):
            sway = int(3 * math.sin(now_ts * 0.9 + lx))
            draw.line([(lx, eave_h), (lx + sway, eave_h + 18)], fill=(60, 50, 45, 255), width=2)
            draw.ellipse([lx + sway - 11, eave_h + 16, lx + sway + 11, eave_h + 44], fill=(255, 166, 72, 235), outline=(140, 48, 24, 255))

    # Calm natural weather particles (rain / storm / snow)
    if wkind in ("rain", "storm"):
        if wkind == "storm" and (int(now_ts * 2) % 23) == 0:
            draw.rectangle([0, 0, w, h], fill=(235, 245, 255, 64))
        drops = max(40, int(w / 14))
        for di in range(drops):
            dx = int(((di * 97 + now_ts * 75) % (w + 60)) - 30)
            dy = int(((di * 73 + now_ts * 240) % (h + 40)) - 20)
            draw.line([(dx, dy), (dx - 6, dy + 16)], fill=(200, 224, 255, 160), width=2)
        for ri in range(10):
            rx = int((ri * 211 + 80) % w)
            ry = h - 8 - (ri % 3) * 6
            rad = int(((now_ts * 8 + ri * 7) % 18) + 4)
            draw.arc([rx - rad, ry - 3, rx + rad, ry + 3], 0, 360, fill=(210, 232, 255, 130), width=1)
    elif wkind == "snow":
        flakes = max(36, int(w / 18))
        for fi in range(flakes):
            fx = int(((fi * 131 + math.sin(now_ts * 0.8 + fi) * 14 + now_ts * 10) % w))
            fy = int(((fi * 89 + now_ts * 26) % h))
            r = 2 if fi % 3 else 3
            draw.ellipse([fx - r, fy - r, fx + r, fy + r], fill=(248, 252, 255, 210))

    return canvas


class BackdropEngine:
    """Caches & serves 1920x462 backdrops (theme, living_window, solid, GIF/WebP/video) + stickers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._static_cache: dict[str, Image.Image] = {}
        self._anim_cache: dict[str, tuple[list[Image.Image], list[float]]] = {}
        self._sticker_static: dict[tuple[str, int, int, str], Image.Image] = {}
        self._sticker_anim: dict[tuple[str, int, int, str], tuple[list[Image.Image], list[float]]] = {}
        self._video_cap: Any = None
        self._video_path: str = ""
        self._video_prev_frame: Optional[Image.Image] = None
        self._video_last_frame: Optional[Image.Image] = None
        self._video_last_ts: float = 0.0
        self._video_fps: float = 12.0
        self._dim_veil_cache: dict[int, Image.Image] = {}
        self._lw_blur_cache_key: Optional[tuple[Any, ...]] = None
        self._lw_blur_cache_ts: float = 0.0
        self._lw_blur_cache_img: Optional[Image.Image] = None

    def close(self) -> None:
        with self._lock:
            if self._video_cap is not None:
                try:
                    self._video_cap.release()
                except Exception:
                    pass
                self._video_cap = None

    def _fit_cover(self, im: Image.Image, tw: int, th: int) -> Image.Image:
        return ImageOps.fit(im.convert("RGBA"), (tw, th), method=Image.Resampling.LANCZOS)

    def _load_media_backdrop(
        self, asset_path: str, now_ts: float, smooth: bool = True
    ) -> Optional[Image.Image]:
        p = _resolve_asset_path(asset_path)
        if p is None:
            return None
        key = str(p)
        ext = p.suffix.lower()

        if ext in (".mp4", ".webm", ".mov", ".avi"):
            return self._read_video_frame(key, now_ts, smooth=smooth)

        with self._lock:
            if key in self._static_cache:
                return self._static_cache[key]
            if key in self._anim_cache:
                frames, durs = self._anim_cache[key]
                return self._pick_anim_frame(frames, durs, now_ts, smooth=smooth)

        try:
            with Image.open(p) as im:
                n_frames = getattr(im, "n_frames", 1)
                if n_frames > 1:
                    frames: list[Image.Image] = []
                    durs: list[float] = []
                    for i in range(min(n_frames, 120)):
                        im.seek(i)
                        frames.append(self._fit_cover(im, WIDTH, HEIGHT))
                        durs.append(max(0.016, float(im.info.get("duration", 100)) / 1000.0))
                    with self._lock:
                        self._anim_cache[key] = (frames, durs)
                    return self._pick_anim_frame(frames, durs, now_ts, smooth=smooth)
                fitted = self._fit_cover(im, WIDTH, HEIGHT)
                with self._lock:
                    if len(self._static_cache) > 16:
                        self._static_cache.clear()
                    self._static_cache[key] = fitted
                return fitted
        except Exception:
            return None

    def _pick_anim_frame(
        self,
        frames: list[Image.Image],
        durs: list[float],
        now_ts: float,
        smooth: bool = False,
    ) -> Image.Image:
        n = len(frames)
        if n == 1:
            return frames[0]
        total = max(0.016, sum(durs))
        t = now_ts % total
        acc = 0.0
        for idx, (fr, d) in enumerate(zip(frames, durs)):
            prev_acc = acc
            acc += d
            if t <= acc:
                if smooth and d > 0.024:
                    frac = max(0.0, min(1.0, (t - prev_acc) / d))
                    if 0.03 < frac < 0.97:
                        nxt = frames[(idx + 1) % n]
                        if nxt.size == fr.size and nxt.mode == fr.mode:
                            return Image.blend(fr, nxt, frac)
                return fr
        return frames[0]

    def _read_video_frame(
        self, path_str: str, now_ts: float, smooth: bool = True
    ) -> Optional[Image.Image]:
        try:
            import cv2  # type: ignore
        except Exception:
            return None

        with self._lock:
            if self._video_path != path_str or self._video_cap is None:
                if self._video_cap is not None:
                    try:
                        self._video_cap.release()
                    except Exception:
                        pass
                cap = cv2.VideoCapture(path_str)
                if not cap.isOpened():
                    return None
                self._video_cap = cap
                self._video_path = path_str
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
                self._video_fps = max(4.0, min(60.0, fps))
                self._video_prev_frame = None
                self._video_last_frame = None
                self._video_last_ts = 0.0

            min_step = 1.0 / max(4.0, self._video_fps)
            elapsed = now_ts - self._video_last_ts
            if self._video_last_frame is not None and elapsed < min_step:
                if smooth and self._video_prev_frame is not None and elapsed > 0.0:
                    frac = max(0.0, min(1.0, elapsed / min_step))
                    if 0.04 < frac < 0.96:
                        return Image.blend(self._video_prev_frame, self._video_last_frame, frac)
                return self._video_last_frame

            if self._video_last_frame is None or elapsed > 1.0 or self._video_last_ts <= 0.0:
                steps = 1
                next_ts = now_ts
            else:
                steps = max(1, min(8, int(elapsed * self._video_fps)))
                next_ts = self._video_last_ts + steps * min_step

            for _ in range(steps - 1):
                if not self._video_cap.grab():
                    self._video_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    break

            ok, frame = self._video_cap.read()
            if not ok:
                self._video_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = self._video_cap.read()
            if not ok or frame is None:
                return self._video_last_frame

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            pil_im = self._fit_cover(Image.fromarray(rgb), WIDTH, HEIGHT)
            self._video_prev_frame = self._video_last_frame
            self._video_last_frame = pil_im
            self._video_last_ts = next_ts
            return pil_im

    def get_backdrop(
        self,
        backdrop: Optional[dict[str, Any]],
        theme: DesignTheme,
        blur_r: int,
        weather: Optional[WeatherInfo],
        now_ts: float,
        default_builder: Any,
        smooth: bool = True,
    ) -> tuple[Image.Image, Image.Image]:
        cfg = backdrop if isinstance(backdrop, dict) else {}
        btype = str(cfg.get("type") or "theme").lower()
        base: Optional[Image.Image] = None

        if btype == "living_window":
            base = render_living_window_image(WIDTH, HEIGHT, weather, now_ts, cfg)
        elif btype == "solid":
            col = str(cfg.get("color") or theme.bg)
            base = Image.new("RGBA", (WIDTH, HEIGHT), hex_to_rgba(col, 255))
        elif btype == "media_file":
            base = self._load_media_backdrop(str(cfg.get("asset_path") or ""), now_ts, smooth=smooth)

        if base is None:
            return default_builder(theme.theme_id, blur_r)

        dim = max(0.0, min(0.8, float(cfg.get("dim") or 0.0)))
        if dim > 0.01:
            dim_a = int(round(dim * 255))
            veil = self._dim_veil_cache.get(dim_a)
            if veil is None:
                veil = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, dim_a))
                if len(self._dim_veil_cache) > 16:
                    self._dim_veil_cache.clear()
                self._dim_veil_cache[dim_a] = veil
            base = Image.alpha_composite(base, veil)

        if blur_r <= 0:
            return base, base

        if btype == "living_window":
            lw_key = (
                str(cfg.get("style") or "city_window"),
                str(cfg.get("weather_override") or "auto"),
                str(cfg.get("time_override") or "auto"),
                weather.icon_key if weather else "",
                blur_r,
                round(dim, 2),
            )
            if (
                self._lw_blur_cache_img is not None
                and self._lw_blur_cache_key == lw_key
                and abs(now_ts - self._lw_blur_cache_ts) < 0.065
            ):
                return base, self._lw_blur_cache_img
            small = base.resize((WIDTH // 6, HEIGHT // 6), Image.Resampling.BILINEAR)
            small_blur = small.filter(ImageFilter.GaussianBlur(radius=max(1, blur_r // 4)))
            blurred = small_blur.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
            self._lw_blur_cache_key = lw_key
            self._lw_blur_cache_ts = now_ts
            self._lw_blur_cache_img = blurred
            return base, blurred

        # Fast 4x downscale blur keeps dynamic backdrops crisp and light on CPU
        small = base.resize((WIDTH // 4, HEIGHT // 4), Image.Resampling.BILINEAR)
        small_blur = small.filter(ImageFilter.GaussianBlur(radius=max(1, blur_r // 3)))
        blurred = small_blur.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
        return base, blurred

    def load_sticker_frame(
        self,
        asset_path: str,
        target_w: int,
        target_h: int,
        fit_mode: str = "contain",
        now_ts: Optional[float] = None,
        smooth: bool = True,
    ) -> Optional[Image.Image]:
        p = _resolve_asset_path(asset_path)
        if p is None:
            return None
        t = now_ts if now_ts is not None else 0.0
        key = (str(p), max(8, target_w), max(8, target_h), fit_mode)

        def _fit_one(im: Image.Image) -> Image.Image:
            rgba = im.convert("RGBA")
            if fit_mode == "cover":
                return ImageOps.fit(rgba, (key[1], key[2]), method=Image.Resampling.LANCZOS)
            copy_im = rgba.copy()
            copy_im.thumbnail((key[1], key[2]), Image.Resampling.LANCZOS)
            return copy_im

        with self._lock:
            if key in self._sticker_static:
                return self._sticker_static[key]
            if key in self._sticker_anim:
                frames, durs = self._sticker_anim[key]
                return self._pick_anim_frame(frames, durs, t, smooth=smooth)

        try:
            with Image.open(p) as im:
                n_frames = getattr(im, "n_frames", 1)
                if n_frames > 1:
                    frames = []
                    durs = []
                    for i in range(min(n_frames, 90)):
                        im.seek(i)
                        frames.append(_fit_one(im))
                        durs.append(max(0.016, float(im.info.get("duration", 100)) / 1000.0))
                    with self._lock:
                        if len(self._sticker_anim) > 24:
                            self._sticker_anim.clear()
                        self._sticker_anim[key] = (frames, durs)
                    return self._pick_anim_frame(frames, durs, t, smooth=smooth)
                out = _fit_one(im)
                with self._lock:
                    if len(self._sticker_static) > 48:
                        self._sticker_static.clear()
                    self._sticker_static[key] = out
                return out
        except Exception:
            return None
