"""Daily Planner "Memento" screen for the 3.5" display (320x480 vertical / 480x320 horizontal).

Built for legibility on a small, low-resolution panel read at a glance:
- nothing smaller than 13 px, key numbers huge, bold weights, no hairlines;
- hero: minutes left in today (white -> warm -> hot -> critical as midnight nears), with a small
  calm pixel vignette beside it (hourglass, candle, sunrise, traveler...) that changes every 20 s;
- 24 thick hour blocks: spent hours are ash, the current hour holds its remaining "sand", class hours
  carry a cap, prayer times a small mark. Nothing flashes;
- a "DONE?" prompt line for the last unchecked item, the NOW card, what's next, and a memento mori
  footer with a quote that rotates about every 5 seconds;
- six palettes (Ember, Marble, Night Sea, Forest, Dawn, Mono) or a daily rotation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from core.planner import CATEGORIES, CREED, DaySnapshot, TaskView, fmt_hhmm
from scenes.base import load_mono_font
from scenes.stoic_quotes import daily_cycle, hold_seconds

RGB = Tuple[int, int, int]

_FONT_DIR = Path("C:/Windows/Fonts")


@lru_cache(maxsize=96)
def _font(name: str, size: int, variation: Optional[str] = None):
    p = _FONT_DIR / name
    if p.exists():
        try:
            f = ImageFont.truetype(str(p), size=size)
            if variation:
                try:
                    f.set_variation_by_name(variation)
                except Exception:  # noqa: BLE001
                    pass
            return f
        except OSError:
            pass
    return load_mono_font(size, bold=True)


def f_num(size: int):
    return _font("bahnschrift.ttf", size, "Bold")


def f_black(size: int):
    return _font("seguibl.ttf", size)


def f_bold(size: int):
    return _font("segoeuib.ttf", size)


def f_semi(size: int):
    return _font("seguisb.ttf", size)


def f_quote(size: int):
    return _font("georgiaz.ttf", size)


# ---------------------------------------------------------------------------
# Themes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    bg: RGB
    card: RGB
    card_border: RGB
    ash: RGB
    text_hi: RGB
    text_mid: RGB
    text_dim: RGB
    h_morning: RGB
    h_evening: RGB
    h_night: RGB
    accent: RGB  # small labels (MINUTES LEFT TODAY)
    warm: RGB  # hero < 6h
    hot: RGB  # hero < 2h
    critical: RGB  # hero < 1h, memento label
    prompt: RGB
    quote: RGB
    author: RGB


THEME_LIST: Dict[str, Theme] = {
    "ember": Theme("ember", "Ember", (6, 6, 8), (20, 19, 22), (44, 42, 46), (34, 32, 35), (250, 248, 244), (196, 192, 186),
                   (130, 126, 124), (255, 190, 80), (240, 110, 40), (120, 22, 30), (255, 190, 80), (255, 190, 80),
                   (240, 110, 40), (220, 40, 50), (255, 200, 70), (250, 248, 244), (240, 110, 40)),
    "marble": Theme("marble", "Marble", (9, 9, 11), (22, 22, 25), (52, 52, 58), (32, 32, 36), (246, 244, 238), (200, 198, 192),
                    (132, 130, 128), (236, 230, 214), (168, 164, 156), (74, 76, 86), (214, 178, 98), (214, 178, 98),
                    (230, 150, 90), (204, 64, 64), (230, 196, 110), (246, 244, 238), (214, 178, 98)),
    "night": Theme("night", "Night Sea", (3, 6, 13), (12, 18, 30), (30, 44, 66), (20, 26, 38), (240, 246, 255), (176, 196, 222),
                   (110, 128, 156), (130, 226, 255), (48, 130, 236), (52, 40, 140), (110, 210, 255), (130, 226, 255),
                   (255, 160, 90), (255, 84, 110), (255, 210, 110), (236, 244, 255), (110, 210, 255)),
    "forest": Theme("forest", "Forest", (5, 9, 6), (15, 24, 17), (34, 54, 38), (24, 32, 26), (242, 248, 238), (186, 206, 182),
                    (118, 138, 116), (196, 240, 120), (78, 186, 96), (24, 86, 66), (170, 232, 120), (196, 240, 120),
                    (240, 170, 70), (230, 84, 64), (240, 214, 100), (240, 248, 236), (170, 232, 120)),
    "dawn": Theme("dawn", "Dawn", (11, 7, 10), (26, 18, 24), (58, 40, 52), (36, 28, 34), (252, 244, 240), (214, 190, 196),
                  (146, 120, 130), (255, 214, 168), (240, 128, 146), (118, 62, 140), (255, 178, 156), (255, 214, 168),
                  (240, 128, 146), (236, 70, 96), (255, 200, 120), (252, 244, 240), (255, 160, 150)),
    "mono": Theme("mono", "Mono", (0, 0, 0), (16, 16, 16), (60, 60, 60), (30, 30, 30), (255, 255, 255), (200, 200, 200),
                  (130, 130, 130), (255, 255, 255), (160, 160, 160), (70, 70, 70), (255, 255, 255), (255, 255, 255),
                  (255, 255, 255), (255, 70, 70), (255, 255, 255), (255, 255, 255), (200, 200, 200)),
}
AUTO_ROTATION = ("ember", "marble", "night", "forest", "dawn")


def resolve_theme(key: str, day: date) -> Theme:
    if key in THEME_LIST:
        return THEME_LIST[key]
    return THEME_LIST[AUTO_ROTATION[day.toordinal() % len(AUTO_ROTATION)]]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _lerp(a: RGB, b: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def _cat_color(t: TaskView) -> RGB:
    return CATEGORIES.get(t.category, CATEGORIES["focus"])[1]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> List[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _ellipsize(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while len(text) > 1 and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _spaced(draw: ImageDraw.ImageDraw, xy, text: str, font, fill, spacing: float = 1.5, anchor: str = "la") -> int:
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + spacing * max(0, len(text) - 1)
    x, y = xy
    if anchor == "ra":
        x -= total
    elif anchor == "ma":
        x -= total / 2
    for ch, wch in zip(text, widths):
        draw.text((x, y), ch, font=font, fill=fill)
        x += wch + spacing
    return int(total)


def _spaced_w(draw: ImageDraw.ImageDraw, text: str, font, spacing: float = 1.5) -> int:
    return int(sum(draw.textlength(ch, font=font) for ch in text) + spacing * max(0, len(text) - 1))


def _fmt_dur(minutes: int) -> str:
    minutes = max(0, int(minutes))
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h}h {m:02d}m"
    if h:
        return f"{h}h"
    return f"{m} min"


# ---------------------------------------------------------------------------
# Calm pixel vignettes (14x14 cells, drawn as solid blocks; nothing flashes)
# ---------------------------------------------------------------------------

VIGNETTES = ("hourglass", "candle", "sunrise", "traveler", "drop", "laurel", "moon", "quill")
VIGNETTE_PERIOD_S = 20.0


def vignette_state(now_ts: float) -> Tuple[str, int, float]:
    """(vignette name, animation frame, phase 0..1 within its 20 s slot)."""
    slot = int(now_ts // VIGNETTE_PERIOD_S)
    name = VIGNETTES[slot % len(VIGNETTES)]
    phase = (now_ts % VIGNETTE_PERIOD_S) / VIGNETTE_PERIOD_S
    fps = 3.0 if name in ("candle", "traveler", "quill") else 2.0
    frame = int(now_ts * fps)
    return name, frame, phase


def draw_vignette(d: ImageDraw.ImageDraw, x: int, y: int, cell: int, name: str, frame: int, phase: float, th: Theme) -> None:
    S = cell
    bg = th.bg

    def px(c: int, r: int, col: RGB, w: int = 1, h: int = 1) -> None:
        d.rectangle((x + c * S, y + r * S, x + (c + w) * S - 1, y + (r + h) * S - 1), fill=col)

    d.rectangle((x, y, x + 14 * S - 1, y + 14 * S - 1), fill=bg)
    a1, a2, a3 = th.h_morning, th.h_evening, th.h_night
    dim = th.ash
    hi = th.text_hi

    if name == "hourglass":
        frame_col = th.text_mid
        px(3, 1, frame_col, 8)
        px(3, 12, frame_col, 8)
        # glass outline (diagonals approximated)
        for r, (c0, c1) in enumerate([(4, 9), (4, 9), (5, 8), (5, 8), (6, 7), (6, 7)], start=2):
            px(c0 - 1, r, dim)
            px(c1 + 1, r, dim)
        for r, (c0, c1) in enumerate([(6, 7), (6, 7), (5, 8), (5, 8), (4, 9)], start=7):
            px(c0 - 1, r, dim)
            px(c1 + 1, r, dim)
        top_rows = [(2, 4, 9), (3, 4, 9), (4, 5, 8), (5, 5, 8), (6, 6, 7)]
        bot_rows = [(11, 4, 9), (10, 4, 9), (9, 5, 8), (8, 5, 8), (7, 6, 7)]
        keep = int(round((1 - phase) * len(top_rows)))
        for r, c0, c1 in top_rows[len(top_rows) - keep:]:
            px(c0, r, a1, c1 - c0 + 1)
        fill = int(round(phase * len(bot_rows)))
        for r, c0, c1 in bot_rows[:fill]:
            px(c0, r, a2, c1 - c0 + 1)
        # falling grain stream (moves down, calm)
        if phase < 0.98:
            gr = 7 + frame % 3
            px(6, gr, a1)
    elif name == "candle":
        px(5, 7, hi, 4, 6)  # wax
        px(6, 6, th.text_dim)  # wick
        flames = [
            [(6, 3), (6, 4), (5, 5), (6, 5), (7, 5), (6, 2)],
            [(6, 3), (7, 4), (6, 4), (5, 5), (6, 5), (7, 5), (7, 2)],
            [(6, 3), (5, 4), (6, 4), (5, 5), (6, 5), (7, 5), (5, 2)],
        ]
        for c, r in flames[frame % 3]:
            px(c, r, a2 if r >= 5 else a1)
        px(6, 5, hi)
        px(3, 13, dim, 8)
    elif name == "sunrise":
        sun_r = 9 - int(round(phase * 5))
        for dc, dr in [(0, -1), (-1, 0), (0, 0), (1, 0), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)]:
            if 0 <= sun_r + dr < 14:
                px(7 + dc, sun_r + dr, a1)
        # mountains
        peaks = [(0, 10), (1, 9), (2, 8), (3, 8), (4, 9), (5, 10), (6, 9), (7, 8), (8, 7), (9, 7), (10, 8), (11, 9), (12, 10), (13, 10)]
        for c, top in peaks:
            px(c, top, a3, 1, 14 - top)
        px(0, 13, dim, 14)
    elif name == "traveler":
        # path scrolling left
        for i in range(14):
            if (i + frame) % 4 == 0:
                px(13 - i, 12, dim)
        px(0, 13, dim, 14)
        step = frame % 2
        col = th.text_hi
        px(6, 3, col, 2, 2)  # head
        px(6, 5, a1, 2, 3)  # body/cloak
        px(5, 6, a1)
        px(9, 3, th.text_dim, 1, 9)  # staff
        px(8, 6, col)  # hand
        if step == 0:
            px(6, 8, col, 1, 3)
            px(7, 8, col)
            px(8, 9, col, 1, 2)
        else:
            px(6, 8, col)
            px(5, 9, col, 1, 2)
            px(7, 8, col, 1, 3)
        px(5 if step else 6, 11, col)
        px(8 if not step else 7, 11, col)
    elif name == "drop":
        # stone
        px(3, 10, th.text_mid, 8, 3)
        hollow = 1 + int(phase * 3)
        px(6, 10, bg, 2, min(2, hollow))
        cycle = frame % 6
        if cycle < 4:
            px(7, 1 + cycle * 2, a1, 1, 2)
        else:
            px(5, 9, a1)
            px(9, 9, a1)
        px(7, 0, th.text_dim)
    elif name == "laurel":
        leaves = [(4, 3), (3, 4), (3, 5), (2, 6), (3, 7), (3, 8), (4, 9), (5, 10),
                  (9, 3), (10, 4), (10, 5), (11, 6), (10, 7), (10, 8), (9, 9), (8, 10)]
        glint = frame % len(leaves)
        for i, (c, r) in enumerate(leaves):
            px(c, r, a1 if i != glint else hi)
        px(6, 11, th.text_dim, 2)
    elif name == "moon":
        moon = [(8, 2), (9, 2), (7, 3), (8, 3), (7, 4), (7, 5), (7, 6), (8, 7), (9, 7)]
        for c, r in moon:
            px(c, r, a1)
        for c, r in [(2, 2), (4, 6), (11, 9), (1, 10), (12, 4)]:
            px(c, r, th.text_mid)
        # a shooting star crosses slowly once per slot
        sx = int(phase * 18) - 2
        if 0 <= sx < 12:
            px(sx, 1 + sx // 3, hi)
            if sx - 1 >= 0:
                px(sx - 1, 1 + (sx - 1) // 3, dim)
        px(0, 13, dim, 14)
    else:  # quill on scroll
        px(2, 3, th.text_mid, 10, 9)
        px(2, 2, dim, 10)
        px(2, 12, dim, 10)
        written = int(phase * 24)
        for i in range(written):
            r = 5 + (i // 8) * 2
            c = 3 + (i % 8)
            if r <= 9:
                px(c, r, th.bg)
        tip = min(written, 23)
        tr, tc = 5 + (tip // 8) * 2, 3 + (tip % 8)
        px(tc + 1, tr - 1 - (frame % 2), a1)
        px(tc + 2, tr - 2 - (frame % 2), a1)
        px(tc + 3, tr - 3 - (frame % 2), hi)


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


class PlannerRenderer:
    def __init__(self) -> None:
        self._q_day: Optional[date] = None
        self._q_list: List[Tuple[str, str]] = []
        self._q_key: Tuple[Any, ...] = ()
        self._q_idx: int = 0
        self._q_until: float = 0.0
        self._fit_cache: Dict[Tuple[str, int, int], bool] = {}
        self._last_area: Optional[Tuple[int, int]] = None
        self._measure = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        self.list_keys = True  # show the Up+Down keycaps next to "DONE?" (arrow-key checklist enabled)
        self.face = "memento"  # which face drew the last frame (Memento or one of scenes.planner_faces)
        self._faces = None

    def reset(self) -> None:
        self._q_until = 0.0

    # ---- quote cycling ----

    def _quote(self, snap: DaySnapshot, now_ts: float) -> Tuple[str, str]:
        day = snap.now.date()
        key = (day, snap.custom_quotes, snap.mission)
        if key != self._q_key:
            creed = (snap.mission, "Your creed") if snap.mission else CREED
            self._q_list = daily_cycle(day, snap.custom_quotes, creed)
            self._q_key = key
            self._q_idx = int(now_ts // 7) % max(1, len(self._q_list))
            self._q_until = 0.0
        if now_ts >= self._q_until and self._q_list:
            n = len(self._q_list)
            start = (self._q_idx + 1) % n if self._q_until > 0 else self._q_idx
            for k in range(n):
                idx = (start + k) % n
                if self._fits(self._q_list[idx]):
                    self._q_idx = idx
                    break
            q = self._q_list[self._q_idx]
            self._q_until = now_ts + hold_seconds(q, float(snap.quote_seconds))
        return self._q_list[self._q_idx] if self._q_list else snap.quote

    def _fits(self, q: Tuple[str, str]) -> bool:
        """Does this quote fit the footer legibly (>= 15 px) in the last-used layout?"""
        if self._last_area is None:
            return len(q[0]) <= 130
        w, avail = self._last_area
        key = (q[0], w, avail)
        hit = self._fit_cache.get(key)
        if hit is None:
            size, _ = self._layout_quote(self._measure, q[0], w, avail - (16 if q[1] else 0))
            hit = size >= 15
            self._fit_cache[key] = hit
        return hit

    def face_now(self, snap: DaySnapshot) -> str:
        from scenes.planner_faces import face_at

        return face_at(snap.now.timestamp(), snap.faces, snap.face_seconds)

    def _faces_renderer(self):
        if self._faces is None:
            from scenes.planner_faces import FacesRenderer

            self._faces = FacesRenderer()
        return self._faces

    def content_key(self, snap: DaySnapshot, streak: int) -> Tuple[Any, ...]:
        now_ts = snap.now.timestamp()
        face = self.face_now(snap)
        if face != "memento":
            return ("face",) + self._faces_renderer().content_key(face, snap, now_ts, (0, 0))
        q = self._quote(snap, now_ts)
        vname, vframe, vphase = vignette_state(now_ts)
        return (
            snap.now.strftime("%Y-%m-%d %H:%M"),
            tuple((t.id, t.done, t.skipped, t.status, t.title) for t in snap.tasks),
            snap.current.id if snap.current else None,
            snap.current.remaining_min if snap.current else None,
            snap.pending.id if snap.pending else None,
            snap.theme,
            q,
            vname,
            vframe,
            int(vphase * 24),
            snap.life_weeks_lived,
            snap.just_started.id if snap.just_started else None,
            snap.next_prayer,
            streak,
        )

    def draw_frame(self, canvas: Image.Image, snap: DaySnapshot, *, streak: int = 0) -> None:
        w, h = canvas.size
        th = resolve_theme(snap.theme, snap.now.date())
        self.face = self.face_now(snap)
        if self.face != "memento":
            fr = self._faces_renderer()
            fr.list_keys = self.list_keys
            fr.draw(canvas, self.face, snap, snap.now.timestamp(), th)
            return
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=th.bg)
        now_ts = snap.now.timestamp()
        quote = self._quote(snap, now_ts)
        vname, vframe, vphase = vignette_state(now_ts)

        if w > h:
            self._header(d, snap, th, 12, 6, w - 24)
            draw_vignette(d, 12, 44, 4, vname, vframe, vphase, th)
            self._hero(d, snap, th, 74, 38, 166, num_size=70)
            self._caption(d, snap, th, 12, 136, 224, canvas)
            self._hours(d, snap, th, 12, 154, 224, cols=6, block_h=22)
            self._now_card(d, snap, th, 250, 38, w - 262, 118)
            self._then_line(d, snap, th, 252, 162, w - 266)
            self._memento(d, snap, th, quote, 250, 188, w - 262, h - 6)
        else:
            self._header(d, snap, th, 14, 8, w - 28)
            draw_vignette(d, 10, 46, 4, vname, vframe, vphase, th)
            self._hero(d, snap, th, 70, 34, w - 76, num_size=82)
            self._caption(d, snap, th, 14, 140, w - 28, canvas)
            self._hours(d, snap, th, 12, 158, w - 24, cols=12, block_h=24)
            self._now_card(d, snap, th, 10, 220, w - 20, 106)
            self._then_line(d, snap, th, 16, 332, w - 32)
            self._memento(d, snap, th, quote, 14, 360, w - 28, h - 6)

    # ---- header: day + checklist ratio ----

    def _header(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int) -> None:
        day = snap.now.strftime("%a").upper()
        d.text((x, y - 2), day, font=f_black(22), fill=th.text_hi)
        dw = d.textlength(day, font=f_black(22))
        d.text((x + dw + 8, y + 3), snap.now.strftime("%d %b").upper(), font=f_bold(16), fill=th.text_dim)
        if snap.total_count:
            txt = f"{snap.done_count}/{snap.total_count} DONE"
            col = th.accent if snap.done_count < snap.total_count else (60, 214, 136)
            _spaced(d, (x + w, y + 3), txt, f_bold(15), col, spacing=1.2, anchor="ra")

    # ---- hero: minutes left today ----

    def _hero(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int, num_size: int) -> None:
        mins = snap.seconds_left_today // 60
        all_done = snap.total_count > 0 and snap.done_count == snap.total_count
        if all_done:
            col = (60, 214, 136)
        elif mins < 60:
            col = th.critical
        elif mins < 120:
            col = th.hot
        elif mins < 360:
            col = th.warm
        else:
            col = th.text_hi
        size = num_size
        while d.textlength(str(mins), font=f_num(size)) > w - 4 and size > 40:
            size -= 4
        cx = x + w // 2
        base = y + int(num_size * 0.86)
        d.text((cx, base), f"{mins}", font=f_num(size), fill=col, anchor="ms")
        if all_done:
            label = "DAY WON"
        elif mins < 60:
            label = "MAKE IT COUNT"
        else:
            label = "MINUTES LEFT TODAY"
        _spaced(d, (cx, base + 8), label, f_bold(14), col if col != th.text_hi else th.accent, spacing=1.6, anchor="ma")

    # ---- caption row: DONE? prompt, or hours left + next prayer ----

    def _caption(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int, canvas=None) -> None:
        if snap.pending is not None:
            use_keys = self.list_keys and canvas is not None
            hint = "CTRL+ALT+D"
            hw = 2 * 14 + 2 if use_keys else _spaced_w(d, hint, f_bold(12), 1.0)
            label = "DONE? " + snap.pending.title.upper()
            avail = w - hw - 10
            font = f_black(13)
            while _spaced_w(d, label, font, 1.2) > avail and len(label) > 8:
                label = label[:-2].rstrip() + "…"
                if label.endswith("……"):
                    label = label[:-1]
            _spaced(d, (x, y), label, font, th.prompt, spacing=1.2)
            if use_keys:
                from scenes.checklist_screen import _keys  # local import: checklist_screen imports this module

                _keys(canvas, x + w - hw, y + 1, 14, ("up", "down"), th.text_hi, th.card_border)
            else:
                _spaced(d, (x + w, y + 1), hint, f_bold(12), th.text_dim, spacing=1.0, anchor="ra")
            return
        now_h = snap.now.hour
        cap = f"{24 - now_h} HOURS LEFT" if now_h < 23 else "LAST HOUR"
        _spaced(d, (x, y), cap, f_bold(13), th.text_mid, spacing=1.4)
        if snap.next_prayer is not None:
            label, minute = snap.next_prayer
            delta = int(minute - snap.minute_of_day)
            txt = f"{label} {fmt_hhmm(minute % 1440)}"
            if delta <= 90:
                txt = f"{label} IN {_fmt_dur(delta).upper()}"
            _spaced(d, (x + w, y), txt, f_bold(13), (88, 214, 160), spacing=1.2, anchor="ra")

    # ---- 24 hour blocks ----

    def _hours(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int, *, cols: int, block_h: int) -> None:
        now_h = snap.now.hour
        frac_used = (snap.minute_of_day - now_h * 60) / 60.0
        class_hours: Dict[int, TaskView] = {}
        prayer_marks: Dict[int, List[float]] = {}
        for t in snap.tasks:
            if t.kind == "class":
                for hh in range(t.start_min // 60, min(24, (t.end_min - 1) // 60 + 1)):
                    class_hours.setdefault(hh, t)
            elif t.kind == "prayer" and t.check:
                prayer_marks.setdefault(t.start_min // 60, []).append((t.start_min % 60) / 60.0)

        gap = 4
        bw = (w - gap * (cols - 1)) / cols
        for hr in range(24):
            r, c = divmod(hr, cols)
            bx0 = x + c * (bw + gap)
            by0 = y + r * (block_h + gap)
            bx1, by1 = bx0 + bw - 1, by0 + block_h - 1
            if hr < now_h:
                d.rectangle((bx0, by0, bx1, by1), fill=th.ash)
            elif hr == now_h:
                d.rectangle((bx0, by0, bx1, by1), fill=th.ash)
                level = by0 + (by1 - by0) * frac_used
                d.rectangle((bx0, level, bx1, by1), fill=th.h_morning)
                d.rectangle((bx0 - 2, by0 - 2, bx1 + 2, by1 + 2), outline=th.text_hi, width=2)
            else:
                t = hr / 23.0
                col = _lerp(th.h_morning, th.h_evening, t / 0.55) if t < 0.55 else _lerp(th.h_evening, th.h_night, (t - 0.55) / 0.45)
                d.rectangle((bx0, by0, bx1, by1), fill=col)
            ct = class_hours.get(hr)
            if ct is not None:
                ccol = _cat_color(ct) if (hr >= now_h or ct.done) else _lerp(_cat_color(ct), th.ash, 0.6)
                d.rectangle((bx0, by0, bx1, by0 + 4), fill=ccol)
            for f in prayer_marks.get(hr, []):
                mx = bx0 + f * (bw - 6)
                d.rectangle((mx, by1 - 5, mx + 5, by1), fill=(88, 214, 160) if hr >= now_h else (40, 90, 70))

    # ---- NOW / NEXT card ----

    def _now_card(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int, h: int) -> None:
        cur = snap.current
        starting = snap.just_started is not None
        d.rounded_rectangle((x, y, x + w, y + h), radius=12, fill=th.card,
                            outline=th.warm if starting else th.card_border, width=3 if starting else 2)
        px = x + 14
        inner_w = w - 28

        if cur is not None:
            col = _cat_color(cur)
            if starting:
                tag = "STARTING NOW"
            elif cur.done:
                tag = "NOW · DONE"
            elif cur.skipped:
                tag = "NOW · SKIPPED"
            else:
                tag = "NOW"
            tw = _spaced(d, (px, y + 10), tag, f_black(14), th.warm if starting else col, spacing=1.6)
            right = cur.note if cur.kind == "class" else f"{fmt_hhmm(cur.start_min)}–{fmt_hhmm(cur.end_min)}"
            rf = f_bold(18) if cur.kind == "class" else f_semi(15)
            d.text((x + w - 14, y + 8 if cur.kind == "class" else y + 10),
                   _ellipsize(d, right, rf, max(60, inner_w - tw - 12)), font=rf, fill=th.text_hi, anchor="ra")
            lines = _wrap(d, cur.title, f_bold(20), inner_w)
            if len(lines) > 2:
                lines = [lines[0], _ellipsize(d, " ".join(lines[1:]), f_bold(20), inner_w)]
            ty = y + 32
            for ln in lines:
                d.text((px, ty), ln, font=f_bold(20), fill=th.text_hi)
                ty += 23
            by = y + h - 22
            left_txt = f"{_fmt_dur(cur.remaining_min).upper()} LEFT"
            lw = d.textlength(left_txt, font=f_black(15))
            bar_x1 = x + w - 14 - lw - 12
            d.rounded_rectangle((px, by, bar_x1, by + 10), radius=5, fill=th.ash)
            fill_w = (bar_x1 - px) * max(0.0, min(1.0, cur.progress))
            if fill_w > 8:
                d.rounded_rectangle((px, by, px + fill_w, by + 10), radius=5, fill=col)
            d.text((x + w - 14, by + 5), left_txt, font=f_black(15), fill=th.text_hi, anchor="rm")
            return

        nxt = snap.next_task
        all_done = snap.total_count > 0 and snap.done_count == snap.total_count
        if nxt is not None:
            in_min = int(round(nxt.start_min - snap.minute_of_day))
            _spaced(d, (px, y + 10), "NEXT", f_black(14), _cat_color(nxt), spacing=1.6)
            d.text((x + w - 14, y + 8), f"IN {_fmt_dur(in_min).upper()}", font=f_bold(18), fill=th.warm, anchor="ra")
            lines = _wrap(d, nxt.title, f_bold(20), inner_w)[:2]
            ty = y + 34
            for ln in lines:
                d.text((px, ty), ln, font=f_bold(20), fill=th.text_hi)
                ty += 24
            where = f"{fmt_hhmm(nxt.start_min)} – {fmt_hhmm(nxt.end_min)}" + (f"  ·  {nxt.note}" if nxt.note else "")
            d.text((px, y + h - 30), _ellipsize(d, where, f_semi(16), inner_w), font=f_semi(16), fill=th.text_mid)
            return
        if all_done:
            _spaced(d, (px, y + 10), "DAY WON", f_black(14), (60, 214, 136), spacing=1.6)
            d.text((px, y + 36), "Everything is done.", font=f_bold(20), fill=th.text_hi)
            d.text((px, y + 62), "Rest. Tomorrow, again.", font=f_semi(16), fill=th.text_mid)
        else:
            _spaced(d, (px, y + 10), "REST", f_black(14), th.text_dim, spacing=1.6)
            d.text((px, y + 36), "Sleep is part of the work.", font=f_bold(20), fill=th.text_hi)
            d.text((px, y + 62), "Tomorrow, begin again.", font=f_semi(16), fill=th.text_mid)

    def _then_line(self, d, snap: DaySnapshot, th: Theme, x: int, y: int, w: int) -> None:
        if snap.current is None:
            return
        nxt = snap.next_task
        if nxt is None:
            return
        lead = f"THEN {fmt_hhmm(nxt.start_min)}"
        lw = _spaced(d, (x, y + 2), lead, f_black(13), th.text_dim, spacing=1.4)
        d.text((x + lw + 10, y - 1), _ellipsize(d, nxt.title, f_semi(16), w - lw - 10), font=f_semi(16), fill=th.text_mid)

    # ---- memento mori footer with rotating quote ----

    def _memento(self, d, snap: DaySnapshot, th: Theme, quote: Tuple[str, str], x: int, y: int, w: int, bottom: int) -> None:
        label_w = _spaced(d, (x, y), "MEMENTO MORI", f_black(13), th.critical, spacing=2.0)
        days_left = snap.days_in_year - snap.day_of_year
        if snap.life_weeks_lived is not None and snap.life_weeks_total:
            options = [
                f"WEEK {snap.life_weeks_lived:,} OF {snap.life_weeks_total:,}",
                f"WEEK {snap.life_weeks_lived:,}/{snap.life_weeks_total:,}",
            ]
        else:
            options = [f"{days_left} DAYS LEFT IN {snap.now.year}", f"{days_left} DAYS LEFT"]
        right = next((o for o in options if _spaced_w(d, o, f_bold(13), 1.2) <= w - label_w - 14), None)
        top = y + 22
        if right is not None:
            _spaced(d, (x + w, y), right, f_bold(13), th.text_mid, spacing=1.2, anchor="ra")
        else:
            _spaced(d, (x, y + 18), options[0], f_bold(13), th.text_mid, spacing=1.2)
            top = y + 40

        avail = bottom - top
        if self._last_area != (w, avail):
            self._last_area = (w, avail)
        text, author = quote
        size, lines = self._layout_quote(d, text, w, avail - (16 if author else 0))
        if size < 15:
            # Too long for this space: show the creed-safe short fallback
            text, author = ("Remember that you must die. Then live.", "Memento mori")
            size, lines = self._layout_quote(d, text, w, avail - 16)
        line_h = size + 4
        block = len(lines) * line_h + (18 if author else 0)
        ty = top + max(0, (avail - block) // 2)
        for ln in lines:
            d.text((x + w // 2, ty), ln, font=f_quote(size), fill=th.quote, anchor="ma")
            ty += line_h
        if author:
            _spaced(d, (x + w // 2, ty + 2), author.upper(), f_bold(12), th.author, spacing=1.6, anchor="ma")

    def _layout_quote(self, d, text: str, w: int, avail: int) -> Tuple[int, List[str]]:
        for size in (19, 18, 17, 16, 15):
            lines = _wrap(d, f"\u201c{text}\u201d", f_quote(size), w)
            if len(lines) * (size + 4) <= avail:
                return size, lines
        return 14, _wrap(d, f"\u201c{text}\u201d", f_quote(14), w)
