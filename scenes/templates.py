"""Orientation-aware (320x480 Vertical & 480x320 Horizontal) template renderers."""

from __future__ import annotations

import math
import time
from typing import Any, List, Optional, Tuple

from PIL import Image, ImageDraw

from core.storage import TemplatePreset
from driver.connection import DisplayConnection
from scenes.base import load_mono_font
from scenes.telemetry import SystemStats


def parse_hex_color(value: str, fallback: Tuple[int, int, int] = (232, 108, 44)) -> Tuple[int, int, int]:
    s = value.strip().lstrip("#").upper()
    # Automatically modernize legacy factory neon defaults into Matte Graphite hardware accents
    if s == "00E5FF":
        return (232, 108, 44)  # Signal Orange
    if s == "9D7BFF":
        return (236, 236, 242)  # Studio Ivory
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def _temp_color(temp_c: int) -> Tuple[int, int, int]:
    if temp_c >= 82:
        return (224, 86, 96)
    if temp_c >= 68:
        return (224, 164, 59)
    return (52, 204, 128)


def _load_color(pct: float, accent: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if pct >= 88:
        return (224, 86, 96)
    if pct >= 70:
        return (224, 164, 59)
    return accent


BG = (10, 10, 12)
CARD_BG = (20, 20, 24)
CARD_BORDER = (40, 40, 48)
LABEL_FG = (124, 124, 136)
VALUE_FG = (244, 244, 247)
BAR_BG = (32, 32, 38)


def _draw_card(draw: ImageDraw.ImageDraw, x1: int, y1: int, x2: int, y2: int) -> None:
    draw.rounded_rectangle(
        (x1, y1, x2, y2),
        radius=10,
        fill=CARD_BG,
        outline=CARD_BORDER,
        width=1,
    )


def _draw_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    pct: float,
    fill_color: Tuple[int, int, int],
) -> None:
    draw.rounded_rectangle((x, y, x + w, y + h), radius=4, fill=BAR_BG)
    clamped = max(0.0, min(100.0, pct))
    fill_w = int(round((w * clamped) / 100.0))
    if fill_w >= 4:
        draw.rounded_rectangle((x, y, x + fill_w, y + h), radius=4, fill=fill_color)


# =====================================================================
# HUD TELEMETRY TEMPLATE (Vertical 320x480 + Horizontal 480x320)
# =====================================================================


def draw_hud_base(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> None:
    w, h = canvas.size
    is_horiz = w > h
    accent = parse_hex_color(preset.accent_color)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, w, h), fill=BG)

    f_title = load_mono_font(13, bold=True)
    f_label = load_mono_font(12, bold=True)
    f_small = load_mono_font(12, bold=False)

    draw.text((16, 12), preset.title[:22], fill=accent, font=f_title)
    draw.line((16, 36, w - 16, 36), fill=CARD_BORDER, width=1)

    gpu_title = stats.gpu_name[:18] if stats.gpu_available else "GPU N/A"

    if not is_horiz:
        # Vertical 320x480 stacked 3-card layout
        _draw_card(draw, 14, 48, w - 14, 208)
        draw.text((28, 60), f"GPU  {gpu_title}", fill=LABEL_FG, font=f_label)
        draw.text((28, 138), "LOAD", fill=LABEL_FG, font=f_small)
        draw.text((28, 172), "VRAM", fill=LABEL_FG, font=f_small)

        _draw_card(draw, 14, 222, w - 14, 340)
        draw.text((28, 234), "CPU PROCESSOR", fill=LABEL_FG, font=f_label)

        _draw_card(draw, 14, 354, w - 14, 466)
        draw.text((28, 366), "SYSTEM MEMORY", fill=LABEL_FG, font=f_label)
    else:
        # Horizontal 480x320 sleek 2-column layout (Left: GPU, Right: CPU + RAM)
        _draw_card(draw, 14, 48, 236, h - 14)
        draw.text((26, 60), f"GPU {gpu_title[:15]}", fill=LABEL_FG, font=f_label)
        draw.text((26, 176), "GPU LOAD", fill=LABEL_FG, font=f_small)
        draw.text((26, 232), "VRAM", fill=LABEL_FG, font=f_small)

        _draw_card(draw, 248, 48, w - 14, 174)
        draw.text((260, 60), "CPU PROCESSOR", fill=LABEL_FG, font=f_label)

        _draw_card(draw, 248, 186, w - 14, h - 14)
        draw.text((260, 198), "SYSTEM MEMORY", fill=LABEL_FG, font=f_label)

    draw_hud_dynamic(canvas, preset, stats)


