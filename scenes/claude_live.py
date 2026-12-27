"""Claude Code, live: every chat that is really working, what it is doing, and the code going past.

    CLAUDE                          2 WORKING · 1 NEEDS YOU
    (1) Chat name                                      4:12
     [mascot acting    Running the test suite
      it out]          0:42 · 35 tools · +120 -14
     ▰▰▰▱▱  3/5 Redesign the screen
    ┌ terminal ───────────────────────────────────────────┐   the real command, diff, file or output,
    │ $ python -m pytest -q                               │   typed out as it happens
    └─────────────────────────────────────────────────────┘

Cards share the height: one chat gets the whole screen, six get a compact row each. With nothing running the
mascot sleeps and the last finished chats are listed.

Drawn for a slow USB link: a few characters are typed per frame, a full terminal is cleared and started again
instead of scrolling, and every text line is a solid region returned as a fill hint. No flashing.
"""

from __future__ import annotations

import re
import time
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from core.claude_watcher import Line, LiveSession, LiveView
from scenes.claude_mascot import CLAUDE_ORANGE, mascot_cells
from scenes.planner_screen import _ellipsize, _font, _lerp, _spaced, _spaced_w, _wrap, f_black, f_bold, f_num, f_semi

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]
Hint = Tuple[Rect, RGB]

BG: RGB = (12, 11, 10)
TERM: RGB = (22, 20, 19)
TEXT: RGB = (246, 240, 232)
MID: RGB = (190, 182, 172)
DIM: RGB = (124, 116, 108)
LINE: RGB = (52, 47, 44)
GREEN: RGB = (72, 214, 140)
RED: RGB = (240, 104, 96)
AMBER: RGB = (246, 196, 84)
BLUE: RGB = (110, 176, 255)
VIOLET: RGB = (190, 150, 255)
WHITE: RGB = (255, 255, 255)

FPS = 4
CPS = 110.0  # characters typed per second (shared by all cards)
PAGE_HOLD_S = 1.2  # a full terminal stays readable this long before the next page

ACT_COLOR: Dict[str, RGB] = {
    "run": CLAUDE_ORANGE, "edit": GREEN, "write": GREEN, "read": BLUE, "search": BLUE, "web": BLUE, "agent": VIOLET,
    "ask": AMBER, "tool": CLAUDE_ORANGE, "think": MID, "done": GREEN,
}
ACT_WORD = {
    "run": "RUNNING", "edit": "EDITING", "write": "WRITING", "read": "READING", "search": "SEARCHING", "web": "ON THE WEB",
    "agent": "SUBAGENT", "ask": "NEEDS YOU", "tool": "USING A TOOL", "think": "THINKING", "done": "DONE",
}


def f_code(size: int):
    return _font("consola.ttf", size)


# ---------------------------------------------------------------------------
# Mascot acting out the current activity (18 x 11 cells: mascot on the left, prop on the right)
# ---------------------------------------------------------------------------

ACTOR_W, ACTOR_H = 18, 11


