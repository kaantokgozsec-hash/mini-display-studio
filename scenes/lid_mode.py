"""Lid Mode (Aesthetic): bounded pre-baked RGB565 animation + minimal 1-line status bar."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, Optional

from PIL import Image, ImageDraw

from renderer.animation import PrebakedAnimation
from renderer.dirty_rect import DirtyRect, DirtyRectRenderer
from .base import BaseScene, load_mono_font
from .telemetry import SystemTelemetry

logger = logging.getLogger(__name__)


class LidModeScene(BaseScene):
    """Plays a cropped/bounded looping GIF or sprite sheet on pure black with a tiny status bar."""

    scene_id = "lid"
    display_name = "Lid Mode (Aesthetic)"
    target_fps = 24.0

    def __init__(
        self,
        width: int,
        height: int,
        config: Dict[str, Any],
        project_root: Path,
        telemetry: SystemTelemetry,
    ) -> None:
        super().__init__(width, height, config, project_root, telemetry)

        self.anim_w = int(config.get("anim_width", 180))
        self.anim_h = int(config.get("anim_height", 180))
        anim_x = config.get("anim_x")
        anim_y = config.get("anim_y", 120)
        self.anim_x = (self.width - self.anim_w) // 2 if anim_x is None else int(anim_x)
        self.anim_y = int(anim_y)
        self.show_status_bar = bool(config.get("show_status_bar", True))
        self.max_fps = float(config.get("max_fps", 24.0))
        self.target_fps = self.max_fps

        self._font_status = load_mono_font(14, bold=False)
        self._font_fallback = load_mono_font(16, bold=True)
        self._animation: Optional[PrebakedAnimation] = None
        self._last_frame_idx: int = -1
        self._last_status_text: str = ""
        self._last_status_check: float = 0.0

        # Status bar bounded region at bottom
        self._status_rect = DirtyRect(0, self.height - 34, self.width, 34)

        self._load_animation()

    def _load_animation(self) -> None:
        raw_path = str(self.config.get("animation_path", "assets/default_anim.gif"))
        path = Path(raw_path)
        if not path.is_absolute():
            path = self.project_root / path

        if not path.exists():
            logger.warning("Lid Mode animation not found at %s", path)
            self._animation = None
            return

        try:
            self._animation = PrebakedAnimation.load(
                path,
                target_w=self.anim_w,
                target_h=self.anim_h,
                sprite_cols=int(self.config.get("sprite_cols", 1)),
                sprite_rows=int(self.config.get("sprite_rows", 1)),
                sprite_fps=float(self.config.get("sprite_fps", 20.0)),
                little_endian=True,
                max_fps=self.max_fps,
            )
            self.target_fps = min(self.max_fps, max(12.0, self._animation.avg_fps))
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to load Lid Mode animation '%s': %s", path, exc)
            self._animation = None

    def on_enter(self) -> None:
        self._last_frame_idx = -1
        self._last_status_text = ""
        self._last_status_check = 0.0
        if self._animation is not None:
            self._animation.reset(time.monotonic())

    def draw_static_base(self, canvas: Image.Image) -> None:
        draw = ImageDraw.Draw(canvas)
        # Pure black background so bounded animation blends seamlessly
        draw.rectangle((0, 0, self.width, self.height), fill=(0, 0, 0))

        if self.show_status_bar:
            divider_y = self._status_rect.y - 4
            draw.line((20, divider_y, self.width - 20, divider_y), fill=(28, 34, 44), width=1)

        if self._animation is None:
            draw.rectangle(
                (self.anim_x, self.anim_y, self.anim_x + self.anim_w, self.anim_y + self.anim_h),
                outline=(45, 55, 70),
                width=1,
            )
            draw.text(
                (self.width // 2, self.anim_y + self.anim_h // 2),
                "ADD GIF IN\nconfig.yaml",
                fill=(130, 145, 165),
                font=self._font_fallback,
                anchor="mm",
                align="center",
            )

        # Draw initial status bar directly onto static base so connect shows complete frame
        if self.show_status_bar:
            self._render_status_bar_to_canvas(canvas, self._format_status_text())

    def _format_status_text(self) -> str:
        stats = self.telemetry.read()
        clock = time.strftime("%H:%M")
        if stats.gpu_available:
            return f"{clock}  |  CPU {int(round(stats.cpu_percent)):2d}%  |  GPU {stats.gpu_temp_c:2d}°C"
        return f"{clock}  |  CPU {int(round(stats.cpu_percent)):2d}%  |  RAM {int(round(stats.ram_percent)):2d}%"

    def _render_status_bar_to_canvas(self, canvas: Image.Image, text: str) -> None:
        draw = ImageDraw.Draw(canvas)
        r = self._status_rect
        draw.rectangle((r.x, r.y, r.x2, r.y2), fill=(0, 0, 0))
        draw.text(
            (self.width // 2, r.y + r.h // 2),
            text,
            fill=(155, 175, 195),
            font=self._font_status,
            anchor="mm",
        )
        self._last_status_text = text

    def update(
        self,
        canvas: Image.Image,
        renderer: DirtyRectRenderer,
        now: float,
    ) -> None:
        # 1) Fast-path zero-conversion pre-baked RGB565 animation transfer
        if self._animation is not None:
            frame_idx, frame = self._animation.step(now)
            if frame_idx != self._last_frame_idx:
                rot = renderer.connection.rotation
                # 0 and 180 deg buffers are pre-rotated; 90/270 rotate on the fly in send_bitmap
                if rot == 180:
                    payload, pre_rotated = frame.rgb565_180, True
                else:
                    payload, pre_rotated = frame.rgb565_normal, rot == 0
                renderer.present_prebaked_rgb565(
                    self.anim_x,
                    self.anim_y,
                    self._animation.width,
                    self._animation.height,
                    payload,
                    already_rotated=pre_rotated,
                )
                self._last_frame_idx = frame_idx

        # 2) Minimal 1-line status bar at bottom (updated at most 1x/sec, only if text changed)
        if self.show_status_bar and (now - self._last_status_check) >= 1.0:
            self._last_status_check = now
            text = self._format_status_text()
            if text != self._last_status_text:
                self._render_status_bar_to_canvas(canvas, text)
                renderer.present(canvas, explicit_rects=[self._status_rect])
