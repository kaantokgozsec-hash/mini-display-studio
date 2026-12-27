"""The round screen-mode selector: seven logos on a ring, the highlighted one in the hub.

Drawn for the slow USB link: positions are fixed and only the highlight moves, so turning the wheel
repaints two logos, the hub and the description line. Every region sits on a solid background and is
returned as a fill hint. The only moving part is the "keeps … in 5s" bar (once a second). No flashing.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, List, Tuple

from PIL import Image, ImageDraw

from core.mode_menu import BY_KEY, ITEMS, ModeMenu
from scenes.checklist_screen import _keys
from scenes.claude_mascot import draw_mascot, mascot_size
from scenes.planner_screen import _lerp, _spaced, _spaced_w, _wrap, f_black, f_bold, f_semi

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]
FillHint = Tuple[Rect, RGB]

SS = 4
BG: RGB = (11, 11, 14)
CARD: RGB = (24, 24, 30)
RING: RGB = (44, 44, 54)
TEXT: RGB = (244, 242, 238)
MID: RGB = (176, 174, 182)
DIM: RGB = (110, 108, 120)

COLORS = {
    "auto": (96, 200, 255),
    "calendar": (255, 150, 72),
    "claude": (217, 119, 87),
    "tokens": (255, 205, 70),
    "tokens_agy": (96, 170, 255),
    "tokens_gpt": (64, 214, 176),
    "tokens_war": (255, 92, 150),
    "checklist": (60, 214, 136),
    "media": (176, 128, 255),
    "story": (255, 110, 170),
}


@lru_cache(maxsize=64)
def logo(key: str, size: int, col: RGB, bg: RGB) -> Image.Image:
    """A mode's logo as an RGBA tile (supersampled). The Claude logo is drawn separately (pixel mascot)."""
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = S / 2
    lw = max(2, int(S * 0.085))
    if key == "auto":  # two arrows chasing each other round a circle, "A" inside
        r = S * 0.38
        box = (c - r, c - r, c + r, c + r)
        for a0 in (200, 20):
            d.arc(box, a0, a0 + 125, fill=col, width=lw)
            a = math.radians(a0 + 125)
            tx, ty = c + r * math.cos(a), c + r * math.sin(a)
            dx, dy = -math.sin(a), math.cos(a)  # tangent (clockwise)
            nx, ny = math.cos(a), math.sin(a)
            h = S * 0.12
            d.polygon([(tx + dx * h * 1.3, ty + dy * h * 1.3), (tx + nx * h, ty + ny * h), (tx - nx * h, ty - ny * h)], fill=col)
        d.text((c, c + S * 0.02), "A", font=f_black(int(S * 0.36)), fill=col, anchor="mm")
    elif key == "calendar":
        m = S * 0.14
        top = S * 0.22
        d.rounded_rectangle((m, top, S - m, S - m * 0.9), radius=int(S * 0.08), outline=col, width=lw)
        d.rectangle((m, top, S - m, top + S * 0.16), fill=col)
        for x in (S * 0.34, S * 0.66):
            d.rounded_rectangle((x - lw * 0.6, top - S * 0.09, x + lw * 0.6, top + S * 0.05), radius=lw, fill=col)
        g0x, g0y, step = S * 0.27, top + S * 0.27, S * 0.155
        for i in range(4):
            for j in range(3):
                if (i, j) == (3, 2):
                    continue
                cx, cy = g0x + i * step, g0y + j * step
                rr = S * 0.035
                d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=col)
        cx, cy = g0x + 3 * step, g0y + 2 * step  # today: a tick
        d.line([(cx - S * 0.06, cy), (cx - S * 0.015, cy + S * 0.045), (cx + S * 0.07, cy - S * 0.06)], fill=col,
               width=lw, joint="curve")
    elif key == "tokens":  # coin with a $ and a sparkle
        r = S * 0.36
        d.ellipse((c - r, c - r, c + r, c + r), fill=col)
        r2 = r * 0.78
        d.ellipse((c - r2, c - r2, c + r2, c + r2), outline=_lerp(col, bg, 0.35), width=max(1, lw // 2))
        d.text((c, c + S * 0.02), "$", font=f_black(int(S * 0.44)), fill=_lerp(col, bg, 0.75), anchor="mm")
        sx, sy, sr = S * 0.84, S * 0.16, S * 0.13
        d.polygon([(sx, sy - sr), (sx + sr * 0.25, sy - sr * 0.25), (sx + sr, sy), (sx + sr * 0.25, sy + sr * 0.25),
                   (sx, sy + sr), (sx - sr * 0.25, sy + sr * 0.25), (sx - sr, sy), (sx - sr * 0.25, sy - sr * 0.25)],
                  fill=col)
    elif key in ("tokens_agy", "tokens_gpt"):  # coin with the app's own sign: ^ lift-off / >_ prompt
        r = S * 0.36
        d.ellipse((c - r, c - r, c + r, c + r), fill=col)
        ink = _lerp(col, bg, 0.75)
        if key == "tokens_agy":
            w2 = S * 0.17
            d.line([(c - w2, c + S * 0.04), (c, c - S * 0.13), (c + w2, c + S * 0.04)], fill=ink, width=lw, joint="curve")
            d.line([(c - w2, c + S * 0.16), (c, c - S * 0.01), (c + w2, c + S * 0.16)], fill=ink, width=lw, joint="curve")
        else:
            d.line([(c - S * 0.17, c - S * 0.11), (c - S * 0.04, c), (c - S * 0.17, c + S * 0.11)], fill=ink, width=lw,
                   joint="curve")
            d.rectangle((c + S * 0.0, c + S * 0.09, c + S * 0.18, c + S * 0.09 + lw), fill=ink)
        sx, sy, sr = S * 0.84, S * 0.16, S * 0.13
        d.polygon([(sx, sy - sr), (sx + sr * 0.25, sy - sr * 0.25), (sx + sr, sy), (sx + sr * 0.25, sy + sr * 0.25),
                   (sx, sy + sr), (sx - sr * 0.25, sy + sr * 0.25), (sx - sr, sy), (sx - sr * 0.25, sy - sr * 0.25)],
                  fill=col)
    elif key == "tokens_war":  # two crossed swords and an impact star
        for flip in (1, -1):
            x0, x1 = (S * 0.2, S * 0.8) if flip == 1 else (S * 0.8, S * 0.2)
            d.line([(x0, S * 0.8), (x1, S * 0.2)], fill=col, width=lw)
            gx = x0 + (x1 - x0) * 0.22
            gy = S * 0.8 - S * 0.6 * 0.22
            g = S * 0.1
            d.line([(gx - g * flip, gy - g), (gx + g * flip, gy + g)], fill=col, width=lw)
        r1, r2 = S * 0.2, S * 0.09
        pts = []
        for i in range(16):
            a = math.pi * 2 * i / 16
            rr = r1 if i % 2 == 0 else r2
            pts.append((c + rr * math.cos(a), S * 0.42 + rr * math.sin(a)))
        d.polygon(pts, fill=_lerp(col, (255, 230, 90), 0.6))
    elif key == "checklist":
        for i in range(3):
            y = S * (0.26 + i * 0.24)
            bx = S * 0.16
            bs = S * 0.15
            if i < 2:
                d.rounded_rectangle((bx, y - bs / 2, bx + bs, y + bs / 2), radius=int(bs * 0.25), fill=col)
                d.line([(bx + bs * 0.22, y), (bx + bs * 0.45, y + bs * 0.22), (bx + bs * 0.82, y - bs * 0.25)],
                       fill=bg, width=max(2, lw // 2), joint="curve")
            else:
                d.rounded_rectangle((bx, y - bs / 2, bx + bs, y + bs / 2), radius=int(bs * 0.25), outline=col,
                                    width=max(2, lw // 2))
            d.rounded_rectangle((S * 0.42, y - lw / 2, S * (0.84 if i != 1 else 0.72), y + lw / 2), radius=lw // 2,
                                fill=col)
    elif key == "media":  # a picture frame with hills and a sun
        m = S * 0.14
        d.rounded_rectangle((m, S * 0.2, S - m, S * 0.8), radius=int(S * 0.07), outline=col, width=lw)
        d.polygon([(m + lw, S * 0.8 - lw), (S * 0.4, S * 0.46), (S * 0.56, S * 0.64), (S * 0.68, S * 0.54),
                   (S - m - lw, S * 0.8 - lw)], fill=col)
        r = S * 0.07
        d.ellipse((S * 0.66 - r, S * 0.34 - r, S * 0.66 + r, S * 0.34 + r), fill=col)
    elif key == "story":  # a film frame with a play triangle
        m = S * 0.14
        d.rounded_rectangle((m, S * 0.2, S - m, S * 0.8), radius=int(S * 0.07), fill=col)
        for i in range(4):
            x = S * (0.24 + i * 0.17)
            for y in (S * 0.255, S * 0.705):
                d.rectangle((x, y, x + S * 0.07, y + S * 0.045), fill=bg)
        d.polygon([(S * 0.43, S * 0.39), (S * 0.62, S * 0.5), (S * 0.43, S * 0.61)], fill=bg)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def paste_logo(canvas: Image.Image, key: str, cx: int, cy: int, size: int, col: RGB, bg: RGB) -> None:
    if key == "claude":
        scale = max(2, size // 14)
        mw, mh = mascot_size(scale)
        eye = bg if sum(col) < sum(bg) else (24, 16, 14)  # dark mascot on an orange disc gets orange eyes
        draw_mascot(ImageDraw.Draw(canvas), int(cx - mw / 2), int(cy - mh / 2), scale, bg, step=2, body=col, eye=eye)
        return
    tile = logo(key, size, tuple(col), tuple(bg))
    canvas.paste(tile, (int(cx - size / 2), int(cy - size / 2)), tile)


class ModeWheelRenderer:
    def geometry(self, w: int, h: int):
        if w > h:  # landscape: wheel left, text right
            return dict(cx=150, cy=168, R=104, r=24, hub=56, info=(300, 44, w - 312, 150), foot=(300, 200, w - 312, h - 212),
                        header=(0, 0, w, 34))
        return dict(cx=w // 2, cy=200, R=110, r=25, hub=58, info=(12, 342, w - 24, 52), foot=(0, 400, w, h - 400),
                    header=(0, 0, w, 34))

    def positions(self, w: int, h: int) -> List[Tuple[int, int]]:
        g = self.geometry(w, h)
        n = len(ITEMS)
        out = []
        for i in range(n):
            a = -math.pi / 2 + 2 * math.pi * i / n
            out.append((int(round(g["cx"] + g["R"] * math.cos(a))), int(round(g["cy"] + g["R"] * math.sin(a)))))
        return out

    @staticmethod
    def content_key(m: ModeMenu, t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        left = math.ceil(m.idle_left(t))
        conf = None if m.confirm is None else (m.confirm.action, int(m.confirm_left(t) * 12))
        return size, m.index, m.current, conf, left

    def draw(self, canvas: Image.Image, m: ModeMenu, t: float) -> List[FillHint]:
        w, h = canvas.size
        g = self.geometry(w, h)
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=BG)
        hints: List[FillHint] = []
        sel = m.item
        scol = COLORS[sel.key]

        # header
        _spaced(d, (14, 11), "SCREEN MODE", f_black(14), TEXT, spacing=2.0)
        cur = BY_KEY[m.current]
        lab = f"NOW · {cur.label}"
        _spaced(d, (w - 14, 12), lab, f_bold(12), COLORS[m.current], spacing=1.4, anchor="ra")
        d.rectangle((14, 32, w - 14, 32), fill=RING)
        hints.append(((0, 0, w, 31), BG))

        # the logos on a ring (outlined; only the highlighted one is a filled disc: cheap to repaint)
        cx, cy, R, r = g["cx"], g["cy"], g["R"], g["r"]
        for i, (px, py) in enumerate(self.positions(w, h)):
            it = ITEMS[i]
            col = COLORS[it.key]
            box = (px - r - 6, py - r - 6, 2 * r + 13, 2 * r + 13)
            if i == m.index:
                d.ellipse((px - r - 5, py - r - 5, px + r + 5, py + r + 5), outline=col, width=2)
                d.ellipse((px - r, py - r, px + r, py + r), fill=col)
                paste_logo(canvas, it.key, px, py, int(r * 1.3), BG, col)
            else:
                d.ellipse((px - r, py - r, px + r, py + r), outline=_lerp(col, BG, 0.55), width=2)
                paste_logo(canvas, it.key, px, py, int(r * 1.2), _lerp(col, BG, 0.1), BG)
            if it.key == m.current and i != m.index:  # small dot under the running mode
                d.ellipse((px - 3, py + r + 2, px + 3, py + r + 8), fill=col)
            hints.append((box, BG))

        # hub: the highlighted mode, big
        hub = g["hub"]
        d.ellipse((cx - hub, cy - hub, cx + hub, cy + hub), outline=RING, width=2)  # fixed: never resent
        paste_logo(canvas, sel.key, cx, cy - 12, 50, scol, BG)
        fl = f_black(15 if len(sel.label) <= 8 else 13)
        _spaced(d, (cx, cy + 22), sel.label, fl, TEXT, spacing=1.6, anchor="ma")
        q = int((hub - 3) * 0.7)  # the square inside the hub ring
        hints.append(((cx - q, cy - q, 2 * q, 2 * q), BG))

        # description
        ix, iy, iw, ih = g["info"]
        d.rectangle((ix, iy, ix + iw - 1, iy + ih - 1), fill=BG)
        landscape = w > h
        if landscape:
            _spaced(d, (ix, iy), sel.label, f_black(22), scol, spacing=1.6)
            yy = iy + 34
            for line in _wrap(d, sel.blurb, f_semi(16), iw)[:3]:
                d.text((ix, yy), line, font=f_semi(16), fill=MID)
                yy += 21
            tag = "RUNNING NOW" if sel.key == m.current else ("RUNS ONCE" if sel.action else "")
            if tag:
                _spaced(d, (ix, yy + 6), tag, f_bold(11), DIM, spacing=1.4)
        else:
            d.text((ix + iw // 2, iy + 4), sel.blurb, font=f_semi(16), fill=MID, anchor="ma")
            tag = "RUNNING NOW" if sel.key == m.current else ("RUNS ONCE" if sel.action else f"NOW: {cur.label}")
            _spaced(d, (ix + iw // 2, iy + 30), tag, f_bold(11), COLORS[m.current] if sel.key == m.current else DIM,
                    spacing=1.4, anchor="ma")
        hints.append(((ix, iy, iw, ih), BG))

        hints.append(self._footer(d, canvas, g["foot"], m, t, landscape))
        return hints

    def _footer(self, d, canvas, box: Rect, m: ModeMenu, t: float, landscape: bool) -> FillHint:
        x, y, w, h = box
        d.rectangle((x, y, x + w - 1, y + h - 1), fill=BG)
        ks = 18
        cap = (52, 52, 62)
        if m.confirm is not None:
            pick = m.confirm.action == "pick"
            col = COLORS[m.item.key] if pick else MID
            yy = y + 18
            kw = _keys(canvas, x + 14, yy, ks, ("right" if pick else "left",), col, cap)
            what = f"AGAIN = {m.item.label}" if pick else "AGAIN = BACK"
            fnt = f_black(15)
            if _spaced_w(d, what, fnt, 1.4) > w - 28 - kw - 8:
                fnt = f_black(12)
                if _spaced_w(d, what, fnt, 1.2) > w - 28 - kw - 8:
                    what = "AGAIN"
            _spaced(d, (x + 14 + kw + 8, yy + 1), what, fnt, col, spacing=1.2)
            left = m.confirm_left(t)
            d.rectangle((x + 14, yy + 30, x + 14 + int((w - 28) * left), yy + 33), fill=col)
            return (x, y, w, h), BG

        rows = [(("up", "down"), "TURN", MID), (("right", "right"), "CHOOSE", COLORS[m.item.key]),
                (("left", "left"), "BACK", MID)]
        if landscape:
            yy = y + 4
            for kinds, word, col in rows:
                kw = _keys(canvas, x, yy, ks, kinds, col, cap)
                _spaced(d, (x + kw + 8, yy + 1), word, f_bold(13), col, spacing=1.3)
                yy += 26
            yb = yy + 6
        else:
            total = 0
            gaps = []
            for kinds, word, col in rows:
                ww = ks * 2 + 2 + 6 + _spaced_w(d, word, f_bold(13), 1.3)
                gaps.append(ww)
                total += ww
            gap = max(10, (w - 28 - total) // 2)
            xx = x + 14
            yy = y + 16
            for (kinds, word, col), ww in zip(rows, gaps):
                kw = _keys(canvas, xx, yy, ks, kinds, col, cap)
                _spaced(d, (xx + kw + 6, yy + 1), word, f_bold(13), col, spacing=1.3)
                xx += ww + gap
            yb = y + 50
        left = m.idle_left(t)
        cur = BY_KEY[m.current].label
        msg = f"KEEPS {cur} IN {math.ceil(left)}S"
        fx = x if landscape else x + 14
        fw = w if landscape else w - 28
        _spaced(d, (fx + (0 if landscape else fw // 2), yb), msg, f_bold(11), DIM, spacing=1.4,
                anchor="la" if landscape else "ma")
        bar_y = yb + 18
        d.rectangle((fx, bar_y, fx + fw - 1, bar_y + 2), fill=RING)
        d.rectangle((fx, bar_y, fx + int((fw - 1) * left / m.IDLE_S), bar_y + 2), fill=DIM)
        return (x, y, w, h), BG
