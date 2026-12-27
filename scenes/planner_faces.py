"""Five more planner faces that cycle with "Memento": Orbit, Horizon, Hourglass, Garden, Path.

Every face is the same event tracker (what you're doing now, how much of it is left, what's next, and
the DONE? prompt) under a different living picture of the day:
- Orbit:     your day as a ring around a sun; every event is an arc, you are the planet moving round it.
- Horizon:   the real sky for this hour (dawn, day, dusk, night) over layered mountains, clouds drifting.
- Hourglass: the current block as sand; the top holds what's left, a thin stream keeps falling.
- Garden:    a tree with one branch tip per checklist item: done = leaf or flower, skipped = fallen leaf.
- Path:      a winding road from waking to sleep; milestones are your events, a traveler walks it.

Built for the slow USB link: the picture is drawn once (supersampled, cached) and only small sprites
move (a moon, two clouds, a sand stream, a falling leaf, the traveler's steps) at 2 frames per second.
Nothing flashes.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from core.planner import CATEGORIES, DaySnapshot, TaskView, fmt_hhmm
from scenes.planner_screen import (
    Theme,
    _ellipsize,
    _fmt_dur,
    _lerp,
    _spaced,
    _spaced_w,
    _wrap,
    f_black,
    f_bold,
    f_num,
    f_semi,
)

RGB = Tuple[int, int, int]
Box = Tuple[int, int, int, int]  # x, y, w, h

FACE_ORDER = ("memento", "orbit", "horizon", "hourglass", "garden", "path")
FACE_LABELS = {
    "memento": "Memento",
    "orbit": "Orbit",
    "horizon": "Horizon",
    "hourglass": "Hourglass",
    "garden": "Garden",
    "path": "Path",
}
OK_GREEN: RGB = (60, 214, 136)
SS = 2  # supersampling for the cached picture


def face_at(ts: float, faces: Sequence[str], period_s: int) -> str:
    on = [f for f in FACE_ORDER if f in faces] or ["memento"]
    return on[int(ts // max(10, period_s)) % len(on)]


def split_layout(w: int, h: int) -> Tuple[Box, Box]:
    """(picture box, info panel box)."""
    if w > h:
        return (0, 0, 296, h), (300, 0, w - 300, h)
    return (0, 0, w, 290), (0, 290, w, h - 290)


def _cat(v: TaskView) -> RGB:
    return CATEGORIES.get(v.category, CATEGORIES["focus"])[1]


def _state_sig(snap: DaySnapshot) -> Tuple[Any, ...]:
    return tuple((v.id, v.done, v.skipped, v.status) for v in snap.tasks if v.check)


def _checks(snap: DaySnapshot) -> List[TaskView]:
    return [v for v in snap.tasks if v.check]


def _item_color(v: TaskView, th: Theme) -> RGB:
    c = _cat(v)
    if v.done:
        return c
    if v.skipped:
        return _lerp((200, 70, 70), th.bg, 0.45)
    if v.status == "past":
        return _lerp(th.prompt, th.bg, 0.35)
    if v.status == "current":
        return _lerp(c, (255, 255, 255), 0.15)
    return _lerp(c, th.bg, 0.6)


# ---------------------------------------------------------------------------
# Shared event panel: NOW (+ time left), NEXT (+ in how long), DONE? prompt
# ---------------------------------------------------------------------------


def panel_key(snap: DaySnapshot) -> Tuple[Any, ...]:
    cur, nxt, pen = snap.current, snap.next_task, snap.pending
    return (
        snap.now.strftime("%H:%M"),
        (cur.id, cur.done, cur.skipped, cur.remaining_min, int(cur.progress * 40)) if cur else None,
        (nxt.id, nxt.title) if nxt else None,
        pen.id if pen else None,
        snap.done_count,
        snap.total_count,
    )


def draw_panel(canvas: Image.Image, d: ImageDraw.ImageDraw, box: Box, snap: DaySnapshot, th: Theme, accent: RGB,
               list_keys: bool = True) -> None:
    x, y, w, h = box
    land = w < 240
    pad = 12 if land else 14
    px, inner = x + pad, w - 2 * pad
    d.rectangle((x, y, x + w - 1, y + h - 1), fill=th.bg)
    d.rectangle((px, y + 2, x + w - pad, y + 3), fill=_lerp(accent, th.bg, 0.55))
    cur, nxt = snap.current, snap.next_task
    ty = y + 10

    # NOW
    lab = "NOW" if cur is not None else "BETWEEN THINGS"
    _spaced(d, (px, ty), lab, f_black(13), accent, spacing=1.6)
    d.text((x + w - pad, ty - 3), snap.now.strftime("%H:%M"), font=f_num(18), fill=th.text_mid, anchor="ra")
    ty += 20
    title_font = f_bold(19 if land else 21)
    if cur is not None:
        lines = _wrap(d, cur.title, title_font, inner)
        if len(lines) > 2:
            lines = [lines[0], _ellipsize(d, " ".join(lines[1:]), title_font, inner)]
        for ln in lines:
            d.text((px, ty), ln, font=title_font, fill=th.text_hi)
            ty += 24
        ty += 4
        left_txt = "DONE" if cur.done else f"{_fmt_dur(cur.remaining_min).upper()} LEFT"
        lw = d.textlength(left_txt, font=f_black(14))
        bar_x1 = x + w - pad - lw - 10
        col = OK_GREEN if cur.done else _cat(cur)
        d.rounded_rectangle((px, ty + 3, bar_x1, ty + 11), radius=4, fill=th.ash)
        fw = (bar_x1 - px) * max(0.0, min(1.0, cur.progress))
        if fw > 8:
            d.rounded_rectangle((px, ty + 3, px + fw, ty + 11), radius=4, fill=col)
        d.text((x + w - pad, ty + 7), left_txt, font=f_black(14), fill=OK_GREEN if cur.done else th.text_hi, anchor="rm")
        ty += 22
    else:
        d.text((px, ty), "Breathe. Reset.", font=title_font, fill=th.text_hi)
        ty += 30

    # NEXT
    bottom_reserved = 24
    if nxt is not None and ty < y + h - bottom_reserved - 40:
        ty += 4
        in_min = int(round(nxt.start_min - snap.minute_of_day))
        right = f"IN {_fmt_dur(in_min).upper()}" if in_min <= 180 else fmt_hhmm(nxt.start_min)
        _spaced(d, (px, ty), "NEXT", f_black(13), th.text_dim, spacing=1.6)
        _spaced(d, (x + w - pad, ty), right, f_bold(13), th.warm, spacing=1.2, anchor="ra")
        ty += 19
        nf = f_semi(17)
        nlines = _wrap(d, nxt.title, nf, inner)
        max_lines = 2 if (y + h - bottom_reserved - ty) > 44 else 1
        if len(nlines) > max_lines:
            nlines = nlines[: max_lines - 1] + [_ellipsize(d, " ".join(nlines[max_lines - 1:]), nf, inner)]
        for ln in nlines:
            d.text((px, ty), ln, font=nf, fill=th.text_mid)
            ty += 21

    # LATER: the next anchor after NEXT (class, prayer or a block you're asked about)
    later = None
    if nxt is not None:
        ups = [v for v in snap.tasks if v.status == "upcoming" and v.start_min > nxt.start_min and v.check
               and (v.prompt or v.kind in ("class", "prayer"))]
        later = ups[0] if ups else None
    if later is not None and ty <= y + h - bottom_reserved - 26 and inner >= 200:
        ty += 6
        lead = f"LATER {fmt_hhmm(later.start_min)}"
        lw = _spaced(d, (px, ty + 2), lead, f_black(12), th.text_dim, spacing=1.3)
        d.text((px + lw + 8, ty), _ellipsize(d, later.title, f_semi(15), inner - lw - 8), font=f_semi(15), fill=th.text_dim)

    # DONE? prompt / day count
    by = y + h - 21
    if snap.pending is not None:
        kw = 30 if list_keys else 0
        label = "DONE? " + snap.pending.title.upper()
        font = f_black(13)
        while _spaced_w(d, label, font, 1.2) > inner - kw - 6 and len(label) > 8:
            label = label[:-2].rstrip() + "…"
        _spaced(d, (px, by), label, font, th.prompt, spacing=1.2)
        if list_keys:
            from scenes.checklist_screen import _keys

            _keys(canvas, x + w - pad - kw, by + 1, 14, ("up", "down"), th.text_hi, th.card_border)
    elif snap.total_count:
        txt = f"{snap.done_count}/{snap.total_count} DONE TODAY"
        all_done = snap.done_count == snap.total_count
        _spaced(d, (px, by), txt, f_bold(13), OK_GREEN if all_done else th.text_dim, spacing=1.3)
        # tiny progress pips
        n = snap.total_count
        pw = min(6.0, (inner - _spaced_w(d, txt, f_bold(13), 1.3) - 14) / max(1, n))
        if pw >= 2:
            sx = x + w - pad - pw * n
            for i, v in enumerate(_checks(snap)):
                c = OK_GREEN if v.done else (_lerp((200, 70, 70), th.bg, 0.4) if v.skipped else th.ash)
                d.rectangle((sx + i * pw, by + 5, sx + i * pw + max(1, pw - 2), by + 11), fill=c)


# ---------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------


class Face:
    name = "face"

    def accent(self, snap: DaySnapshot, th: Theme) -> RGB:
        return th.accent

    def static_key(self, snap: DaySnapshot) -> Tuple[Any, ...]:
        return ()

    def draw_static(self, img: Image.Image, snap: DaySnapshot, th: Theme) -> None:  # supersampled image
        raise NotImplementedError

    def anim_key(self, snap: DaySnapshot, t: float) -> Tuple[Any, ...]:
        return ()

    def draw_anim(self, canvas: Image.Image, d: ImageDraw.ImageDraw, box: Box, snap: DaySnapshot, t: float, th: Theme) -> None:
        pass


def _stars(d: ImageDraw.ImageDraw, w: int, h: int, seed: int, n: int, cols: Sequence[RGB], max_y: Optional[int] = None) -> None:
    rnd = random.Random(seed)
    for _ in range(n):
        sx, sy = rnd.randrange(w), rnd.randrange(max_y or h)
        r = rnd.choice((1, 1, 1, 2)) * SS // 2
        d.ellipse((sx - r, sy - r, sx + r, sy + r), fill=rnd.choice(cols))


# ---- Orbit ----------------------------------------------------------------


class OrbitFace(Face):
    name = "orbit"

    def _geom(self, w: int, h: int) -> Tuple[float, float, float]:
        cx, cy = w / 2, h / 2 + 2
        return cx, cy, min(w, h) / 2 - 26

    @staticmethod
    def _ang(minute: float) -> float:
        return math.radians(minute / 1440.0 * 360.0 - 90.0)

    def static_key(self, snap):
        return (snap.now.date(), _state_sig(snap), snap.now.hour)

    def draw_static(self, img, snap, th):
        W, H = img.size
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, H), fill=th.bg)
        _stars(d, W, H, snap.now.date().toordinal(), 70, (th.text_dim, th.ash, th.text_mid))
        cx, cy, R = self._geom(W, H)
        # faint guide orbits
        for rr, col in ((R * 0.62, _lerp(th.ash, th.bg, 0.4)), (R + 16 * SS, _lerp(th.ash, th.bg, 0.55))):
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=col, width=SS)
        d.ellipse((cx - R, cy - R, cx + R, cy + R), outline=th.ash, width=6 * SS)
        # spent part of the day
        now_deg = snap.minute_of_day / 1440 * 360 - 90
        d.arc((cx - R, cy - R, cx + R, cy + R), -90, now_deg, fill=_lerp(th.ash, th.text_dim, 0.25), width=6 * SS)
        # event arcs
        for v in _checks(snap):
            a0 = v.start_min / 1440 * 360 - 90
            a1 = max(a0 + 1.2, v.end_min / 1440 * 360 - 90 - 0.4)
            wid = (15 if v.status == "current" else 9) * SS
            d.arc((cx - R, cy - R, cx + R, cy + R), a0, a1, fill=_item_color(v, th), width=wid)
        # hour ticks + labels
        for hr in range(24):
            a = self._ang(hr * 60)
            r0, r1 = R + 10 * SS, R + (16 if hr % 6 == 0 else 13) * SS
            d.line((cx + r0 * math.cos(a), cy + r0 * math.sin(a), cx + r1 * math.cos(a), cy + r1 * math.sin(a)),
                   fill=th.text_dim if hr % 6 == 0 else th.ash, width=SS * (2 if hr % 6 == 0 else 1))
        # sun
        glow = [(48, 0.86), (40, 0.72), (33, 0.5)]
        for rr, k in glow:
            rr *= SS
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=_lerp(th.h_evening, th.bg, k))
        rr = 27 * SS
        d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=th.h_morning)
        d.text((cx, cy - 2 * SS), f"{snap.done_count}", font=f_num(24 * SS), fill=th.bg, anchor="mm")
        d.text((cx, cy + 15 * SS), f"OF {snap.total_count}", font=f_bold(9 * SS), fill=_lerp(th.bg, th.h_morning, 0.3), anchor="mm")

    def anim_key(self, snap, t):
        return (int(snap.minute_of_day), int(t * 2) % 16)

    def draw_anim(self, canvas, d, box, snap, t, th):
        bx, by, w, h = box
        cx, cy, R = self._geom(w * SS, h * SS)
        cx, cy, R = bx + cx / SS, by + cy / SS, R / SS
        a = self._ang(snap.minute_of_day)
        px, py = cx + R * math.cos(a), cy + R * math.sin(a)
        d.ellipse((px - 9, py - 9, px + 9, py + 9), fill=th.bg)
        d.ellipse((px - 7, py - 7, px + 7, py + 7), fill=th.text_hi, outline=th.accent, width=2)
        ma = (int(t * 2) % 16) / 16 * 2 * math.pi
        mx, my = px + 15 * math.cos(ma), py + 15 * math.sin(ma)
        d.ellipse((mx - 3, my - 3, mx + 3, my + 3), fill=th.text_mid)


# ---- Horizon --------------------------------------------------------------

_SKY: Tuple[Tuple[float, RGB, RGB], ...] = (
    (0.0, (4, 6, 16), (14, 18, 40)),
    (5.3, (8, 10, 28), (36, 30, 66)),
    (6.6, (40, 48, 108), (246, 150, 98)),
    (8.2, (66, 116, 186), (176, 208, 232)),
    (15.0, (58, 106, 180), (168, 202, 232)),
    (16.8, (48, 56, 116), (244, 138, 80)),
    (18.2, (22, 20, 52), (96, 52, 92)),
    (19.6, (6, 8, 20), (18, 20, 44)),
    (24.0, (4, 6, 16), (14, 18, 40)),
)


def sky_hour(snap: DaySnapshot) -> float:
    """Map real time onto the sky table, whose sunrise is ~07:00 and sunset ~17:36."""
    h = snap.minute_of_day / 60
    if not snap.sun:
        return h
    sr, ss = snap.sun[0] / 60, snap.sun[1] / 60
    if h < sr:
        return h * 7.0 / max(0.5, sr)
    if h < ss:
        return 7.0 + (h - sr) * 10.6 / max(0.5, ss - sr)
    return 17.6 + (h - ss) * 6.4 / max(0.5, 24 - ss)


def sky_colors(hour: float) -> Tuple[RGB, RGB]:
    for (h0, t0, b0), (h1, t1, b1) in zip(_SKY, _SKY[1:]):
        if h0 <= hour <= h1:
            k = (hour - h0) / max(1e-6, h1 - h0)
            return _lerp(t0, t1, k), _lerp(b0, b1, k)
    return _SKY[0][1], _SKY[0][2]


def _ridge(w: int, base: float, amp: float, seed: int) -> List[Tuple[float, float]]:
    rnd = random.Random(seed)
    phases = [rnd.uniform(0, 6.28) for _ in range(3)]
    freqs = [rnd.uniform(1.2, 2.2), rnd.uniform(3.0, 5.0), rnd.uniform(7.0, 11.0)]
    pts = []
    for i in range(0, w + 1, max(1, w // 80)):
        u = i / w
        y = base - amp * (0.55 * math.sin(u * freqs[0] * math.pi + phases[0]) + 0.3 * math.sin(u * freqs[1] * math.pi + phases[1])
                          + 0.15 * math.sin(u * freqs[2] * math.pi + phases[2]))
        pts.append((i, y))
    return pts


class HorizonFace(Face):
    name = "horizon"

    def accent(self, snap, th):
        top, bot = sky_colors(sky_hour(snap))
        return _lerp(bot, (255, 255, 255), 0.25)

    def static_key(self, snap):
        return (snap.now.date(), int(snap.minute_of_day // 5))

    def draw_static(self, img, snap, th):
        W, H = img.size
        d = ImageDraw.Draw(img)
        hour = sky_hour(snap)
        top, bot = sky_colors(hour)
        horizon = int(H * 0.64)
        for yy in range(0, horizon + 1, SS):
            k = (yy / horizon) ** 1.3
            d.rectangle((0, yy, W, yy + SS), fill=_lerp(top, bot, k))
        dark = 1.0 - min(1.0, sum(top) / 300)
        if dark > 0.35:
            _stars(d, W, H, 77 + snap.now.date().toordinal(), int(60 * dark), ((200, 205, 230), (130, 140, 170)), horizon - 40 * SS)
        # sun between sunrise (7.0) and sunset (17.6) on the mapped clock, else the moon
        daytime = 6.7 <= hour <= 17.9
        if daytime:
            u = (hour - 6.7) / 11.2
            col, r = (255, 222, 150) if 8 < hour < 16.5 else (255, 170, 100), 15 * SS
        else:
            u = ((hour - 17.9) % 24) / 12.8
            col, r = (226, 230, 246), 11 * SS
        sx = W * (0.1 + 0.8 * u)
        sy = horizon - math.sin(math.pi * u) * (horizon - 34 * SS)
        for rr, k in ((r * 2.6, 0.9), (r * 1.8, 0.75)):
            d.ellipse((sx - rr, sy - rr, sx + rr, sy + rr), fill=_lerp(col, _lerp(top, bot, sy / horizon), k))
        d.ellipse((sx - r, sy - r, sx + r, sy + r), fill=col)
        if not daytime:  # crescent
            d.ellipse((sx - r + 5 * SS, sy - r - 2 * SS, sx + r + 5 * SS, sy + r - 2 * SS), fill=_lerp(top, bot, sy / horizon))
        # mountain layers, far to near
        seed = 11
        layers = [(horizon - 6 * SS, 30 * SS, 0.45), (horizon + 18 * SS, 26 * SS, 0.68), (horizon + 44 * SS, 18 * SS, 0.86)]
        for i, (base, amp, k) in enumerate(layers):
            pts = _ridge(W, base, amp, seed + i)
            col = _lerp(_lerp(bot, top, 0.4), (4, 4, 8), k)
            d.polygon(pts + [(W, H), (0, H)], fill=col)
        # lake reflection strip
        ly = H - 22 * SS
        d.rectangle((0, ly, W, H), fill=_lerp(_lerp(bot, top, 0.5), (4, 4, 8), 0.75))
        for k in range(5):
            yy = ly + 4 * SS + k * 3 * SS
            x0 = sx - (30 - k * 5) * SS
            d.line((x0, yy, x0 + (60 - k * 10) * SS, yy), fill=_lerp(col, (4, 4, 8), 0.55 + k * 0.08), width=SS)

    def anim_key(self, snap, t):
        return (int(t * 2),)

    def draw_anim(self, canvas, d, box, snap, t, th):
        bx, by, w, h = box
        top, bot = sky_colors(sky_hour(snap))
        horizon = int(h * 0.64)
        night = sum(top) < 120
        cloud = _lerp((236, 238, 246), _lerp(top, bot, 0.4), 0.55 if night else 0.2)
        for i, (speed, y0, scale) in enumerate(((3.0, 0.22, 1.0), (2.0, 0.40, 0.7))):
            span = w + 90
            cx = bx + ((t * speed + i * 150) % span) - 45
            cy = by + int(horizon * y0)
            s = scale
            for ox, oy, rx, ry in ((0, 0, 20, 7), (-14, 3, 12, 5), (14, 2, 14, 6), (4, -5, 11, 6)):
                d.ellipse((cx + ox * s - rx * s, cy + oy * s - ry * s, cx + ox * s + rx * s, cy + oy * s + ry * s), fill=cloud)


# ---- Hourglass ------------------------------------------------------------


class HourglassFace(Face):
    name = "hourglass"

    def accent(self, snap, th):
        return _cat(snap.current) if snap.current else th.accent

    def static_key(self, snap):
        cur = snap.current
        return (cur.id if cur else None, int(cur.progress * 60) if cur else None, cur.done if cur else None,
                (snap.next_task.id if snap.next_task else None), int(snap.minute_of_day) if cur is None else 0)

    def _sand_col(self, snap, th) -> RGB:
        return _lerp(_cat(snap.current), th.h_morning, 0.35) if snap.current else th.h_morning

    def draw_static(self, img, snap, th):
        W, H = img.size
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, H), fill=th.bg)
        cx, top, bot = W / 2, 22 * SS, H - 16 * SS
        mid = (top + bot) / 2
        half = min((bot - top) * 0.29, W * 0.2)
        neck = 4 * SS
        glass = _lerp(th.text_dim, th.bg, 0.2)

        def bulb(sign: int) -> List[Tuple[float, float]]:
            pts = []
            for i in range(0, 41):
                u = i / 40  # 0 at rim, 1 at neck
                y = (top + 8 * SS) + u * (mid - top - 8 * SS) if sign < 0 else (bot - 8 * SS) - u * (bot - 8 * SS - mid)
                width = neck + (half - neck) * (math.cos(u * math.pi / 2) ** 0.8)
                pts.append((y, width))
            return pts

        topb, botb = bulb(-1), bulb(1)
        sand = self._sand_col(snap, th)
        cur = snap.current
        left = 1.0 - (cur.progress if cur else 1.0)
        if cur is not None and cur.done:
            left = 0.0
        # sand in the top bulb: fills from the neck up to `left` of the height
        for (y, wid) in topb:
            frac = (y - (top + 8 * SS)) / (mid - top - 8 * SS)  # 0 rim .. 1 neck
            if frac >= 1.0 - left * 0.92:
                d.line((cx - wid + 3 * SS, y, cx + wid - 3 * SS, y), fill=sand, width=SS * 3)
        # pile in the bottom bulb
        done_frac = 1.0 - left
        pile_h = (bot - 8 * SS - mid) * 0.9 * done_frac
        for (y, wid) in botb:
            depth = (bot - 8 * SS) - y
            if depth <= pile_h:
                mound = 1.0 - (depth / max(1, pile_h)) ** 2 * 0.0
                ww = (wid - 3 * SS) * (1.0 - max(0.0, (depth - pile_h * 0.55) / max(1, pile_h * 0.45)) * 0.85)
                d.line((cx - ww * mound, y, cx + ww * mound, y), fill=_lerp(sand, th.bg, 0.12), width=SS * 3)
        # glass outline
        for pts in (topb, botb):
            d.line([(cx - wd, y) for y, wd in pts], fill=glass, width=2 * SS)
            d.line([(cx + wd, y) for y, wd in pts], fill=glass, width=2 * SS)
        # caps + posts
        cap = _lerp(th.h_evening, th.bg, 0.25)
        d.rounded_rectangle((cx - half - 16 * SS, top, cx + half + 16 * SS, top + 8 * SS), radius=3 * SS, fill=cap)
        d.rounded_rectangle((cx - half - 16 * SS, bot - 8 * SS, cx + half + 16 * SS, bot), radius=3 * SS, fill=cap)
        for sx in (cx - half - 11 * SS, cx + half + 11 * SS):
            d.rectangle((sx - 2 * SS, top + 8 * SS, sx + 2 * SS, bot - 8 * SS), fill=_lerp(cap, th.bg, 0.35))
        # side numbers
        lx = (cx - half - 16 * SS) / 2
        rx = (W + cx + half + 16 * SS) / 2
        if cur is not None:
            big = f"{max(0, cur.remaining_min)}"
            if cur.done:
                d.text((lx, mid - 8 * SS), "DONE", font=f_black(15 * SS), fill=OK_GREEN, anchor="mm")
            else:
                d.text((lx, mid - 10 * SS), big, font=f_num(34 * SS), fill=th.text_hi, anchor="mm")
                d.text((lx, mid + 16 * SS), "MIN LEFT", font=f_bold(10 * SS), fill=th.text_dim, anchor="mm")
            span = cur.end_min - cur.start_min
            d.text((rx, mid - 10 * SS), f"{span}", font=f_num(24 * SS), fill=th.text_mid, anchor="mm")
            d.text((rx, mid + 12 * SS), "MIN BLOCK", font=f_bold(10 * SS), fill=th.text_dim, anchor="mm")
        else:
            nxt = snap.next_task
            if nxt is not None:
                gap = int(round(nxt.start_min - snap.minute_of_day))
                d.text((lx, mid - 10 * SS), f"{gap}", font=f_num(30 * SS), fill=th.text_hi, anchor="mm")
                d.text((lx, mid + 14 * SS), "MIN FREE", font=f_bold(10 * SS), fill=th.text_dim, anchor="mm")

    def anim_key(self, snap, t):
        return (int(t * 3) % 6, snap.current.id if snap.current else None)

    def draw_anim(self, canvas, d, box, snap, t, th):
        cur = snap.current
        if cur is None or cur.done or cur.remaining_min <= 0:
            return
        bx, by, w, h = box
        cx = bx + w / 2
        top, bot = by + 22, by + h - 16
        mid = (top + bot) / 2
        pile_top = (bot - 8) - (bot - 8 - mid) * 0.9 * cur.progress
        sand = self._sand_col(snap, th)
        phase = int(t * 3) % 6
        y = mid + 2
        k = 0
        while y < pile_top - 2:
            if (k + phase) % 3 != 0:
                d.rectangle((cx - 1, y, cx, y + 1), fill=sand)
            y += 3
            k += 1
        # a grain hopping on the pile
        hop = (0, -2, -3, -2, 0, 0)[phase]
        d.rectangle((cx + 3, pile_top + hop - 1, cx + 4, pile_top + hop), fill=_lerp(sand, (255, 255, 255), 0.3))


# ---- Garden ---------------------------------------------------------------


class GardenFace(Face):
    name = "garden"

    def accent(self, snap, th):
        return (120, 210, 110)

    def _tree(self, W: int, H: int, seed: int):
        """Branch segments and tips (supersampled coordinates), deterministic per week."""
        rnd = random.Random(seed)
        segs: List[Tuple[Tuple[float, float], Tuple[float, float], float]] = []
        tips: List[Tuple[float, float]] = []

        def grow(x, y, ang, length, width, depth):
            x2, y2 = x + length * math.cos(ang), y - length * math.sin(ang)
            segs.append(((x, y), (x2, y2), width))
            if depth == 0:
                tips.append((x2, y2))
                return
            spread = rnd.uniform(0.32, 0.52)
            for s in (-1, 1):
                grow(x2, y2, ang + s * spread + rnd.uniform(-0.12, 0.12), length * rnd.uniform(0.68, 0.8),
                     max(SS, width * 0.66), depth - 1)

        grow(W / 2, H - 30 * SS, math.pi / 2, H * 0.24, 9 * SS, 5)
        tips.sort(key=lambda p: (round(math.atan2(H - p[1], p[0] - W / 2), 2)))
        return segs, tips

    def static_key(self, snap):
        return (snap.now.date(), _state_sig(snap))

    def draw_static(self, img, snap, th):
        W, H = img.size
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, H), fill=th.bg)
        seed = snap.now.date().isocalendar()[1]
        segs, tips = self._tree(W, H, seed)
        # soft moon glow behind the crown
        gx, gy = W / 2, H * 0.36
        for rr, k in ((120, 0.93), (90, 0.88), (62, 0.82)):
            rr *= SS
            d.ellipse((gx - rr, gy - rr, gx + rr, gy + rr), fill=_lerp((60, 90, 60), th.bg, k))
        bark = (92, 66, 48)
        for (a, b, wd) in segs:
            d.line((a, b), fill=bark, width=int(wd))
        # ground
        gy0 = H - 30 * SS
        d.ellipse((W * 0.12, gy0 - 6 * SS, W * 0.88, gy0 + 16 * SS), fill=(28, 44, 26))
        rnd = random.Random(seed + 3)
        for _ in range(70):
            x = rnd.uniform(W * 0.14, W * 0.86)
            d.line((x, gy0 + rnd.uniform(-2, 6) * SS, x + rnd.uniform(-3, 3) * SS, gy0 - rnd.uniform(3, 8) * SS),
                   fill=rnd.choice(((60, 120, 50), (80, 150, 60), (46, 96, 40))), width=SS)
        checks = _checks(snap)
        n = len(checks)
        if not n:
            return
        step = len(tips) / n
        fallen = 0
        for i, v in enumerate(checks):
            tx, ty = tips[min(len(tips) - 1, int(i * step + step / 2))]
            if v.done:
                if v.kind == "prayer":
                    for k in range(5):
                        a = k * 2 * math.pi / 5
                        px, py = tx + 5 * SS * math.cos(a), ty + 5 * SS * math.sin(a)
                        d.ellipse((px - 4 * SS, py - 4 * SS, px + 4 * SS, py + 4 * SS), fill=(246, 240, 226))
                    d.ellipse((tx - 3 * SS, ty - 3 * SS, tx + 3 * SS, ty + 3 * SS), fill=(250, 200, 70))
                else:
                    c = _lerp(_cat(v), (90, 200, 90), 0.55)
                    d.ellipse((tx - 7 * SS, ty - 5 * SS, tx + 7 * SS, ty + 5 * SS), fill=c)
                    d.line((tx - 5 * SS, ty, tx + 5 * SS, ty), fill=_lerp(c, (20, 40, 20), 0.45), width=SS)
            elif v.skipped:
                fx = W * 0.2 + (fallen * 37 % 60) * W / 100
                fallen += 1
                d.ellipse((fx - 6 * SS, gy0 + 2 * SS, fx + 6 * SS, gy0 + 7 * SS), fill=(140, 96, 52))
            elif v.status == "current":
                d.ellipse((tx - 8 * SS, ty - 8 * SS, tx + 8 * SS, ty + 8 * SS), outline=th.accent, width=2 * SS)
                d.ellipse((tx - 4 * SS, ty - 4 * SS, tx + 4 * SS, ty + 4 * SS), fill=(150, 220, 110))
            elif v.status == "past":
                d.ellipse((tx - 4 * SS, ty - 4 * SS, tx + 4 * SS, ty + 4 * SS), fill=_lerp(th.prompt, th.bg, 0.2))
            else:
                d.ellipse((tx - 3 * SS, ty - 3 * SS, tx + 3 * SS, ty + 3 * SS), fill=(70, 96, 66))
        d.text((W / 2, 12 * SS), "WHAT YOU DO DAILY GROWS", font=f_bold(10 * SS), fill=_lerp((120, 200, 110), th.bg, 0.35), anchor="mt")

    def anim_key(self, snap, t):
        return (int(t * 2) % 28,)

    def draw_anim(self, canvas, d, box, snap, t, th):
        bx, by, w, h = box
        k = int(t * 2) % 28  # one leaf drifts down over 14 s
        rnd = random.Random(int(t // 14))
        x0 = bx + w * rnd.uniform(0.3, 0.7)
        y = by + h * 0.25 + k * (h * 0.55 / 28)
        x = x0 + 8 * math.sin(k / 3.0)
        col = (200, 160, 70) if rnd.random() < 0.5 else (120, 190, 90)
        d.ellipse((x - 3, y - 2, x + 3, y + 2), fill=col)


# ---- Path -----------------------------------------------------------------


class PathFace(Face):
    name = "path"

    def accent(self, snap, th):
        return th.warm

    def _span(self, snap) -> Tuple[int, int]:
        items = snap.tasks
        if not items:
            return 6 * 60, 23 * 60
        return items[0].start_min, max(items[0].start_min + 60, min(1440, items[-1].start_min))

    def _pt(self, u: float, W: float, H: float) -> Tuple[float, float]:
        top, bot = 40 * SS, H - 26 * SS
        y = bot - u * (bot - top)
        x = W / 2 + math.sin(u * math.pi * 2.4 + 0.3) * W * 0.30 * (1 - 0.35 * u)
        return x, y

    def _u(self, minute: float, snap) -> float:
        a, b = self._span(snap)
        return max(0.0, min(1.0, (minute - a) / max(1, b - a)))

    def static_key(self, snap):
        return (snap.now.date(), _state_sig(snap), int(snap.minute_of_day // 5))

    def draw_static(self, img, snap, th):
        W, H = img.size
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, H), fill=th.bg)
        _stars(d, W, H, 5 + snap.now.date().toordinal(), 30, (th.ash, th.text_dim), int(H * 0.3))
        # summit
        peak = [(W * 0.18, 70 * SS), (W * 0.5, 10 * SS), (W * 0.82, 70 * SS)]
        d.polygon(peak, fill=_lerp(th.card_border, th.bg, 0.3))
        d.polygon([(W * 0.42, 26 * SS), (W * 0.5, 10 * SS), (W * 0.58, 26 * SS), (W * 0.52, 22 * SS), (W * 0.47, 27 * SS)],
                  fill=th.text_mid)
        fx, fy = W * 0.5, 10 * SS
        d.line((fx, fy, fx, fy - 16 * SS), fill=th.text_mid, width=SS)
        d.polygon([(fx, fy - 16 * SS), (fx + 11 * SS, fy - 12 * SS), (fx, fy - 8 * SS)], fill=th.warm)
        # road: shadow, body, travelled part
        pts = [self._pt(i / 120, W, H) for i in range(121)]
        d.line(pts, fill=_lerp(th.ash, th.bg, 0.3), width=16 * SS, joint="curve")
        d.line(pts, fill=th.ash, width=11 * SS, joint="curve")
        un = self._u(snap.minute_of_day, snap)
        walked = [p for i, p in enumerate(pts) if i / 120 <= un]
        if len(walked) > 1:
            d.line(walked, fill=_lerp(th.warm, th.ash, 0.45), width=5 * SS, joint="curve")
        # home at the start
        hx, hy = pts[0]
        d.polygon([(hx - 10 * SS, hy + 2 * SS), (hx, hy - 9 * SS), (hx + 10 * SS, hy + 2 * SS)], fill=th.text_dim)
        d.rectangle((hx - 7 * SS, hy + 2 * SS, hx + 7 * SS, hy + 12 * SS), fill=th.text_dim)
        d.rectangle((hx - 2 * SS, hy + 5 * SS, hx + 2 * SS, hy + 12 * SS), fill=th.h_morning)
        # milestones: classes, prayers and the blocks you're asked about
        for v in snap.tasks:
            if not v.check or not (v.prompt or v.kind in ("class", "prayer")):
                continue
            x, y = self._pt(self._u(v.start_min, snap), W, H)
            r = (8 if v.status == "current" else 6) * SS
            if v.done:
                d.ellipse((x - r, y - r, x + r, y + r), fill=OK_GREEN)
                d.line([(x - 3 * SS, y), (x - SS, y + 3 * SS), (x + 4 * SS, y - 3 * SS)], fill=th.bg, width=2 * SS)
            elif v.skipped:
                d.ellipse((x - r, y - r, x + r, y + r), fill=_lerp((200, 70, 70), th.bg, 0.35))
            elif v.status == "past":
                d.ellipse((x - r, y - r, x + r, y + r), fill=th.bg, outline=th.prompt, width=2 * SS)
            elif v.status == "current":
                d.ellipse((x - r, y - r, x + r, y + r), fill=th.bg, outline=th.accent, width=3 * SS)
            else:
                d.ellipse((x - r, y - r, x + r, y + r), fill=th.bg, outline=_lerp(_cat(v), th.bg, 0.3), width=2 * SS)
        # label the next milestone with its time
        nxt = snap.next_task
        if nxt is not None:
            x, y = self._pt(self._u(nxt.start_min, snap), W, H)
            side = 1 if x < W / 2 else -1
            d.text((x + side * 14 * SS, y), fmt_hhmm(nxt.start_min), font=f_num(13 * SS), fill=th.warm,
                   anchor="lm" if side > 0 else "rm")

    def anim_key(self, snap, t):
        return (int(snap.minute_of_day), int(t * 2) % 2)

    def draw_anim(self, canvas, d, box, snap, t, th):
        bx, by, w, h = box
        x, y = self._pt(self._u(snap.minute_of_day, snap), w * SS, h * SS)
        x, y = bx + x / SS, by + y / SS - 12
        step = int(t * 2) % 2
        col = th.text_hi
        d.ellipse((x - 3, y - 11, x + 3, y - 5), fill=col)  # head
        d.rectangle((x - 3, y - 5, x + 3, y + 2), fill=th.warm)  # cloak
        d.line((x + 5, y - 9, x + 5, y + 8), fill=th.text_dim, width=1)  # staff
        if step:
            d.line((x - 1, y + 2, x - 4, y + 8), fill=col, width=2)
            d.line((x + 1, y + 2, x + 3, y + 8), fill=col, width=2)
        else:
            d.line((x - 1, y + 2, x - 1, y + 8), fill=col, width=2)
            d.line((x + 1, y + 2, x + 1, y + 8), fill=col, width=2)


FACES: Dict[str, Face] = {f.name: f for f in (OrbitFace(), HorizonFace(), HourglassFace(), GardenFace(), PathFace())}


class FacesRenderer:
    """Draws one non-Memento face: cached picture + small sprites + the shared event panel."""

    def __init__(self) -> None:
        self._cache: Dict[Tuple[Any, ...], Image.Image] = {}
        self.list_keys = True

    def content_key(self, name: str, snap: DaySnapshot, t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        f = FACES[name]
        return (name, size, snap.theme, f.static_key(snap), f.anim_key(snap, t), panel_key(snap))

    def draw(self, canvas: Image.Image, name: str, snap: DaySnapshot, t: float, th: Theme) -> None:
        f = FACES[name]
        w, h = canvas.size
        vb, pb = split_layout(w, h)
        key = (name, vb[2], vb[3], th.key, f.static_key(snap))
        pic = self._cache.get(key)
        if pic is None:
            big = Image.new("RGB", (vb[2] * SS, vb[3] * SS), th.bg)
            f.draw_static(big, snap, th)
            pic = big.resize((vb[2], vb[3]), Image.Resampling.LANCZOS)
            if len(self._cache) > 8:
                self._cache.clear()
            self._cache[key] = pic
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=th.bg)
        canvas.paste(pic, (vb[0], vb[1]))
        f.draw_anim(canvas, d, vb, snap, t, th)
        draw_panel(canvas, d, pb, snap, th, f.accent(snap, th), self.list_keys)
