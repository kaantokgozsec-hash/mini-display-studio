"""Pre-converted RGB565 animation player for cropped GIFs and sprite sheets."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageSequence

from driver.rgb565 import pil_to_rgb565

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnimationFrame:
    rgb565_normal: bytes
    rgb565_180: bytes
    duration_s: float


class PrebakedAnimation:
    """Loads a GIF or sprite sheet and pre-converts every frame to RGB565 in RAM.

    Eliminates runtime image decoding, resizing, and RGB565 bit-packing so
    bounded animations run at 15-30 FPS with near-zero CPU usage.
    """

    def __init__(
        self,
        frames: List[AnimationFrame],
        width: int,
        height: int,
        source_path: Optional[Path] = None,
    ) -> None:
        if not frames:
            raise ValueError("Animation must contain at least one frame")
        self.frames = frames
        self.width = width
        self.height = height
        self.source_path = source_path
        self._frame_index = 0
        self._next_advance_ts = 0.0

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def ram_bytes(self) -> int:
        return sum(len(f.rgb565_normal) + len(f.rgb565_180) for f in self.frames)

    @property
    def avg_fps(self) -> float:
        total = sum(f.duration_s for f in self.frames)
        return len(self.frames) / total if total > 0 else 20.0

    def reset(self, now: float = 0.0) -> None:
        self._frame_index = 0
        self._next_advance_ts = now + self.frames[0].duration_s

    def step(self, now: float) -> Tuple[int, AnimationFrame]:
        """Advance playback clock and return `(frame_index, AnimationFrame)`."""
        if self._next_advance_ts <= 0.0:
            self._next_advance_ts = now + self.frames[self._frame_index].duration_s
            return self._frame_index, self.frames[self._frame_index]

        if len(self.frames) > 1 and now >= self._next_advance_ts:
            # Advance without drift while avoiding catch-up bursts after long pauses
            self._frame_index = (self._frame_index + 1) % len(self.frames)
            dur = self.frames[self._frame_index].duration_s
            self._next_advance_ts = max(now + dur * 0.5, self._next_advance_ts + dur)
            if now - self._next_advance_ts > 0.5:
                self._next_advance_ts = now + dur

        return self._frame_index, self.frames[self._frame_index]

    @staticmethod
    def _fit_on_black(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
        """Fit image cleanly inside (target_w, target_h) on pure #000000 background."""
        rgba = img.convert("RGBA")
        scale = min(target_w / max(1, rgba.width), target_h / max(1, rgba.height))
        new_w = max(1, int(round(rgba.width * scale)))
        new_h = max(1, int(round(rgba.height * scale)))
        if (new_w, new_h) != rgba.size:
            rgba = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)

        bg = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 255))
        ox = (target_w - new_w) // 2
        oy = (target_h - new_h) // 2
        bg.alpha_composite(rgba, (ox, oy))
        return bg.convert("RGB")

    @classmethod
    def from_gif(
        cls,
        path: Path,
        target_w: int,
        target_h: int,
        *,
        little_endian: bool = True,
        min_frame_s: float = 1.0 / 30.0,
    ) -> "PrebakedAnimation":
        frames: List[AnimationFrame] = []
        with Image.open(path) as im:
            for raw_frame in ImageSequence.Iterator(im):
                dur_ms = raw_frame.info.get("duration", 50)
                dur_s = max(min_frame_s, float(dur_ms) / 1000.0 if dur_ms and dur_ms > 0 else 0.05)
                fitted = cls._fit_on_black(raw_frame, target_w, target_h)
                buf_0 = pil_to_rgb565(fitted, little_endian=little_endian, rotate_180=False)
                buf_180 = pil_to_rgb565(fitted, little_endian=little_endian, rotate_180=True)
                frames.append(AnimationFrame(buf_0, buf_180, dur_s))

        anim = cls(frames, target_w, target_h, source_path=path)
        logger.info(
            "Pre-baked GIF '%s': %d frames @ %dx%d (%.1f KB in RAM)",
            path.name,
            anim.frame_count,
            target_w,
            target_h,
            anim.ram_bytes / 1024.0,
        )
        return anim

    @classmethod
    def from_spritesheet(
        cls,
        path: Path,
        cols: int,
        rows: int,
        target_w: int,
        target_h: int,
        *,
        fps: float = 20.0,
        little_endian: bool = True,
    ) -> "PrebakedAnimation":
        frames: List[AnimationFrame] = []
        dur_s = 1.0 / max(1.0, fps)
        with Image.open(path) as sheet:
            sheet_rgba = sheet.convert("RGBA")
            cell_w = sheet_rgba.width // max(1, cols)
            cell_h = sheet_rgba.height // max(1, rows)
            for r in range(rows):
                for c in range(cols):
                    crop = sheet_rgba.crop(
                        (c * cell_w, r * cell_h, (c + 1) * cell_w, (r + 1) * cell_h)
                    )
                    fitted = cls._fit_on_black(crop, target_w, target_h)
                    buf_0 = pil_to_rgb565(fitted, little_endian=little_endian, rotate_180=False)
                    buf_180 = pil_to_rgb565(fitted, little_endian=little_endian, rotate_180=True)
                    frames.append(AnimationFrame(buf_0, buf_180, dur_s))

        anim = cls(frames, target_w, target_h, source_path=path)
        logger.info(
            "Pre-baked sprite sheet '%s': %d frames @ %dx%d (%.1f KB in RAM)",
            path.name,
            anim.frame_count,
            target_w,
            target_h,
            anim.ram_bytes / 1024.0,
        )
        return anim

    @classmethod
    def load(
        cls,
        path: Path,
        target_w: int,
        target_h: int,
        *,
        sprite_cols: int = 1,
        sprite_rows: int = 1,
        sprite_fps: float = 20.0,
        little_endian: bool = True,
        max_fps: float = 30.0,
    ) -> "PrebakedAnimation":
        suffix = path.suffix.lower()
        if suffix in {".gif", ".webp"}:
            return cls.from_gif(
                path,
                target_w,
                target_h,
                little_endian=little_endian,
                min_frame_s=1.0 / max(1.0, max_fps),
            )
        return cls.from_spritesheet(
            path,
            cols=sprite_cols,
            rows=sprite_rows,
            target_w=target_w,
            target_h=target_h,
            fps=min(sprite_fps, max_fps),
            little_endian=little_endian,
        )
