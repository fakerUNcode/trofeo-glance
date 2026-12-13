"""Supersampled customizable vector icon library for parameter & information-stream widgets."""
from __future__ import annotations

from functools import lru_cache
import math

from PIL import Image, ImageDraw

from .theme import hex_to_rgba

_SS = 3

WIDGET_ICON_KEYS: tuple[str, ...] = (
    "chip",
    "gauge",
    "bolt",
    "pulse",
    "ram",
    "layers",
    "cube",
    "pie",
    "gpu",
    "flame",
    "grid",
    "arrows",
    "wifi",
    "globe",
    "signal",
    "drive",
    "database",
    "folder",
    "battery",
    "plug",
    "clock",
    "hourglass",
    "tomato",
    "git",
    "terminal",
    "music",
    "check",
    "sparkle",
    "chart",
    "none",
)

DEFAULT_WIDGET_ICONS: dict[str, str] = {
    "clock_date": "clock",
    "weather_gps": "globe",
    "agent_stage": "sparkle",
    "agent_board": "chart",
    "quota_5h": "hourglass",
    "quota_7d": "pie",
    "pet_companion": "sparkle",
    "quota_summary": "pie",
    "git_workspace": "git",
    "cpu_monitor": "chip",
    "memory_monitor": "ram",
    "gpu_monitor": "gpu",
    "network_speed": "arrows",
    "disk_usage": "drive",
    "battery_power": "battery",
    "system_uptime": "hourglass",
    "process_top": "terminal",
    "pomodoro_timer": "tomato",
    "countdown_target": "hourglass",
    "world_clock": "globe",
    "media_now_playing": "music",
    "todo_focus": "check",
    "daily_quote": "sparkle",
    "custom_text": "layers",
    "webhook_feed": "bolt",
    "stock_crypto": "chart",
    "ambient_visualizer": "pulse",
    "media_stage": "music",
    "media_vinyl": "music",
    "audio_spectrum": "pulse",
    "lyrics_bar": "music",
    "living_window": "globe",
    "split_flap_board": "clock",
    "transit_line_bar": "bolt",
    "web_widget": "layers",
    "image_sticker": "sparkle",
}


