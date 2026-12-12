"""Renderer package exports."""
from .canvas import HEIGHT, WIDTH, render_frame
from .theme import ThemePalette, get_theme

__all__ = ["WIDTH", "HEIGHT", "render_frame", "ThemePalette", "get_theme"]