def _actor(d: ImageDraw.ImageDraw, x: int, y: int, s: int, act: str, f: int) -> None:
    def px(c: float, r: float, w: float, h: float, col: RGB) -> None:
        x0, y0 = x + int(c * s), y + int(r * s)
        d.rectangle((x0, y0, max(x0, x + int((c + w) * s) - 1), max(y0, y + int((r + h) * s) - 1)), fill=col)

    walking = act in ("run", "tool")
    hop = 1 if act == "done" and f % 4 in (1, 2) else 0
    step = f % 2 if walking or act == "agent" else 2
    blink = act == "sleep" or (act not in ("done", "ask") and f % 17 == 0)
    top = 2 - hop
    for r, row in enumerate(mascot_cells(step=step, blink=blink, happy=act == "done")):
        for c, col in enumerate(row):
            if col is not None:
                px(c, top + r, 1, 1, col)
    if act in ("read", "search") and not blink:  # eyes follow the lines
        look = (f // 2) % 2
        for e in (3, 8):
            px(e, top + 2, 1, 2, CLAUDE_ORANGE)
            px(e + (1 if look else 0), top + 2, 1, 2, (24, 16, 14))

    if walking:  # speed lines rush past
        for i, r in enumerate((3, 6, 9)):
            c = 17 - (f * 2 + i * 2) % 5
            px(c, r, 2 if c < 17 else 1, 0.5, _lerp(BG, CLAUDE_ORANGE, 0.75))
    elif act in ("edit", "write"):  # keyboard with keys going down
        px(12.5, 7, 5.5, 3.5, LINE)
        for i in range(6):
            down = (f * 5 + i * 3) % 6 < 2
            px(13 + (i % 3) * 1.6, 7.6 + (i // 3) * 1.4, 1, 0.8, GREEN if down else DIM)
        px(12.5 + (f % 4), 4.5 + (f % 2) * 0.5, 0.8, 0.8, GREEN)
    elif act == "read":  # open book, a page turning
        px(12.5, 5, 2.6, 4, TEXT)
        px(15.4, 5, 2.6, 4, TEXT)
        for r in (6, 7, 8):
            px(13, r, 1.6, 0.4, DIM)
            px(15.8, r, 1.6, 0.4, DIM)
        px(15.1, 5, 0.3, 4.4, BLUE)
        turn = f % 6
        if turn < 3:
            px((15.4, 14.9, 13.6)[turn], 4.4, (1.8, 0.7, 1.4)[turn], 4, MID)
    elif act == "search":  # magnifier sweeping
        c = (12.8, 13.6, 14.4, 13.6)[f % 4]
        d.ellipse((x + int(c * s), y + 3 * s, x + int((c + 3) * s), y + 6 * s), outline=BLUE, width=max(1, s // 2))
        px(c + 2.6, 6, 0.9, 0.9, BLUE)
        px(c + 3.3, 6.8, 0.9, 0.9, BLUE)
    elif act == "web":  # turning globe
        box = (x + int(12.8 * s), y + 3 * s, x + int(17.6 * s), y + int(7.8 * s))
        d.ellipse(box, outline=BLUE, width=max(1, s // 3))
        w = (0.4, 1.2, 2.0, 1.2)[f % 4] * s
        mx = (box[0] + box[2]) / 2
        d.ellipse((mx - w, box[1], mx + w, box[3]), outline=BLUE, width=1)
        d.line((box[0], (box[1] + box[3]) // 2, box[2], (box[1] + box[3]) // 2), fill=BLUE, width=1)
    elif act == "agent":  # two little helpers
        for i, c in enumerate((12.8, 15.6)):
            b = (f + i) % 2 * 0.5
            px(c, 7 - b, 2.2, 2.2, VIOLET)
            px(c + 0.4, 7.6 - b, 0.4, 0.6, BG)
            px(c + 1.4, 7.6 - b, 0.4, 0.6, BG)
    elif act == "think":  # thought bubbles growing
        for i, (c, r, w) in enumerate(((12.4, 5, 0.8), (13.6, 3.4, 1.2), (15.3, 1, 2.2))):
            if f % 5 > i:
                px(c, r, w, w, MID)
    elif act == "ask":  # a bouncing "!"
        b = (0, 0.6, 1.0, 0.6)[f % 4]
        px(14, 2 - b, 1.6, 4.4, AMBER)
        px(14, 7.4 - b, 1.6, 1.4, AMBER)
    elif act == "done":
        for i, (c, r) in enumerate(((13, 3), (16, 5), (14.4, 8))):
            if (f // 2 + i) % 3:
                px(c, r, 1, 0.34, AMBER)
                px(c + 0.33, r - 0.33, 0.34, 1, AMBER)
    elif act == "sleep":
        for i, (c, r, w) in enumerate(((12.5, 5.5, 1.2), (14, 3.2, 1.6), (15.8, 0.6, 2.1))):
            if (f // 2) % 4 > i:
                d.text((x + int(c * s), y + int(r * s)), "z", font=f_bold(max(8, int(w * s * 1.7))), fill=DIM, anchor="lt")


# ---------------------------------------------------------------------------
# Terminal: the real code, coloured and typed out
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"(?P<com>(?:^|(?<=\s))(?:#|//).*$)|(?P<str>\"[^\"]*\"?|'[^']*'?|`[^`]*`?)"
    r"|(?P<kw>\b(?:def|class|return|import|from|if|elif|else|for|while|in|not|and|or|with|as|try|except|finally|raise|lambda|"
    r"const|let|var|function|async|await|export|new|public|private|static|void|echo|cd|git|python|npm|node|grep|cat|"
    r"None|True|False|null|true|false|self|this)\b)|(?P<num>\b\d[\d_.]*\b)")
_COL = {"com": DIM, "str": (166, 218, 149), "kw": (198, 160, 246), "num": (245, 169, 127)}


@lru_cache(maxsize=2048)
def _segments(text: str, base: RGB) -> Tuple[Tuple[str, RGB], ...]:
    out, pos = [], 0
    for m in _TOKEN.finditer(text):
        if m.start() > pos:
            out.append((text[pos: m.start()], base))
        out.append((m.group(), _COL[m.lastgroup]))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], base))
    return tuple(out)


_PRE = {"cmd": ("$ ", CLAUDE_ORANGE), "code": ("  ", DIM), "add": ("+ ", GREEN), "del": ("- ", RED), "out": ("  ", DIM),
        "err": ("! ", RED)}


def _rows(lines: Sequence[Line], cols: int, wraps: int) -> List[Tuple[str, str, bool]]:
    """(kind, text, first part of its line) cut to the terminal width; a long line gets up to `wraps` rows."""
    out = []
    width = max(8, cols - 2)
    for kind, text in lines:
        parts = [text[i: i + width] for i in range(0, max(1, len(text)), width)][:wraps]
        for i, part in enumerate(parts):
            out.append((kind, part, i == 0))
    return out


class _Typist:
    """Decides which rows are visible and how much of the last one is typed, from the clock alone."""

    def __init__(self) -> None:
        self.id = ""
        self.t0 = 0.0

    def view(self, lines_id: str, rows: List[Tuple[str, str, bool]], height: int, t: float, cps: float):
        if lines_id != self.id:
            self.id, self.t0 = lines_id, t
        left = max(0.0, t - self.t0)
        height = max(1, height)
        pages = [rows[i: i + height] for i in range(0, len(rows), height)] or [[]]
        for n, page in enumerate(pages):
            need = sum(len(r[1]) + 2 for r in page) / cps
            last = n == len(pages) - 1
            if left < need + PAGE_HOLD_S or last:
                chars = int(left * cps)
                shown = []
                for kind, text, first in page:
                    if chars <= 0:
                        break
                    shown.append((kind, text[:chars], first))
                    chars -= len(text) + 2
                return n, shown, left < need
            left -= need + PAGE_HOLD_S
        return 0, [], False


def _clock(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}"


def _ago(sec: float) -> str:
    m = max(0, int(sec // 60))
    return "just now" if m < 1 else (f"{m}m ago" if m < 60 else (f"{m // 60}h ago" if m < 1440 else f"{m // 1440}d ago"))


# ---------------------------------------------------------------------------
# Screen
# ---------------------------------------------------------------------------


class ClaudeLiveRenderer:
    def __init__(self) -> None:
        self._typists: Dict[str, _Typist] = {}

    @staticmethod
    def content_key(view: LiveView, t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        # something always moves while a chat is live; asleep, one frame every two seconds is enough
        return (size, view.sessions, int(t * FPS)) if view.sessions else (size, view.resting, int(t / 2))

    @staticmethod
    def boxes(n: int, w: int, h: int) -> List[Rect]:
        top, gap = 32, 6
        cols = 1 if w <= h or n == 1 else 2
        rows = -(-n // cols)
        cw, ch = (w - 12 - gap * (cols - 1)) // cols, (h - top - 4 - gap * (rows - 1)) // rows
        return [(6 + (i % cols) * (cw + gap), top + (i // cols) * (ch + gap), cw, ch) for i in range(n)]

    def draw(self, canvas: Image.Image, view: LiveView, t: float, wall: Optional[float] = None) -> List[Hint]:
        wall = time.time() if wall is None else wall
        w, h = canvas.size
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=BG)
        f = int(t * FPS)
        ss = view.sessions
        _spaced(d, (10, 8), "CLAUDE", f_black(15), CLAUDE_ORANGE, spacing=1.8)
        n = {k: sum(s.state == k for s in ss) for k in ("working", "needs", "done")}
        parts = [(f"{n['needs']} NEED{'S' if n['needs'] == 1 else ''} YOU", AMBER)] if n["needs"] else []
        parts += [(f"{n['working']} WORKING", TEXT)] if n["working"] else []
        parts += [(f"{n['done']} DONE", GREEN)] if n["done"] else []
        if len(parts) == 3 and w < 400:
            parts.pop()  # no room for all three beside the title
        x = w - 10
        for i, (text, col) in enumerate(reversed(parts or [("ALL QUIET", DIM)])):
            if i:
                x -= 12
                d.text((x + 3, 9), "·", font=f_bold(13), fill=DIM)
            x -= _spaced_w(d, text, f_bold(12), 1.0)
            _spaced(d, (x, 10), text, f_bold(12), col, spacing=1.0)
        d.rectangle((10, 28, w - 10, 28), fill=LINE)
        hints: List[Hint] = [((0, 0, w, 27), BG)]
        if not ss:
            self._typists.clear()
            return hints + self._quiet(d, view, w, h, f, wall)
        self._typists = {s.key: self._typists.get(s.key) or _Typist() for s in ss}
        for s, box in zip(ss, self.boxes(len(ss), w, h)):
            hints += self._card(d, box, s, t, f, wall, len(ss))
        return [x for x in hints if x[0][2] > 0 and x[0][3] > 0]

    # ---- one chat ----

    def _card(self, d, box: Rect, s: LiveSession, t: float, f: int, wall: float, count: int) -> List[Hint]:
        x, y, w, h = box
        col = ACT_COLOR.get(s.act, CLAUDE_ORANGE)
        hints: List[Hint] = []
        # 1. number, name, whole-turn clock
        chip = AMBER if s.state == "needs" else (GREEN if s.state == "done" else CLAUDE_ORANGE)
        d.rounded_rectangle((x, y, x + 17, y + 17), radius=5, fill=chip)
        d.text((x + 9, y + 9), str(s.slot), font=f_num(14), fill=BG, anchor="mm")
        clock = _ago(wall - s.ended) if s.state == "done" else _clock(wall - s.turn_since)
        cw = _spaced(d, (x + w, y + 2), clock, f_bold(12), DIM, spacing=0.4, anchor="ra") or _spaced_w(d, clock, f_bold(12), 0.4)
        d.text((x + 24, y - 1), _ellipsize(d, s.name, f_bold(15), w - 34 - cw), font=f_bold(15), fill=TEXT)
        hints += [((x + 20, y, w - 20 - cw - 4, 19), BG), ((x + w - cw - 3, y, cw + 3, 19), BG)]
        yy = y + 22
        bottom = y + h
        compact = h < 118
        scale = 2 if compact else (6 if count == 1 and h > 300 else 4)

        # 2. mascot acting it out + what it is doing in plain words
        aw, ah = ACTOR_W * scale, ACTOR_H * scale
        _actor(d, x, yy, scale, s.act, f)
        tx, tw = x + aw + 8, w - aw - 8
        word = ACT_WORD.get(s.act, s.act.upper())
        ty = yy
        if compact:
            took = _clock(wall - s.act_since) if s.state != "done" else ""
            kw = _spaced_w(d, took, f_bold(11), 0.4) + 6 if took else 0
            _spaced(d, (x + w, ty + 2), took, f_bold(11), col, spacing=0.4, anchor="ra")
            text = s.headline
            d.text((tx, ty - 1), _ellipsize(d, text, f_semi(13), tw - kw), font=f_semi(13), fill=TEXT if s.state != "done" else MID)
            hints += [((tx, ty, tw - kw, 17), BG), ((x + w - kw, ty, kw, 17), BG)]
            ty += 17
            self._step(d, s, tx, ty, tw, small=True)
            hints.append(((tx, ty, tw, 12), BG))
            ty += 13
            yy = max(yy + ah + 3, ty)
        else:
            extra = f" +{s.more} MORE" if s.more else ""
            took = "" if s.state == "done" else _clock(wall - s.act_since)
            _spaced(d, (tx, ty), word + extra, f_black(12), col, spacing=1.4)
            _spaced(d, (x + w, ty), took, f_black(12), col, spacing=0.6, anchor="ra")
            hints += [((tx, ty - 1, tw - 50, 16), BG), ((x + w - 50, ty - 1, 50, 16), BG)]
            big = scale == 6
            font, lh = (f_semi(17), 21) if big else (f_semi(14), 16)
            room = 2
            ah = max(ah, 16 + room * lh)  # always two lines tall, so nothing below jumps
            ty += 17
            rows = _wrap(d, s.headline, font, tw)
            if len(rows) > room:
                rows = rows[:room]
                rows[-1] = _ellipsize(d, rows[-1] + " …", font, tw)
            for r in rows:
                d.text((tx, ty - 2), r, font=font, fill=TEXT)
                ty += lh
            hints.append(((tx, yy + 16, tw, max(lh, ah - 16)), BG))
            yy += ah + 5
            facts = [f"{s.tools} tool{'s' if s.tools != 1 else ''}"] if s.tools else []
            if s.added or s.removed:
                facts.append(f"+{s.added} -{s.removed} lines")
            if s.agents:
                facts.append(f"{s.agents} subagent{'s' if s.agents != 1 else ''}")
            facts.append(s.project)
            if s.steps and bottom - yy > 40:
                self._step(d, s, x, yy, w, small=False)
                hints.append(((x, yy, w, 15), BG))
                yy += 18
            if bottom - yy > 78:
                d.text((x, yy - 2), _ellipsize(d, "  ·  ".join(facts), f_bold(11), w), font=f_bold(11), fill=DIM)
                hints.append(((x, yy - 1, w, 14), BG))
                yy += 16
        # 3. the code itself, and under it what it did just before
        past = s.recent if s.state != "working" or s.act != "think" else s.recent[1:]
        room = bottom - yy
        rows = min(len(past), 6 if room > 260 else (2 if room > 110 else 0))
        if rows:
            hints += self._recent(d, x, bottom - rows * 17, w, past[:rows])
            bottom -= rows * 17 + 5
        if bottom - yy >= 15:
            hints += self._terminal(d, (x, yy, w, bottom - yy), s, t, f, count)
        return hints

    @staticmethod
    def _recent(d, x: int, y: int, w: int, rows) -> List[Hint]:
        out: List[Hint] = []
        for i, (act, head, ok, took) in enumerate(rows):
            fade = 0.12 * i
            tag, c = ("✓", GREEN) if ok else ("✗", RED)
            d.text((x + 2, y + 15), tag, font=_font("seguisym.ttf", 12), fill=_lerp(c, BG, fade), anchor="lb")
            secs = "" if took < 1 else (f"{took:.0f}s" if took < 60 else _clock(took))
            sw = d.textlength(secs, font=f_bold(11))
            d.text((x + w - sw, y + 1), secs, font=f_bold(11), fill=_lerp(DIM, BG, fade))
            d.text((x + 18, y - 1), _ellipsize(d, head, f_semi(13), w - 26 - sw), font=f_semi(13), fill=_lerp(MID, BG, fade))
            out.append(((x, y, w, 17), BG))
            y += 17
        return out

    @staticmethod
    def _step(d, s: LiveSession, x: int, y: int, w: int, *, small: bool) -> None:
        cur, total, title = s.step
        if not total:
            if small:
                bits = [f"{s.tools} tools"] if s.tools else []
                bits += [f"+{s.added} -{s.removed}"] if s.added or s.removed else []
                d.text((x, y - 1), _ellipsize(d, " · ".join(bits + [s.project]), f_bold(10), w), font=f_bold(10), fill=DIM)
            return
        pw = max(3, min(9 if small else 14, (w // 3) // total))
        for i, st in enumerate(s.steps):
            c = GREEN if st.status == "done" else (CLAUDE_ORANGE if st.status == "in_progress" else LINE)
            d.rectangle((x + i * pw, y + (4 if small else 5), x + (i + 1) * pw - 3, y + (8 if small else 10)), fill=c)
        px = x + total * pw + 4
        font = f_bold(10 if small else 12)
        d.text((px, y - (1 if small else 1)), _ellipsize(d, f"{cur}/{total}  {title}", font, x + w - px), font=font, fill=MID)

    def _terminal(self, d, box: Rect, s: LiveSession, t: float, f: int, count: int) -> List[Hint]:
        x, y, w, h = box
        size = 13 if count == 1 else (12 if h >= 40 else 11)
        lh = size + 2
        font = f_code(size)
        cw = d.textlength("M", font=font)
        d.rectangle((x, y, x + w - 1, y + h - 1), fill=TERM)
        ix, iy = x + 6, y + (4 if h >= 24 else 1)
        cols = int((w - 12) / cw)
        height = max(1, (h - (8 if h >= 24 else 2)) // lh)
        lines = s.lines
        if s.state == "done" and not lines:
            lines = (("out", s.headline),)
        page, rows, typing = self._typists[s.key].view(s.lines_id, _rows(lines, cols, 3 if height > 2 else 1), height, t, CPS / max(1.0, count ** 0.5))
        ey = iy
        ex = ix
        for kind, text, first in rows:
            mark, mcol = _PRE.get(kind, _PRE["out"])
            if first and mark.strip():
                d.text((ix, ey), mark, font=font, fill=mcol)
            px = ix + 2 * cw
            if kind in ("out", "err", "del"):
                d.text((px, ey), text, font=font, fill=MID if kind == "out" else RED if kind == "err" else _lerp(RED, TERM, 0.35))
            else:
                for seg, c in _segments(text, TEXT):
                    d.text((px, ey), seg, font=font, fill=c)
                    px += cw * len(seg)
            ex = ix + cw * (2 + len(text))
            ey += lh
        if rows:
            ey -= lh
        if s.state != "done" and (typing or f % 4 < 2) and ex + cw < x + w - 2:  # cursor: solid while typing, else a slow blink
            d.rectangle((ex + 1, ey + 1, ex + cw, ey + size), fill=CLAUDE_ORANGE if s.ok is None else DIM)
        if not typing and s.ok is not None and s.act != "ask" and h >= 24:  # how the last call ended
            tag, c = ("✓", GREEN) if s.ok else ("✗", RED)
            d.text((x + w - 5, y + h - 3), tag, font=_font("seguisym.ttf", 13), fill=c, anchor="rb")
        return [((x, y, w, h), TERM)]

    # ---- nothing running ----

    def _quiet(self, d, view: LiveView, w: int, h: int, f: int, wall: float) -> List[Hint]:
        land = w > h
        s = 8
        ax = (w // 4 if land else w // 2) - 7 * s
        ay = 70 if land else 64
        _actor(d, ax, ay, s, "sleep", int(wall / 2) * 2)
        cx = w // 4 if land else w // 2
        ty = ay + ACTOR_H * s + 14
        _spaced(d, (cx, ty), "NOTHING RUNNING", f_black(16), MID, spacing=1.8, anchor="ma")
        n = len(view.resting)
        sub = f"{n} open chat{'s' if n != 1 else ''}, all idle" if n else ("Claude Code is open" if view.running else "Claude Code is closed")
        d.text((cx, ty + 24), sub, font=f_semi(14), fill=DIM, anchor="ma")
        lx, ly, lw = (w // 2 + 6, 60, w // 2 - 18) if land else (14, ty + 60, w - 28)
        if n:
            _spaced(d, (lx, ly), "LAST ACTIVE", f_bold(11), DIM, spacing=1.6)
            ly += 22
            for r in view.resting[: max(1, (h - ly - 6) // 26)][:6]:
                ago = _ago(wall - r.since)
                aw = d.textlength(ago, font=f_bold(12))
                d.text((lx + lw - aw, ly + 2), ago, font=f_bold(12), fill=DIM)
                d.text((lx, ly), _ellipsize(d, r.name, f_semi(15), lw - aw - 10), font=f_semi(15), fill=TEXT)
                ly += 26
        return [((ax, ay, ACTOR_W * s + 8, ACTOR_H * s), BG), ((0, ty - 2, w if not land else w // 2, 50), BG)]
