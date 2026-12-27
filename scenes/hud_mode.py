"""HUD Mode (Telemetry): crisp dark monospace system monitor using dirty-rect updates."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageDraw

from renderer.dirty_rect import DirtyRectRenderer
from .base import BaseScene, load_mono_font
from .telemetry import SystemStats, SystemTelemetry


def _parse_hex_color(value: str, fallback: Tuple[int, int, int]) -> Tuple[int, int, int]:
    s = value.strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _temp_color(temp_c: int) -> Tuple[int, int, int]:
    if temp_c >= 82:
        return (255, 72, 88)
    if temp_c >= 68:
        return (255, 184, 64)
    return (64, 232, 160)


def _load_color(pct: float, accent: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if pct >= 88:
        return (255, 72, 88)
    if pct >= 70:
        return (255, 184, 64)
    return accent


class HudModeScene(BaseScene):
    """Live Windows CPU / RAM / NVIDIA RTX GPU telemetry HUD with partial-region updates."""

    scene_id = "hud"
    display_name = "HUD Mode (Telemetry)"
    target_fps = 4.0

    BG = (8, 11, 16)
    CARD_BG = (16, 21, 30)
    CARD_BORDER = (34, 43, 58)
    LABEL_FG = (128, 146, 170)
    VALUE_FG = (238, 244, 252)
    BAR_BG = (28, 36, 48)

    def __init__(
        self,
        width: int,
        height: int,
        config: Dict[str, Any],
        project_root: Path,
        telemetry: SystemTelemetry,
    ) -> None:
        super().__init__(width, height, config, project_root, telemetry)
        self.update_interval_s = max(0.25, float(config.get("update_interval_s", 0.5)))
        self.accent = _parse_hex_color(str(config.get("accent_color", "#00E5FF")), (0, 229, 255))
        font_path = config.get("font_path")

        self._font_title = load_mono_font(13, bold=True, font_path=font_path)
        self._font_clock = load_mono_font(15, bold=True, font_path=font_path)
        self._font_label = load_mono_font(12, bold=True, font_path=font_path)
        self._font_big = load_mono_font(38, bold=True, font_path=font_path)
        self._font_med = load_mono_font(20, bold=True, font_path=font_path)
        self._font_small = load_mono_font(13, bold=False, font_path=font_path)

        self._last_update_ts = 0.0
        self._last_render_key: Optional[Tuple[Any, ...]] = None

    def on_enter(self) -> None:
        self._last_update_ts = 0.0
        self._last_render_key = None

    def draw_static_base(self, canvas: Image.Image) -> None:
        draw = ImageDraw.Draw(canvas)
        stats = self.telemetry.read(force=True)

        # Background
        draw.rectangle((0, 0, self.width, self.height), fill=self.BG)

        # Header bar
        draw.text((16, 14), "SYSTEM HUD", fill=self.accent, font=self._font_title)
        draw.line((16, 38, self.width - 16, 38), fill=self.CARD_BORDER, width=1)

        # Card 1: GPU (NVIDIA RTX) — y: 50..210
        self._draw_card(draw, 14, 50, self.width - 14, 210)
        gpu_title = stats.gpu_name[:22] if stats.gpu_available else "GPU (UNAVAILABLE)"
        draw.text((28, 62), f"GPU  {gpu_title}", fill=self.LABEL_FG, font=self._font_label)
        draw.text((28, 140), "LOAD", fill=self.LABEL_FG, font=self._font_small)
        draw.text((28, 174), "VRAM", fill=self.LABEL_FG, font=self._font_small)

        # Card 2: CPU — y: 224..342
        self._draw_card(draw, 14, 224, self.width - 14, 342)
        draw.text((28, 236), "CPU PROCESSOR", fill=self.LABEL_FG, font=self._font_label)

        # Card 3: RAM — y: 356..466
        self._draw_card(draw, 14, 356, self.width - 14, 466)
        draw.text((28, 368), "SYSTEM MEMORY", fill=self.LABEL_FG, font=self._font_label)

        # Paint initial dynamic values onto static base so first full frame is complete
        self._paint_dynamic_widgets(canvas, stats, time.strftime("%H:%M:%S"))

    def _draw_card(self, draw: ImageDraw.ImageDraw, x1: int, y1: int, x2: int, y2: int) -> None:
        draw.rounded_rectangle(
            (x1, y1, x2, y2),
            radius=10,
            fill=self.CARD_BG,
            outline=self.CARD_BORDER,
            width=1,
        )

    def _draw_bar(
        self,
        draw: ImageDraw.ImageDraw,
        x: int,
        y: int,
        w: int,
        h: int,
        pct: float,
        fill_color: Tuple[int, int, int],
    ) -> None:
        draw.rounded_rectangle((x, y, x + w, y + h), radius=4, fill=self.BAR_BG)
        clamped = max(0.0, min(100.0, pct))
        fill_w = int(round((w * clamped) / 100.0))
        if fill_w >= 4:
            draw.rounded_rectangle((x, y, x + fill_w, y + h), radius=4, fill=fill_color)

    def _paint_dynamic_widgets(
        self,
        canvas: Image.Image,
        stats: SystemStats,
        clock_str: str,
    ) -> None:
        draw = ImageDraw.Draw(canvas)

        # 1) Header clock box (top-right)
        draw.rectangle((210, 10, 306, 33), fill=self.BG)
        draw.text((304, 13), clock_str, fill=self.VALUE_FG, font=self._font_clock, anchor="ra")

        # 2) GPU temp + load + power + VRAM
        # Clear only dynamic boxes inside GPU card
        draw.rectangle((26, 82, 294, 134), fill=self.CARD_BG)
        if stats.gpu_available:
            t_col = _temp_color(stats.gpu_temp_c)
            draw.text((28, 84), f"{stats.gpu_temp_c:2d}°C", fill=t_col, font=self._font_big)
            l_col = _load_color(stats.gpu_load_percent, self.accent)
            draw.text(
                (292, 88),
                f"{stats.gpu_load_percent:3d}%",
                fill=l_col,
                font=self._font_med,
                anchor="ra",
            )
            if stats.gpu_power_w > 0:
                draw.text(
                    (292, 114),
                    f"{stats.gpu_power_w:4.1f}W",
                    fill=self.LABEL_FG,
                    font=self._font_small,
                    anchor="ra",
                )
        else:
            draw.text((28, 86), "--°C", fill=self.LABEL_FG, font=self._font_big)

        # GPU load bar
        draw.rectangle((74, 141, 294, 157), fill=self.CARD_BG)
        self._draw_bar(
            draw,
            76,
            142,
            216,
            12,
            stats.gpu_load_percent if stats.gpu_available else 0,
            _load_color(stats.gpu_load_percent, self.accent),
        )

        # GPU VRAM bar + text
        vram_pct = (
            (stats.gpu_vram_used_gb / stats.gpu_vram_total_gb) * 100.0
            if stats.gpu_vram_total_gb > 0
            else 0.0
        )
        draw.rectangle((74, 173, 294, 198), fill=self.CARD_BG)
        self._draw_bar(draw, 76, 176, 130, 12, vram_pct, (130, 110, 255))
        vram_txt = (
            f"{stats.gpu_vram_used_gb:.1f}/{stats.gpu_vram_total_gb:.0f}G"
            if stats.gpu_available
            else "N/A"
        )
        draw.text((292, 174), vram_txt, fill=self.VALUE_FG, font=self._font_small, anchor="ra")

        # 3) CPU card dynamic widgets
        cpu_int = int(round(stats.cpu_percent))
        cpu_col = _load_color(cpu_int, self.accent)
        draw.rectangle((26, 256, 294, 304), fill=self.CARD_BG)
        draw.text((28, 256), f"{cpu_int:3d}%", fill=cpu_col, font=self._font_big)
        if stats.cpu_freq_ghz > 0:
            draw.text(
                (292, 274),
                f"{stats.cpu_freq_ghz:.2f} GHz",
                fill=self.LABEL_FG,
                font=self._font_small,
                anchor="ra",
            )
        draw.rectangle((26, 312, 294, 328), fill=self.CARD_BG)
        self._draw_bar(draw, 28, 314, 264, 12, cpu_int, cpu_col)

        # 4) RAM card dynamic widgets
        ram_int = int(round(stats.ram_percent))
        ram_col = _load_color(ram_int, (82, 210, 255))
        draw.rectangle((26, 388, 294, 434), fill=self.CARD_BG)
        draw.text((28, 388), f"{ram_int:3d}%", fill=ram_col, font=self._font_big)
        draw.text(
            (292, 404),
            f"{stats.ram_used_gb:.1f}/{stats.ram_total_gb:.0f} GB",
            fill=self.VALUE_FG,
            font=self._font_small,
            anchor="ra",
        )
        draw.rectangle((26, 440, 294, 456), fill=self.CARD_BG)
        self._draw_bar(draw, 28, 442, 264, 12, ram_int, ram_col)

    def update(
        self,
        canvas: Image.Image,
        renderer: DirtyRectRenderer,
        now: float,
    ) -> None:
        if (now - self._last_update_ts) < self.update_interval_s:
            return
        self._last_update_ts = now

        stats = self.telemetry.read()
        clock_str = time.strftime("%H:%M:%S")
        key = (
            clock_str,
            int(round(stats.cpu_percent)),
            round(stats.cpu_freq_ghz, 2),
            int(round(stats.ram_percent)),
            round(stats.ram_used_gb, 1),
            stats.gpu_temp_c,
            stats.gpu_load_percent,
            round(stats.gpu_vram_used_gb, 1),
            round(stats.gpu_power_w, 1),
        )
        if key == self._last_render_key:
            return
        self._last_render_key = key

        self._paint_dynamic_widgets(canvas, stats, clock_str)
        # DirtyRectRenderer diffs against shadow buffer and transmits ONLY changed bounding boxes!
        renderer.present(canvas)