def draw_hud_dynamic(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> Tuple[Any, ...]:
    w, h = canvas.size
    is_horiz = w > h
    accent = parse_hex_color(preset.accent_color)
    clock_str = time.strftime("%H:%M:%S" if preset.show_seconds else "%H:%M")

    cpu_int = int(round(stats.cpu_percent))
    ram_int = int(round(stats.ram_percent))
    vram_pct = (
        (stats.gpu_vram_used_gb / stats.gpu_vram_total_gb) * 100.0
        if stats.gpu_vram_total_gb > 0
        else 0.0
    )

    draw = ImageDraw.Draw(canvas)
    f_clock = load_mono_font(14, bold=True)
    f_big = load_mono_font(38 if not is_horiz else 34, bold=True)
    f_med = load_mono_font(19, bold=True)
    f_small = load_mono_font(13, bold=False)

    # Header clock
    draw.rectangle((w - 110, 8, w - 14, 32), fill=BG)
    draw.text((w - 16, 11), clock_str, fill=VALUE_FG, font=f_clock, anchor="ra")

    cpu_col = _load_color(cpu_int, accent)
    ram_col = _load_color(ram_int, (218, 218, 226))

    if not is_horiz:
        # Vertical GPU card
        draw.rectangle((26, 80, w - 26, 132), fill=CARD_BG)
        if stats.gpu_available:
            draw.text((28, 82), f"{stats.gpu_temp_c:2d}°C", fill=_temp_color(stats.gpu_temp_c), font=f_big)
            draw.text((w - 28, 86), f"{stats.gpu_load_percent:3d}%", fill=_load_color(stats.gpu_load_percent, accent), font=f_med, anchor="ra")
            if stats.gpu_power_w > 0:
                draw.text((w - 28, 112), f"{stats.gpu_power_w:4.1f}W", fill=LABEL_FG, font=f_small, anchor="ra")
        else:
            draw.text((28, 84), "--°C", fill=LABEL_FG, font=f_big)

        draw.rectangle((74, 139, w - 26, 155), fill=CARD_BG)
        _draw_bar(draw, 76, 140, w - 104, 12, stats.gpu_load_percent if stats.gpu_available else 0, _load_color(stats.gpu_load_percent, accent))

        draw.rectangle((74, 171, w - 26, 196), fill=CARD_BG)
        _draw_bar(draw, 76, 174, 128, 12, vram_pct, (186, 188, 198))
        vram_txt = f"{stats.gpu_vram_used_gb:.1f}/{stats.gpu_vram_total_gb:.0f}G" if stats.gpu_available else "N/A"
        draw.text((w - 28, 172), vram_txt, fill=VALUE_FG, font=f_small, anchor="ra")

        # Vertical CPU
        draw.rectangle((26, 254, w - 26, 302), fill=CARD_BG)
        draw.text((28, 254), f"{cpu_int:3d}%", fill=cpu_col, font=f_big)
        if stats.cpu_freq_ghz > 0:
            draw.text((w - 28, 272), f"{stats.cpu_freq_ghz:.2f} GHz", fill=LABEL_FG, font=f_small, anchor="ra")
        draw.rectangle((26, 310, w - 26, 326), fill=CARD_BG)
        _draw_bar(draw, 28, 312, w - 56, 12, cpu_int, cpu_col)

        # Vertical RAM
        draw.rectangle((26, 386, w - 26, 432), fill=CARD_BG)
        draw.text((28, 386), f"{ram_int:3d}%", fill=ram_col, font=f_big)
        draw.text((w - 28, 402), f"{stats.ram_used_gb:.1f}/{stats.ram_total_gb:.0f} GB", fill=VALUE_FG, font=f_small, anchor="ra")
        draw.rectangle((26, 438, w - 26, 454), fill=CARD_BG)
        _draw_bar(draw, 28, 440, w - 56, 12, ram_int, ram_col)
    else:
        # Horizontal Left Column: GPU
        draw.rectangle((24, 84, 226, 166), fill=CARD_BG)
        if stats.gpu_available:
            draw.text((26, 86), f"{stats.gpu_temp_c:2d}°C", fill=_temp_color(stats.gpu_temp_c), font=load_mono_font(42, bold=True))
            draw.text((222, 138), f"{stats.gpu_power_w:4.1f}W" if stats.gpu_power_w > 0 else "", fill=LABEL_FG, font=f_small, anchor="ra")
            draw.text((26, 138), f"LOAD {stats.gpu_load_percent:3d}%", fill=_load_color(stats.gpu_load_percent, accent), font=f_small)
        else:
            draw.text((26, 86), "--°C", fill=LABEL_FG, font=load_mono_font(42, bold=True))

        draw.rectangle((24, 196, 226, 214), fill=CARD_BG)
        _draw_bar(draw, 26, 198, 198, 12, stats.gpu_load_percent if stats.gpu_available else 0, _load_color(stats.gpu_load_percent, accent))

        draw.rectangle((24, 250, 226, 294), fill=CARD_BG)
        _draw_bar(draw, 26, 252, 198, 12, vram_pct, (186, 188, 198))
        vram_txt = f"{stats.gpu_vram_used_gb:.1f} / {stats.gpu_vram_total_gb:.0f} GB" if stats.gpu_available else "N/A"
        draw.text((222, 272), vram_txt, fill=VALUE_FG, font=f_small, anchor="ra")

        # Horizontal Right-Top: CPU
        draw.rectangle((258, 82, w - 24, 132), fill=CARD_BG)
        draw.text((260, 82), f"{cpu_int:3d}%", fill=cpu_col, font=f_big)
        if stats.cpu_freq_ghz > 0:
            draw.text((w - 26, 100), f"{stats.cpu_freq_ghz:.2f}G", fill=LABEL_FG, font=f_small, anchor="ra")
        draw.rectangle((258, 142, w - 24, 158), fill=CARD_BG)
        _draw_bar(draw, 260, 144, w - 286, 12, cpu_int, cpu_col)

        # Horizontal Right-Bottom: RAM
        draw.rectangle((258, 220, w - 24, 268), fill=CARD_BG)
        draw.text((260, 220), f"{ram_int:3d}%", fill=ram_col, font=f_big)
        draw.text((w - 26, 236), f"{stats.ram_used_gb:.1f}/{stats.ram_total_gb:.0f}G", fill=VALUE_FG, font=f_small, anchor="ra")
        draw.rectangle((258, 276, w - 24, 294), fill=CARD_BG)
        _draw_bar(draw, 260, 278, w - 286, 12, ram_int, ram_col)

    return (
        clock_str,
        cpu_int,
        round(stats.cpu_freq_ghz, 2),
        ram_int,
        round(stats.ram_used_gb, 1),
        stats.gpu_temp_c,
        stats.gpu_load_percent,
        round(stats.gpu_vram_used_gb, 1),
        round(stats.gpu_power_w, 1),
    )


# =====================================================================
# MINIMAL NEON CLOCK TEMPLATE (Vertical 320x480 + Horizontal 480x320)
# =====================================================================


def draw_clock_base(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> None:
    w, h = canvas.size
    accent = parse_hex_color(preset.accent_color, (232, 108, 44))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, w, h), fill=(8, 8, 10))

    # Subtle framing border
    draw.rounded_rectangle((12, 12, w - 12, h - 12), radius=10, outline=CARD_BORDER, width=1)
    # Top accent pill
    draw.line((w // 2 - 48, 26, w // 2 + 48, 26), fill=accent, width=3)
    f_title = load_mono_font(13, bold=True)
    draw.text((w // 2, 46), preset.title.upper()[:24], fill=LABEL_FG, font=f_title, anchor="mm")

    # Bottom status divider
    draw.line((28, h - 54, w - 28, h - 54), fill=CARD_BORDER, width=1)
    draw_clock_dynamic(canvas, preset, stats)


def draw_clock_dynamic(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> Tuple[Any, ...]:
    w, h = canvas.size
    is_horiz = w > h
    accent = parse_hex_color(preset.accent_color, (232, 108, 44))
    draw = ImageDraw.Draw(canvas)

    hm = time.strftime("%H:%M" if preset.use_24h else "%I:%M")
    sec = time.strftime(":%S") if preset.show_seconds else ""
    ampm = "" if preset.use_24h else time.strftime(" %p")
    date_str = time.strftime("%A, %d %b %Y").upper()

    cy = h // 2 - (10 if is_horiz else 20)
    f_hm = load_mono_font(78 if is_horiz else 66, bold=True)
    f_sec = load_mono_font(26 if is_horiz else 22, bold=True)
    f_date = load_mono_font(14, bold=False)
    f_foot = load_mono_font(14, bold=False)

    # Clear time box
    draw.rectangle((20, cy - 52, w - 20, cy + 72), fill=(8, 8, 10))
    draw.text((w // 2, cy - 8), hm, fill=VALUE_FG, font=f_hm, anchor="mm")
    if sec or ampm:
        draw.text((w // 2, cy + 40), f"{sec.lstrip(':')}{ampm}".strip(), fill=accent, font=f_sec, anchor="mm")

    # Date line
    date_y = cy + 66 if is_horiz else cy + 84
    draw.rectangle((20, date_y - 12, w - 20, date_y + 12), fill=(8, 8, 10))
    draw.text((w // 2, date_y), date_str, fill=LABEL_FG, font=f_date, anchor="mm")

    # Footer telemetry line
    cpu_int = int(round(stats.cpu_percent))
    ram_int = int(round(stats.ram_percent))
    if preset.show_gpu and stats.gpu_available:
        foot = f"CPU {cpu_int:2d}%  |  RAM {ram_int:2d}%  |  GPU {stats.gpu_temp_c:2d}°C"
    else:
        foot = f"CPU {cpu_int:2d}%  |  RAM {ram_int:2d}% ({stats.ram_used_gb:.1f}G)"

    draw.rectangle((20, h - 46, w - 20, h - 20), fill=(8, 8, 10))
    draw.text((w // 2, h - 33), foot, fill=(176, 176, 186), font=f_foot, anchor="mm")

    return (hm, sec, date_str, foot)


def render_template_base(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> None:
    if preset.template_type == "clock":
        draw_clock_base(canvas, preset, stats)
    elif preset.template_type == "visualizer":
        draw_visualizer_base(canvas, preset, stats)
    else:
        draw_hud_base(canvas, preset, stats)


def render_template_dynamic(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> Tuple[Any, ...]:
    if preset.template_type == "clock":
        return draw_clock_dynamic(canvas, preset, stats)
    return draw_hud_dynamic(canvas, preset, stats)


# =====================================================================
# HARDWARE FAST-FILL FULL-SCREEN NEON VISUALIZER (CMD 0x88 — 25-30+ FPS!)
# =====================================================================


def draw_visualizer_base(canvas: Image.Image, preset: TemplatePreset, stats: SystemStats) -> None:
    w, h = canvas.size
    accent = parse_hex_color(preset.accent_color, (232, 108, 44))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, w, h), fill=(10, 10, 12))
    draw.text((16, 12), preset.title.upper()[:22], fill=accent, font=load_mono_font(13, bold=True))
    draw.line((16, 36, w - 16, 36), fill=CARD_BORDER, width=1)
    # Bottom telemetry bar placeholder
    draw.line((16, h - 34, w - 16, h - 34), fill=CARD_BORDER, width=1)


class HardwareNeonVisualizer:
    """Full-screen edge-to-edge 25-30 FPS hardware bar visualizer using 12-byte CMD 0x88 fills."""

    VIZ_BG = (10, 10, 12)

    def __init__(self) -> None:
        self._prev_heights: List[int] = []
        self._num_bars = 16
        self._last_size: Tuple[int, int] = (0, 0)
        self._last_footer_ts: float = 0.0

    def reset(self) -> None:
        self._prev_heights = []
        self._last_size = (0, 0)
        self._last_footer_ts = 0.0

    @staticmethod
    def _bar_color(idx: int, total: int, accent: Tuple[int, int, int]) -> Tuple[int, int, int]:
        ratio = idx / max(1, total - 1)
        # Warm tactile sweep from Signal Orange -> Studio Tungsten Ivory
        r = int(accent[0] * (1.0 - ratio) + 236 * ratio)
        g = int(accent[1] * (1.0 - ratio) + 228 * ratio)
        b = int(accent[2] * (1.0 - ratio) + 216 * ratio)
        return (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))

    def step(
        self,
        canvas: Image.Image,
        connection: DisplayConnection,
        preset: TemplatePreset,
        stats: SystemStats,
        now: float,
    ) -> int:
        """Update only changed bar slices using 12-byte hardware fill_rect commands!"""
        w, h = canvas.size
        is_horiz = w > h
        num_bars = 20 if is_horiz else 14
        if (w, h) != self._last_size or len(self._prev_heights) != num_bars:
            self._prev_heights = [0] * num_bars
            self._last_size = (w, h)

        top_y = 46
        bottom_y = h - 42
        max_h = max(40, bottom_y - top_y)
        margin_x = 16
        gap = 6
        usable_w = w - 2 * margin_x
        bar_w = max(6, (usable_w - (num_bars - 1) * gap) // num_bars)
        start_x = (w - (num_bars * bar_w + (num_bars - 1) * gap)) // 2

        accent = parse_hex_color(preset.accent_color, (0, 229, 255))
        # Blend live CPU + GPU load into energy level so bars react to system activity
        sys_energy = 0.35 + 0.65 * max(
            stats.cpu_percent / 100.0,
            (stats.gpu_load_percent / 100.0) if stats.gpu_available else 0.0,
        )

        draw = ImageDraw.Draw(canvas)
        ops = 0
        for i in range(num_bars):
            wave = (
                0.50
                + 0.28 * math.sin(now * 4.4 + i * 0.52)
                + 0.16 * math.cos(now * 7.1 - i * 0.85)
                + 0.06 * math.sin(now * 11.3 + i * 1.4)
            )
            target_h = int(max(12, min(max_h, wave * sys_energy * max_h)))
            # Snap to 4px steps so tiny 1px jitter doesn't waste commands
            target_h = (target_h // 4) * 4
            prev_h = self._prev_heights[i]
            if target_h == prev_h:
                continue

            bx = start_x + i * (bar_w + gap)
            col = self._bar_color(i, num_bars, accent)

            if target_h > prev_h:
                # Bar grew upward -> fill ONLY the new top segment!
                seg_y = bottom_y - target_h
                seg_h = target_h - prev_h
                draw.rectangle((bx, seg_y, bx + bar_w - 1, seg_y + seg_h - 1), fill=col)
                if connection.is_connected:
                    connection.fill_rect(bx, seg_y, bar_w, seg_h, col)
            else:
                # Bar shrank -> erase ONLY the vacated top segment!
                seg_y = bottom_y - prev_h
                seg_h = prev_h - target_h
                draw.rectangle((bx, seg_y, bx + bar_w - 1, seg_y + seg_h - 1), fill=self.VIZ_BG)
                if connection.is_connected:
                    connection.fill_rect(bx, seg_y, bar_w, seg_h, self.VIZ_BG)

            self._prev_heights[i] = target_h
            ops += 1

        return ops
