"""Dirty-rectangle partial renderer and pre-baked RGB565 animation player."""

from .animation import AnimationFrame, PrebakedAnimation
from .dirty_rect import DirtyRect, DirtyRectRenderer, RenderStats, extract_dirty_rects

__all__ = [
    "AnimationFrame",
    "DirtyRect",
    "DirtyRectRenderer",
    "PrebakedAnimation",
    "RenderStats",
    "extract_dirty_rects",
]
