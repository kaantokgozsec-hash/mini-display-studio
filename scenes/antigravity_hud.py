"""High-craft Vertical (320x480) & Horizontal (480x320) Antigravity Live Activity & Task-Done HUD."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from core.antigravity_watcher import AgySnapshot, AgyState
from driver.connection import DisplayConnection
from scenes.base import load_mono_font
from scenes.claude_mascot import CLAUDE_ORANGE, MascotAnimator, mascot_size, walking_state
from scenes.telemetry import SystemStats

_WIN_SANS_BOLD = (
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/seguisb.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)
_WIN_SANS_REG = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


@lru_cache(maxsize=48)
def load_ui_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path_str in (_WIN_SANS_BOLD if bold else _WIN_SANS_REG):
        if Path(path_str).exists():
            try:
                return ImageFont.truetype(path_str, size=size)
            except OSError:
                continue
    return load_mono_font(size, bold=bold)


# Palette — Matte Obsidian Hardware Instrument + Signal Orange (zero neon/purple)
BG_WORK = (10, 10, 12)
CARD_BG = (20, 20, 24)
CARD_BG_DEEP = (15, 15, 18)
CARD_BORDER = (40, 40, 48)
CYAN = (232, 108, 44)       # Primary Signal Orange hardware accent (#E86C2C)
CYAN_DIM = (52, 26, 15)     # Subtle warm backing for WORKING pill
VIOLET = (132, 56, 22)      # Deep warm amber tail for 20 FPS scanner comet
EMERALD = (52, 204, 128)    # Calm studio emerald for TASK COMPLETE
EMERALD_DARK = (15, 42, 28)
BG_DONE = (9, 17, 13)
AMBER = (224, 164, 59)
CORAL = (218, 86, 96)
TEXT_HI = (244, 244, 247)
TEXT_MID = (178, 178, 188)
TEXT_DIM = (114, 114, 126)
TRACK_BG = (30, 30, 36)


@dataclass(frozen=True)
class HudTheme:
    """Branding for the agent activity HUD (Antigravity, Claude Code, ...)."""

    name: str = "Antigravity"
    brand: str = "ANTIGRAVITY"
    accent: Tuple[int, int, int] = CYAN
    accent_dim: Tuple[int, int, int] = CYAN_DIM
    tail: Tuple[int, int, int] = VIOLET
    mascot: bool = False


ANTIGRAVITY_THEME = HudTheme()
CLAUDE_THEME = HudTheme(
    name="Claude",
    brand="CLAUDE CODE",
    accent=CLAUDE_ORANGE,
    accent_dim=(54, 28, 20),
    tail=(120, 58, 40),
    mascot=True,
)

_BADGE_COLORS = {
    "RUN": (38, 38, 46),
    "EDIT": (38, 38, 46),
    "WRITE": (38, 38, 46),
    "READ": (34, 34, 40),
    "WEB": (38, 38, 46),
    "AGENT": (44, 44, 52),
    "THINK": (34, 34, 40),
    "ASK": (54, 38, 20),
    "ERR": (175, 56, 66),
}


def _fmt_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    m, s = divmod(sec, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> List[str]:
    if not text:
        return []
    words = text.split()
    lines: List[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip()
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
                cur = w
            else:
                # Word itself is wider than max_width -> hard clip
                clipped = w
                while len(clipped) > 2:
                    b = draw.textbbox((0, 0), clipped + "…", font=font)
                    if (b[2] - b[0]) <= max_width:
                        break
                    clipped = clipped[:-1]
                lines.append(clipped + "…")
                cur = ""
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and words:
        # Ensure last line fits cleanly with ellipsis if truncated
        joined = " ".join(lines)
        if len(joined) + 2 < len(text):
            last = lines[-1]
            while len(last) > 2:
                b = draw.textbbox((0, 0), last + "…", font=font)
                if (b[2] - b[0]) <= max_width:
                    break
                last = last[:-1]
            if not last.endswith("…"):
                lines[-1] = last.rstrip() + "…"
    return lines


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    bg: Tuple[int, int, int],
    fg: Tuple[int, int, int],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    pad_x: int = 8,
    pad_y: int = 3,
) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    w = tw + pad_x * 2
    h = th + pad_y * 2 + 2
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=bg)
    draw.text((x + w // 2, y + h // 2), text, fill=fg, font=font, anchor="mm")
    return w


class AntigravityHudRenderer:
    """Renders Antigravity WORKING / DONE / READY / OFFLINE states + 20 FPS CMD 0x88 pulse bar."""

    SCAN_Y = 40
    SCAN_H = 4

    def __init__(self, theme: HudTheme = ANTIGRAVITY_THEME) -> None:
        self.theme = theme
        self.mascot = MascotAnimator()
        self._last_content_key: Optional[Tuple[Any, ...]] = None
        self._last_scan_x: int = -1
        self._last_scan_w: int = 0
        self._last_size: Tuple[int, int] = (0, 0)

    def reset(self) -> None:
        self.mascot.clear()
        self._last_content_key = None
        self._last_scan_x = -1
        self._last_scan_w = 0
        self._last_size = (0, 0)

    def content_key(self, snap: AgySnapshot, stats: SystemStats) -> Tuple[Any, ...]:
        steps_key = tuple((s.title, s.status) for s in snap.steps)
        feed_key = tuple((f.badge, f.text, f.is_error) for f in snap.feed[-4:])
        return (
            snap.state,
            snap.user_task,
            snap.focus_text,
            snap.active_tool_badge,
            snap.active_tool_label,
            snap.active_detail,
            steps_key,
            feed_key,
            snap.final_summary,
            int(snap.elapsed_s),
            int(snap.done_remaining_s),
            snap.tool_calls_in_turn,
            int(round(stats.cpu_percent)) // 2,
            stats.gpu_temp_c,
            time.strftime("%H:%M"),
        )

    def draw_frame(
        self,
        canvas: Image.Image,
        snap: AgySnapshot,
        stats: SystemStats,
    ) -> None:
        self.mascot.clear()
        if snap.state == AgyState.DONE:
            self._draw_done(canvas, snap, stats)
        elif snap.state == AgyState.WORKING:
            self._draw_working(canvas, snap, stats)
        else:
            self._draw_standby(canvas, snap, stats)

    def step_hw_scanner(
        self,
        canvas: Image.Image,
        connection: DisplayConnection,
        snap: AgySnapshot,
        now: float,
    ) -> bool:
        """20 FPS hardware-accelerated CMD 0x88 glowing scanner bar (uses ~36 bytes/frame!)."""
        if snap.state not in (AgyState.WORKING, AgyState.DONE):
            return False

        mascot_changed = False
        if self.mascot.placed:
            mstep, blink, happy = walking_state(
                now, working=snap.state == AgyState.WORKING, done=snap.state == AgyState.DONE
            )
            mascot_changed = self.mascot.step(canvas, connection, step=mstep, blink=blink, happy=happy)

        w, h = canvas.size
        track_x = 14
        track_w = w - 28
        y = self.SCAN_Y
        sh = self.SCAN_H

        if (w, h) != self._last_size:
            self._last_scan_x = -1
            self._last_size = (w, h)

        comet_w = max(44, track_w // 4)
        travel = max(1, track_w - comet_w)
        speed = 2.6 if snap.state == AgyState.WORKING else 1.8
        pos = 0.5 + 0.5 * math.sin(now * speed)
        new_x = track_x + int(round(pos * travel))
        # Snap to 4px steps for crisp fast motion
        new_x = track_x + ((new_x - track_x) // 4) * 4
        if new_x == self._last_scan_x:
            return mascot_changed

        draw = ImageDraw.Draw(canvas)
        bg = TRACK_BG if snap.state == AgyState.WORKING else (12, 46, 31)
        head_col = self.theme.accent if snap.state == AgyState.WORKING else EMERALD
        tail_col = self.theme.tail if snap.state == AgyState.WORKING else (20, 155, 96)

        # Erase previous comet strip cleanly
        if self._last_scan_x >= 0:
            draw.rectangle(
                (self._last_scan_x, y, self._last_scan_x + self._last_scan_w - 1, y + sh - 1),
                fill=bg,
            )
            if connection.is_connected:
                connection.fill_rect(self._last_scan_x, y, self._last_scan_w, sh, bg)

        # Draw 2-tone comet (tail + bright core) via 2 tiny 12-byte hardware rects
        core_w = comet_w // 2
        core_x = new_x + (comet_w - core_w) // 2
        draw.rectangle((new_x, y, new_x + comet_w - 1, y + sh - 1), fill=tail_col)
        draw.rectangle((core_x, y, core_x + core_w - 1, y + sh - 1), fill=head_col)
        if connection.is_connected:
            connection.fill_rect(new_x, y, comet_w, sh, tail_col)
            connection.fill_rect(core_x, y, core_w, sh, head_col)

        self._last_scan_x = new_x
        self._last_scan_w = comet_w
        return True

    # ------------------------------------------------------------------
    # WORKING LAYOUT (Vertical 320x480 + Horizontal 480x320)
    # ------------------------------------------------------------------

    def _draw_working(
        self,
        canvas: Image.Image,
        snap: AgySnapshot,
        stats: SystemStats,
    ) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=BG_WORK)

        f_brand = load_ui_font(14, bold=True)
        f_pill = load_mono_font(10, bold=True)
        f_timer = load_mono_font(14, bold=True)
        f_sec = load_mono_font(10, bold=True)
        f_hero = load_ui_font(16 if not is_horiz else 15, bold=True)
        f_sub = load_ui_font(12, bold=False)
        f_step = load_ui_font(12, bold=False)
        f_step_b = load_ui_font(12, bold=True)
        f_feed = load_mono_font(11, bold=False)
        f_foot = load_mono_font(11, bold=False)

        # Top header (brand mark + name + WORKING pill + timer)
        acc = self.theme.accent
        brand_x = self._draw_brand_mark(draw, BG_WORK, snap, header=True)
        draw.text((brand_x, 10), self.theme.brand, fill=TEXT_HI, font=f_brand)
        bb = draw.textbbox((brand_x, 10), self.theme.brand, font=f_brand)
        _draw_pill(draw, bb[2] + 8, 10, "WORKING", self.theme.accent_dim, acc, f_pill, pad_x=7, pad_y=2)
        draw.text((w - 14, 11), _fmt_duration(snap.elapsed_s), fill=acc, font=f_timer, anchor="ra")

        # Scanner track background
        draw.rounded_rectangle((14, self.SCAN_Y, w - 14, self.SCAN_Y + self.SCAN_H - 1), radius=2, fill=TRACK_BG)
        self._last_scan_x = -1

        if not is_horiz:
            # -------- VERTICAL 320x480 --------
            # 1) Hero Active Focus Card (y=52..164)
            self._draw_active_card(draw, 12, 52, w - 12, 164, snap, f_pill, f_hero, f_sub)

            # 2) Checklist Progress Card OR Task Prompt Card (y=174..294)
            if snap.steps:
                self._draw_steps_card(draw, 12, 174, w - 12, 296, snap, f_sec, f_step, f_step_b)
                feed_top = 306
            else:
                self._draw_prompt_card(draw, 12, 174, w - 12, 260, snap, f_sec, f_sub)
                feed_top = 270

            # 3) Live Background Snippets Feed (y=feed_top..444)
            self._draw_feed_card(draw, 12, feed_top, w - 12, h - 34, snap, f_sec, f_pill, f_feed, max_items=4)
        else:
            # -------- HORIZONTAL 480x320 --------
            mid_x = 242
            # Left column: Active Hero Card + Progress Steps
            self._draw_active_card(draw, 12, 52, mid_x - 4, 168, snap, f_pill, f_hero, f_sub)
            if snap.steps:
                self._draw_steps_card(draw, 12, 176, mid_x - 4, h - 32, snap, f_sec, f_step, f_step_b, max_rows=3)
            else:
                self._draw_prompt_card(draw, 12, 176, mid_x - 4, h - 32, snap, f_sec, f_sub)

            # Right column: Live Background Snippets Feed (full height)
            self._draw_feed_card(draw, mid_x + 4, 52, w - 12, h - 32, snap, f_sec, f_pill, f_feed, max_items=5)

        # Bottom micro-footer
        self._draw_footer(draw, w, h, snap, stats, f_foot)

    def _draw_active_card(
        self,
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        snap: AgySnapshot,
        f_pill,
        f_hero,
        f_sub,
    ) -> None:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=8, fill=CARD_BG, outline=(56, 56, 66), width=1)
        # Signal Orange hardware accent stripe
        draw.rounded_rectangle((x1 + 1, y1 + 8, x1 + 4, y2 - 8), radius=2, fill=self.theme.accent)

        pill_bg = CORAL if snap.active_tool_badge == "ERR" else self.theme.accent
        pill_fg = (255, 255, 255) if snap.active_tool_badge == "ERR" else (14, 14, 16)
        pw = _draw_pill(draw, x1 + 14, y1 + 10, snap.active_tool_label, pill_bg, pill_fg, f_pill, pad_x=7, pad_y=2)
        if snap.tool_calls_in_turn > 0:
            draw.text(
                (x2 - 12, y1 + 13),
                f"{snap.tool_calls_in_turn} ops",
                fill=TEXT_DIM,
                font=f_pill,
                anchor="ra",
            )

        inner_w = (x2 - x1) - 26
        hero_lines = _wrap_text(draw, snap.focus_text, f_hero, inner_w, max_lines=2)
        cy = y1 + 36
        for ln in hero_lines:
            draw.text((x1 + 14, cy), ln, fill=TEXT_HI, font=f_hero)
            cy += 21

        # Sub-detail if distinct from focus text
        if snap.active_detail and snap.active_detail.lower() != snap.focus_text.lower():
            sub_lines = _wrap_text(draw, snap.active_detail, f_sub, inner_w, max_lines=2)
            cy = max(cy + 2, y2 - 20 * len(sub_lines) - 6)
            for ln in sub_lines:
                if cy + 14 <= y2 - 4:
                    draw.text((x1 + 14, cy), ln, fill=TEXT_MID, font=f_sub)
                    cy += 16

    def _draw_steps_card(
        self,
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        snap: AgySnapshot,
        f_sec,
        f_step,
        f_step_b,
        max_rows: int = 4,
    ) -> None:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=10, fill=CARD_BG, outline=CARD_BORDER, width=1)
        total = len(snap.steps)
        done_cnt = sum(1 for s in snap.steps if s.status == "done")
        pct = int(round((done_cnt / max(1, total)) * 100))

        draw.text((x1 + 12, y1 + 9), "PLAN PROGRESS", fill=TEXT_DIM, font=f_sec)
        draw.text((x2 - 12, y1 + 9), f"{done_cnt}/{total}  ({pct}%)", fill=EMERALD if done_cnt == total else self.theme.accent, font=f_sec, anchor="ra")

        # Progress bar
        bx1, by1, bx2, by2 = x1 + 12, y1 + 26, x2 - 12, y1 + 34
        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=4, fill=TRACK_BG)
        fill_w = int(round((bx2 - bx1) * (done_cnt / max(1, total))))
        if fill_w >= 4:
            draw.rounded_rectangle((bx1, by1, bx1 + fill_w, by2), radius=4, fill=EMERALD if done_cnt == total else self.theme.accent)

        # Pick a smart window centered around the active in_progress step
        active_idx = next((i for i, s in enumerate(snap.steps) if s.status == "in_progress"), max(0, done_cnt - 1))
        start = max(0, min(active_idx - 1, max(0, total - max_rows)))
        visible = snap.steps[start : start + max_rows]

        ry = y1 + 42
        max_tw = (x2 - x1) - 38
        for st in visible:
            if ry + 16 > y2 - 4:
                break
            ix = x1 + 17
            iy = ry + 8
            if st.status == "done":
                tcol, fnt = TEXT_DIM, f_step
                # Crisp vector emerald check dot
                draw.ellipse((ix - 5, iy - 5, ix + 5, iy + 5), fill=EMERALD_DARK, outline=EMERALD, width=1)
                draw.line((ix - 3, iy, ix - 1, iy + 2, ix + 3, iy - 2), fill=EMERALD, width=2)
            elif st.status == "in_progress":
                tcol, fnt = TEXT_HI, f_step_b
                # Crisp glowing cyan active triangle/play marker
                draw.polygon([(ix - 4, iy - 4), (ix + 5, iy), (ix - 4, iy + 4)], fill=self.theme.accent)
            elif st.status == "failed":
                tcol, fnt = CORAL, f_step_b
                draw.line((ix - 4, iy - 4, ix + 4, iy + 4), fill=CORAL, width=2)
                draw.line((ix + 4, iy - 4, ix - 4, iy + 4), fill=CORAL, width=2)
            else:
                tcol, fnt = TEXT_MID, f_step
                draw.ellipse((ix - 4, iy - 4, ix + 4, iy + 4), outline=TEXT_DIM, width=1)

            title = _wrap_text(draw, st.title, fnt, max_tw, max_lines=1)
            if title:
                draw.text((x1 + 29, ry), title[0], fill=tcol, font=fnt)
            ry += 19

    def _draw_prompt_card(
        self,
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        snap: AgySnapshot,
        f_sec,
        f_sub,
    ) -> None:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=10, fill=CARD_BG, outline=CARD_BORDER, width=1)
        draw.text((x1 + 12, y1 + 9), "CURRENT TASK", fill=TEXT_DIM, font=f_sec)
        inner_w = (x2 - x1) - 24
        max_l = max(2, (y2 - y1 - 30) // 17)
        lines = _wrap_text(draw, snap.user_task, f_sub, inner_w, max_lines=max_l)
        ry = y1 + 26
        for ln in lines:
            draw.text((x1 + 12, ry), ln, fill=TEXT_HI, font=f_sub)
            ry += 17

    def _draw_feed_card(
        self,
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        snap: AgySnapshot,
        f_sec,
        f_pill,
        f_feed,
        max_items: int = 4,
    ) -> None:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=8, fill=CARD_BG_DEEP, outline=CARD_BORDER, width=1)
        draw.text((x1 + 12, y1 + 9), "BACKGROUND SNIPPETS", fill=TEXT_DIM, font=f_sec)
        draw.line((x1 + 10, y1 + 25, x2 - 10, y1 + 25), fill=(32, 32, 38), width=1)

        items = list(snap.feed)[-max_items:]
        if not items:
            draw.text((x1 + 12, y1 + 36), "Listening to agent stream…", fill=TEXT_DIM, font=f_feed)
            return

        # Show newest at top so your eye lands immediately on the latest action!
        ry = y1 + 33
        row_h = max(22, (y2 - ry - 6) // max(1, min(len(items), max_items)))
        row_h = min(row_h, 28)

        for idx, entry in enumerate(reversed(items)):
            if ry + 18 > y2 - 4:
                break
            bcol = CORAL if entry.is_error else _BADGE_COLORS.get(entry.badge, (38, 38, 46))
            bfg = (255, 255, 255) if entry.is_error else TEXT_MID
            pw = _draw_pill(draw, x1 + 10, ry, entry.badge[:5], bcol, bfg, f_pill, pad_x=5, pad_y=1)
            tx = x1 + 10 + pw + 7
            avail_w = (x2 - 10) - tx
            clipped = _wrap_text(draw, entry.text, f_feed, avail_w, max_lines=1)
            txt = clipped[0] if clipped else ""
            col = TEXT_HI if idx == 0 else (CORAL if entry.is_error else TEXT_MID)
            draw.text((tx, ry + 2), txt, fill=col, font=f_feed)
            ry += row_h

    # ------------------------------------------------------------------
    # DONE CELEBRATION LAYOUT (Emerald Unmistakable Task Complete Alert!)
    # ------------------------------------------------------------------

    def _draw_done(
        self,
        canvas: Image.Image,
        snap: AgySnapshot,
        stats: SystemStats,
    ) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=BG_DONE)
        # Glowing emerald frame
        draw.rounded_rectangle((4, 4, w - 5, h - 5), radius=14, outline=EMERALD, width=2)

        f_brand = load_ui_font(13, bold=True)
        f_pill = load_mono_font(10, bold=True)
        f_big = load_ui_font(22 if not is_horiz else 20, bold=True)
        f_meta = load_mono_font(12, bold=True)
        f_body = load_ui_font(13, bold=False)
        f_foot = load_mono_font(11, bold=False)

        # Header
        if self.theme.mascot:
            draw.text((16, 11), self.theme.brand, fill=TEXT_HI, font=f_brand)
        else:
            draw.ellipse((16, 14, 26, 24), fill=EMERALD)
            draw.text((32, 11), self.theme.brand, fill=TEXT_HI, font=f_brand)
        _draw_pill(draw, w - 84, 10, "DONE", EMERALD_DARK, EMERALD, f_pill, pad_x=10, pad_y=2)

        # Animated emerald bar track
        draw.rounded_rectangle((14, self.SCAN_Y, w - 14, self.SCAN_Y + self.SCAN_H - 1), radius=2, fill=(12, 46, 31))
        self._last_scan_x = -1

        done_steps = sum(1 for s in snap.steps if s.status == "done")
        meta_parts = [f"TIME {_fmt_duration(snap.elapsed_s)}"]
        if snap.steps:
            meta_parts.append(f"{done_steps}/{len(snap.steps)} STEPS")
        if snap.tool_calls_in_turn > 0:
            meta_parts.append(f"{snap.tool_calls_in_turn} OPS")
        meta_str = "  •  ".join(meta_parts)

        if not is_horiz:
            # Big glowing checkmark badge centered (or the happy mascot)
            cx, cy, r = w // 2, 102, 34
            if self.theme.mascot:
                self._draw_done_mascot(draw, cx, cy)
            else:
                draw.ellipse((cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6), fill=(11, 48, 32))
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=EMERALD)
                draw.line((cx - 15, cy + 1, cx - 4, cy + 12, cx + 17, cy - 11), fill=(5, 24, 15), width=6, joint="curve")

            draw.text((w // 2, 154), "TASK COMPLETE", fill=EMERALD, font=f_big, anchor="mm")
            draw.text((w // 2, 180), meta_str, fill=TEXT_MID, font=f_meta, anchor="mm")

            # Summary card
            sx1, sy1, sx2, sy2 = 16, 204, w - 16, h - 54
            draw.rounded_rectangle((sx1, sy1, sx2, sy2), radius=12, fill=(11, 28, 21), outline=(32, 102, 70), width=1)
            draw.text((sx1 + 14, sy1 + 12), "RESULT SUMMARY", fill=EMERALD, font=f_pill)
            summary = snap.final_summary or snap.user_task or "Task completed successfully."
            lines = _wrap_text(draw, summary, f_body, (sx2 - sx1) - 28, max_lines=8)
            ry = sy1 + 34
            for ln in lines:
                if ry + 18 <= sy2 - 8:
                    draw.text((sx1 + 14, ry), ln, fill=TEXT_HI, font=f_body)
                    ry += 20
        else:
            # Horizontal 480x320: Left celebratory badge, Right result summary card
            cx, cy, r = 92, 134, 34
            if self.theme.mascot:
                self._draw_done_mascot(draw, cx, cy)
            else:
                draw.ellipse((cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6), fill=(11, 48, 32))
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=EMERALD)
                draw.line((cx - 15, cy + 1, cx - 4, cy + 12, cx + 17, cy - 11), fill=(5, 24, 15), width=6, joint="curve")

            draw.text((92, 192), "TASK DONE", fill=EMERALD, font=f_big, anchor="mm")
            draw.text((92, 218), _fmt_duration(snap.elapsed_s), fill=TEXT_HI, font=f_meta, anchor="mm")
            if snap.steps:
                draw.text((92, 238), f"{done_steps}/{len(snap.steps)} STEPS", fill=TEXT_MID, font=f_pill, anchor="mm")

            sx1, sy1, sx2, sy2 = 180, 56, w - 16, h - 46
            draw.rounded_rectangle((sx1, sy1, sx2, sy2), radius=12, fill=(11, 28, 21), outline=(32, 102, 70), width=1)
            draw.text((sx1 + 14, sy1 + 12), "RESULT SUMMARY", fill=EMERALD, font=f_pill)
            summary = snap.final_summary or snap.user_task or "Task completed successfully."
            lines = _wrap_text(draw, summary, f_body, (sx2 - sx1) - 28, max_lines=7)
            ry = sy1 + 32
            for ln in lines:
                if ry + 18 <= sy2 - 8:
                    draw.text((sx1 + 14, ry), ln, fill=TEXT_HI, font=f_body)
                    ry += 20

        # Footer countdown
        rem = max(0, int(math.ceil(snap.done_remaining_s)))
        foot_txt = f"Returning to playlist in {rem}s" if rem > 0 else "Ready for next task"
        draw.text((w // 2, h - 24), foot_txt, fill=(130, 215, 175), font=f_foot, anchor="mm")

    # ------------------------------------------------------------------
    # READY / OFFLINE STANDBY LAYOUT (when explicitly in Playlist)
    # ------------------------------------------------------------------

    def _draw_standby(
        self,
        canvas: Image.Image,
        snap: AgySnapshot,
        stats: SystemStats,
    ) -> None:
        w, h = canvas.size
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=BG_WORK)

        is_online = snap.process_running
        col = self.theme.accent if is_online else TEXT_DIM
        status_txt = "ONLINE • READY" if is_online else "OFFLINE"

        f_brand = load_ui_font(15, bold=True)
        f_pill = load_mono_font(11, bold=True)
        f_clk = load_mono_font(44, bold=True)
        f_sub = load_ui_font(13, bold=False)
        f_foot = load_mono_font(11, bold=False)

        # Frame stops above the footer row so the footer clock/telemetry never cross the border
        draw.rounded_rectangle((12, 12, w - 12, h - 32), radius=8, outline=CARD_BORDER, width=1)
        draw.text((w // 2, 38), f"{self.theme.brand} MONITOR", fill=TEXT_HI, font=f_brand, anchor="mm")
        pb = draw.textbbox((0, 0), status_txt, font=f_pill)
        _draw_pill(draw, w // 2 - (pb[2] - pb[0]) // 2 - 12, 56, status_txt, self.theme.accent_dim if is_online else (28, 28, 34), col, f_pill, pad_x=12, pad_y=3)

        clk_y = h // 2 - 22
        if self.theme.mascot:
            scale = 6
            mw, mh = mascot_size(scale)
            if w > h:
                mx, my = 44, h // 2 - 22 - mh // 2
            else:
                mx, my = (w - mw) // 2, 96
                clk_y = h // 2 + 6
            self.mascot.place(draw, mx, my, scale, BG_WORK, step=2)
        draw.text((w // 2, clk_y), time.strftime("%H:%M"), fill=TEXT_HI, font=f_clk, anchor="mm")
        name = self.theme.name
        msg = snap.final_summary[:95] if (is_online and snap.final_summary) else (f"Waiting for next {name} task…" if is_online else f"Launch {name} to auto-monitor")
        lines = _wrap_text(draw, msg, f_sub, w - 56, max_lines=3)
        ry = clk_y + 46
        for ln in lines:
            draw.text((w // 2, ry), ln, fill=TEXT_MID, font=f_sub, anchor="mm")
            ry += 18

        self._draw_footer(draw, w, h, snap, stats, f_foot)

    def _draw_brand_mark(self, draw: ImageDraw.ImageDraw, bg, snap: AgySnapshot, *, header: bool) -> int:
        """Draw the small header logo; returns the x where the brand text starts."""
        if not self.theme.mascot:
            draw.ellipse((14, 14, 24, 24), fill=self.theme.accent)
            return 30
        scale = 3
        mw, _ = mascot_size(scale)
        self.mascot.place(draw, 12, 6, scale, bg, step=0)
        return 12 + mw + 8

    def _draw_done_mascot(self, draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
        """Happy mascot on a soft emerald disc with a small check badge."""
        r = 40
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(11, 48, 32))
        scale = 5
        mw, mh = mascot_size(scale)
        mx, my = cx - mw // 2, cy - mh // 2
        self.mascot.place(draw, mx, my, scale, (11, 48, 32), step=2, happy=True)
        bx, by, br = cx + 30, cy + 26, 11
        draw.ellipse((bx - br, by - br, bx + br, by + br), fill=EMERALD, outline=BG_DONE, width=2)
        draw.line((bx - 5, by, bx - 1, by + 4, bx + 6, by - 4), fill=(5, 24, 15), width=3, joint="curve")

    def _draw_footer(
        self,
        draw: ImageDraw.ImageDraw,
        w: int,
        h: int,
        snap: AgySnapshot,
        stats: SystemStats,
        f_foot,
    ) -> None:
        cpu = int(round(stats.cpu_percent))
        if stats.gpu_available:
            right_txt = f"CPU {cpu:2d}%  RTX {stats.gpu_temp_c:2d}°C"
        else:
            right_txt = f"CPU {cpu:2d}%  RAM {int(round(stats.ram_percent)):2d}%"
        draw.text((14, h - 22), time.strftime("%H:%M"), fill=TEXT_DIM, font=f_foot)
        draw.text((w - 14, h - 22), right_txt, fill=TEXT_DIM, font=f_foot, anchor="ra")