@lru_cache(maxsize=512)
def render_widget_icon(icon_key: str, size: int, color_hex: str) -> Image.Image:
    """Render a crisp 3x-supersampled vector icon for parameter & telemetry widgets."""
    if not icon_key or icon_key == "none":
        return Image.new("RGBA", (size, size), (0, 0, 0, 0))

    S = size * _SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fg = hex_to_rgba(color_hex, 255)
    sw = max(2, int(S * 0.085))
    cx, cy = S / 2.0, S / 2.0
    k = icon_key.lower()

    if k in ("chip", "gpu"):
        # IC / GPU processor with pins
        p0, p1 = S * 0.24, S * 0.76
        d.rounded_rectangle([p0, p0, p1, p1], radius=int(S * 0.10), outline=fg, width=sw)
        inner0, inner1 = S * 0.37, S * 0.63
        if k == "gpu":
            d.ellipse([inner0, inner0, inner1, inner1], outline=fg, width=max(2, sw - 1))
        else:
            d.rectangle([inner0, inner0, inner1, inner1], fill=fg)
        for t in (0.36, 0.50, 0.64):
            d.line([(S * t, S * 0.12), (S * t, p0)], fill=fg, width=max(2, sw - 1))
            d.line([(S * t, p1), (S * t, S * 0.88)], fill=fg, width=max(2, sw - 1))
            d.line([(S * 0.12, S * t), (p0, S * t)], fill=fg, width=max(2, sw - 1))
            d.line([(p1, S * t), (S * 0.88, S * t)], fill=fg, width=max(2, sw - 1))

    elif k == "ram":
        # Memory stick with gold fingers
        d.rounded_rectangle([S * 0.12, S * 0.28, S * 0.88, S * 0.68], radius=int(S * 0.08), outline=fg, width=sw)
        for bx in (0.24, 0.42, 0.60):
            d.rectangle([S * bx, S * 0.37, S * (bx + 0.12), S * 0.54], fill=fg)
        for tx in (0.22, 0.36, 0.50, 0.64, 0.76):
            d.line([(S * tx, S * 0.68), (S * tx, S * 0.80)], fill=fg, width=max(2, sw - 1))

    elif k == "arrows":
        # Bidirectional upload/download arrows
        d.line([(S * 0.34, S * 0.18), (S * 0.34, S * 0.78)], fill=fg, width=sw)
        d.line([(S * 0.20, S * 0.34), (S * 0.34, S * 0.18), (S * 0.48, S * 0.34)], fill=fg, width=sw, joint="curve")
        d.line([(S * 0.66, S * 0.22), (S * 0.66, S * 0.82)], fill=fg, width=sw)
        d.line([(S * 0.52, S * 0.66), (S * 0.66, S * 0.82), (S * 0.80, S * 0.66)], fill=fg, width=sw, joint="curve")

    elif k == "wifi":
        for rad_f in (0.58, 0.38):
            r = S * rad_f
            d.arc([cx - r, S * 0.76 - r, cx + r, S * 0.76 + r], start=225, end=315, fill=fg, width=sw)
        dr = S * 0.08
        d.ellipse([cx - dr, S * 0.76 - dr, cx + dr, S * 0.76 + dr], fill=fg)

    elif k == "signal":
        for i, h_f in enumerate((0.25, 0.45, 0.65, 0.85)):
            x0 = S * (0.16 + i * 0.19)
            d.rounded_rectangle([x0, S * (0.85 - h_f * 0.68), x0 + S * 0.11, S * 0.85], radius=2, fill=fg)

    elif k == "gauge":
        pad = S * 0.14
        d.arc([pad, pad + S * 0.08, S - pad, S - pad + S * 0.08], start=150, end=30, fill=fg, width=sw)
        d.line([(cx, cy + S * 0.10), (cx + S * 0.22, cy - S * 0.14)], fill=fg, width=sw)
        dr = S * 0.07
        d.ellipse([cx - dr, cy + S * 0.10 - dr, cx + dr, cy + S * 0.10 + dr], fill=fg)

    elif k == "bolt":
        pts = [
            (S * 0.56, S * 0.12),
            (S * 0.26, S * 0.54),
            (S * 0.48, S * 0.54),
            (S * 0.42, S * 0.88),
            (S * 0.74, S * 0.44),
            (S * 0.52, S * 0.44),
        ]
        d.polygon(pts, fill=fg)

    elif k in ("pulse", "chart"):
        pts = [
            (S * 0.10, S * 0.56),
            (S * 0.30, S * 0.56),
            (S * 0.42, S * 0.22),
            (S * 0.58, S * 0.80),
            (S * 0.72, S * 0.44),
            (S * 0.90, S * 0.44),
        ] if k == "pulse" else [
            (S * 0.14, S * 0.74),
            (S * 0.38, S * 0.48),
            (S * 0.58, S * 0.60),
            (S * 0.86, S * 0.24),
        ]
        d.line(pts, fill=fg, width=sw, joint="curve")

    elif k == "layers":
        for dy in (-0.22, 0.0, 0.22):
            yy = cy + S * dy
            d.line([(S * 0.16, yy), (cx, yy - S * 0.10), (S * 0.84, yy), (cx, yy + S * 0.10), (S * 0.16, yy)], fill=fg, width=max(2, sw - 1), joint="curve")

    elif k == "cube":
        r = S * 0.34
        pts = [(cx + math.cos(i * math.pi / 3 - math.pi / 6) * r, cy + math.sin(i * math.pi / 3 - math.pi / 6) * r) for i in range(6)]
        d.polygon(pts, outline=fg, width=sw)
        d.line([(cx, cy), pts[1]], fill=fg, width=max(2, sw - 1))
        d.line([(cx, cy), pts[3]], fill=fg, width=max(2, sw - 1))
        d.line([(cx, cy), pts[5]], fill=fg, width=max(2, sw - 1))

    elif k == "pie":
        pad = S * 0.16
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=sw)
        d.pieslice([pad, pad, S - pad, S - pad], start=270, end=20, fill=fg)

    elif k == "flame":
        d.polygon(
            [(cx, S * 0.12), (S * 0.74, S * 0.50), (S * 0.68, S * 0.82), (cx, S * 0.88), (S * 0.32, S * 0.82), (S * 0.26, S * 0.50)],
            outline=fg,
            width=sw,
        )

    elif k == "grid":
        for gx in (0.18, 0.56):
            for gy in (0.18, 0.56):
                d.rounded_rectangle([S * gx, S * gy, S * (gx + 0.26), S * (gy + 0.26)], radius=3, outline=fg, width=max(2, sw - 1))

    elif k == "globe":
        pad = S * 0.16
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=sw)
        d.ellipse([S * 0.34, pad, S * 0.66, S - pad], outline=fg, width=max(2, sw - 1))
        d.line([(pad, cy), (S - pad, cy)], fill=fg, width=max(2, sw - 1))

    elif k in ("drive", "database"):
        d.rounded_rectangle([S * 0.16, S * 0.22, S * 0.84, S * 0.78], radius=int(S * 0.10), outline=fg, width=sw)
        d.line([(S * 0.16, cy), (S * 0.84, cy)], fill=fg, width=max(2, sw - 1))
        d.ellipse([S * 0.66, S * 0.60, S * 0.74, S * 0.68], fill=fg)

    elif k == "folder":
        d.polygon([(S * 0.14, S * 0.26), (S * 0.42, S * 0.26), (S * 0.50, S * 0.36), (S * 0.86, S * 0.36), (S * 0.86, S * 0.78), (S * 0.14, S * 0.78)], outline=fg, width=sw)

    elif k in ("battery", "plug"):
        d.rounded_rectangle([S * 0.12, S * 0.30, S * 0.80, S * 0.70], radius=int(S * 0.08), outline=fg, width=sw)
        d.rectangle([S * 0.82, S * 0.42, S * 0.89, S * 0.58], fill=fg)
        d.rounded_rectangle([S * 0.20, S * 0.38, S * 0.62, S * 0.62], radius=3, fill=fg)

    elif k == "clock":
        pad = S * 0.16
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=sw)
        d.line([(cx, cy), (cx, S * 0.30)], fill=fg, width=sw)
        d.line([(cx, cy), (S * 0.68, cy + S * 0.06)], fill=fg, width=sw)

    elif k == "hourglass":
        d.line([(S * 0.24, S * 0.18), (S * 0.76, S * 0.18)], fill=fg, width=sw)
        d.line([(S * 0.24, S * 0.82), (S * 0.76, S * 0.82)], fill=fg, width=sw)
        d.polygon([(S * 0.28, S * 0.18), (S * 0.72, S * 0.18), (cx, cy), (S * 0.72, S * 0.82), (S * 0.28, S * 0.82), (cx, cy)], outline=fg, width=max(2, sw - 1))

    elif k == "tomato":
        d.ellipse([S * 0.18, S * 0.26, S * 0.82, S * 0.84], outline=fg, width=sw)
        d.line([(cx, S * 0.14), (cx, S * 0.30)], fill=fg, width=sw)
        d.line([(S * 0.38, S * 0.22), (cx, S * 0.30), (S * 0.62, S * 0.22)], fill=fg, width=max(2, sw - 1))

    elif k == "git":
        d.line([(S * 0.32, S * 0.20), (S * 0.32, S * 0.80)], fill=fg, width=sw)
        d.arc([S * 0.32, S * 0.32, S * 0.70, S * 0.64], start=270, end=90, fill=fg, width=sw)
        for px, py in [(0.32, 0.22), (0.32, 0.78), (0.68, 0.48)]:
            r_d = S * 0.09
            d.ellipse([S * px - r_d, S * py - r_d, S * px + r_d, S * py + r_d], fill=fg)

    elif k == "terminal":
        d.rounded_rectangle([S * 0.14, S * 0.20, S * 0.86, S * 0.80], radius=int(S * 0.10), outline=fg, width=sw)
        d.line([(S * 0.28, S * 0.38), (S * 0.44, S * 0.50), (S * 0.28, S * 0.62)], fill=fg, width=sw, joint="curve")
        d.line([(S * 0.52, S * 0.62), (S * 0.72, S * 0.62)], fill=fg, width=sw)

    elif k == "music":
        d.line([(S * 0.38, S * 0.68), (S * 0.38, S * 0.24), (S * 0.74, S * 0.18), (S * 0.74, S * 0.60)], fill=fg, width=sw)
        d.ellipse([S * 0.22, S * 0.60, S * 0.42, S * 0.78], fill=fg)
        d.ellipse([S * 0.58, S * 0.52, S * 0.78, S * 0.70], fill=fg)

    elif k == "check":
        pad = S * 0.16
        d.ellipse([pad, pad, S - pad, S - pad], outline=fg, width=sw)
        d.line([(S * 0.30, S * 0.52), (S * 0.45, S * 0.67), (S * 0.72, S * 0.36)], fill=fg, width=sw, joint="curve")

    else:  # sparkle
        pts = [
            (cx + math.cos(i * math.pi / 4.0 - math.pi / 2.0) * (S * 0.38 if i % 2 == 0 else S * 0.13),
             cy + math.sin(i * math.pi / 4.0 - math.pi / 2.0) * (S * 0.38 if i % 2 == 0 else S * 0.13))
            for i in range(8)
        ]
        d.polygon(pts, fill=fg)

    return img.resize((size, size), Image.Resampling.LANCZOS)
