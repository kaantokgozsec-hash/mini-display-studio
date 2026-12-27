"""Up to six Claude Code sessions at once, one slot each (1-6), minimal info per slot:

    (n)  Session title                     WORKING
         the step it is on right now
         ▰▰▰▱▱  3/5 · project · 12m

Slot numbers stay fixed while a session is on screen. Drawn for the slow USB link: every card is a solid
rectangle returned as a fill hint, and only a tiny spinner arc and the header mascot move (2 fps).
"""

from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from core.antigravity_watcher import AgyState
from core.claude_watcher import SessionCard
from scenes.claude_mascot import CLAUDE_ORANGE, draw_mascot, mascot_size
from scenes.planner_screen import _ellipsize, _spaced, _spaced_w, f_black, f_bold, f_num, f_semi

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]

BG: RGB = (12, 11, 10)
CARD: RGB = (27, 24, 22)
CARD_LIVE: RGB = (38, 28, 24)
TEXT: RGB = (246, 240, 232)
MID: RGB = (190, 182, 172)
DIM: RGB = (120, 112, 104)
ASH: RGB = (52, 47, 44)
GREEN: RGB = (60, 214, 136)
AMBER: RGB = (240, 190, 80)
MAX_SLOTS = 6


def _state(c: SessionCard) -> Tuple[str, RGB]:
    st = c.snap.state
    if st == AgyState.WORKING:
        if c.snap.active_tool_badge == "ASK":
            return "NEEDS YOU", AMBER
        return "WORKING", CLAUDE_ORANGE
    if st == AgyState.DONE:
        return "DONE", GREEN
    if st == AgyState.OFFLINE:
        return "OFFLINE", DIM
    return "IDLE", DIM


def _step_line(c: SessionCard) -> str:
    s = c.snap
    if s.state == AgyState.DONE:
        return s.final_summary or "Finished"
    if s.state == AgyState.WORKING:
        cur = next((st.title for st in s.steps if st.status == "in_progress"), "")
        tool = s.active_detail if s.active_tool_badge not in ("THINK",) else ""
        if cur and tool and tool != cur:
            return f"{cur} · {tool}"
        return cur or tool or s.focus_text or "Thinking…"
    return "Waiting for you" if s.state == AgyState.READY else "Closed"


def _ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return "<1m"
    if m < 60:
        return f"{m}m"
    return f"{m // 60}h{m % 60:02d}"


class ClaudeSessionsRenderer:
    def content_key(self, cards: Sequence[SessionCard], t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        sig = tuple(
            (c.slot, c.name, c.project, c.snap.state, _step_line(c)[:80],
             tuple(st.status for st in c.snap.steps), int(c.snap.elapsed_s // 60))
            for c in cards
        )
        working = any(c.snap.state == AgyState.WORKING for c in cards)
        return (size, sig, int(t * 2) % 8 if working else 0)

    def draw(self, canvas: Image.Image, cards: Sequence[SessionCard], t: float) -> List[Tuple[Rect, RGB]]:
        w, h = canvas.size
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=BG)
        hints: List[Tuple[Rect, RGB]] = []
        frame = int(t * 2) % 8
        working = [c for c in cards if c.snap.state == AgyState.WORKING]

        # header: walking mascot, title, counts
        mw, mh = mascot_size(2)
        draw_mascot(d, 10, 7, 2, BG, step=(frame % 2) if working else 2, happy=not working and bool(cards))
        tx = 10 + mw + 8
        _spaced(d, (tx, 9), "CLAUDE", f_black(15), CLAUDE_ORANGE, spacing=1.8)
        n_done = sum(1 for c in cards if c.snap.state == AgyState.DONE)
        right = f"{len(working)} WORKING" + (f" · {n_done} DONE" if n_done else "")
        _spaced(d, (w - 10, 10), right, f_bold(13), TEXT if working else DIM, spacing=1.2, anchor="ra")

        top = 34
        by_slot = {c.slot: c for c in cards}
        if w > h:  # landscape: 2 columns x 3 rows
            cw, ch = (w - 18) // 2, (h - top - 6) // 3
            boxes = [(6 + (i % 2) * (cw + 6), top + (i // 2) * (ch + 2), cw, ch - 2) for i in range(MAX_SLOTS)]
        else:  # portrait: 6 rows
            ch = (h - top - 2) // MAX_SLOTS
            boxes = [(6, top + i * ch, w - 12, ch - 4) for i in range(MAX_SLOTS)]
        for i, box in enumerate(boxes):
            c = by_slot.get(i + 1)
            hints.extend(self._card(d, box, i + 1, c, frame))
        return hints

    def _card(self, d: ImageDraw.ImageDraw, box: Rect, slot: int, c: Optional[SessionCard], frame: int) -> List[Tuple[Rect, RGB]]:
        x, y, w, h = box
        cy = y + h // 2
        if c is None:
            d.rectangle((x, y, x + w - 1, y + h - 1), fill=BG)
            d.ellipse((x + 8, cy - 12, x + 32, cy + 12), outline=ASH, width=2)
            d.text((x + 20, cy), str(slot), font=f_num(15), fill=ASH, anchor="mm")
            return [((x + 40, y, w - 40, h), BG)]
        label, col = _state(c)
        live = c.snap.state == AgyState.WORKING
        card = CARD_LIVE if live else CARD
        d.rectangle((x, y, x + w - 1, y + h - 1), fill=card)
        d.rectangle((x, y, x + 2, y + h - 1), fill=col)

        # slot badge
        r = 15
        bx, bcy = x + 24, cy
        if live:
            d.ellipse((bx - r, bcy - r, bx + r, bcy + r), fill=col)
            d.text((bx, bcy), str(slot), font=f_num(18), fill=BG, anchor="mm")
            a0 = frame * 45
            d.arc((bx - r - 4, bcy - r - 4, bx + r + 4, bcy + r + 4), a0, a0 + 70, fill=TEXT, width=2)
        else:
            d.ellipse((bx - r, bcy - r, bx + r, bcy + r), outline=col, width=2)
            d.text((bx, bcy), str(slot), font=f_num(18), fill=col if c.snap.state == AgyState.DONE else MID, anchor="mm")

        tx = x + 50
        inner = x + w - 8 - tx
        lw = _spaced_w(d, label, f_black(11), 1.2)
        _spaced(d, (x + w - 8, y + 6), label, f_black(11), col, spacing=1.2, anchor="ra")
        compact = h < 60
        d.text((tx, y + 3), _ellipsize(d, c.name, f_bold(15), inner - lw - 8), font=f_bold(15), fill=TEXT)
        step_font = f_semi(13 if compact else 14)
        d.text((tx, y + 22), _ellipsize(d, _step_line(c), step_font, inner), font=step_font, fill=MID if live else DIM)

        # progress pips + count + project + time
        steps = c.snap.steps
        py = y + h - 13
        if not compact or True:
            meta_parts = []
            if steps:
                done = sum(1 for s in steps if s.status == "done")
                meta_parts.append(f"{done}/{len(steps)}")
            meta_parts.append(c.project)
            if c.snap.elapsed_s:
                meta_parts.append(_ago(c.snap.elapsed_s))
            px = tx
            if steps:
                n = len(steps)
                pw = max(4, min(12, 70 // max(1, n)))
                for k, st in enumerate(steps):
                    sc = GREEN if st.status == "done" else (col if st.status == "in_progress" else ASH)
                    d.rectangle((px + k * pw, py + 2, px + k * pw + pw - 3, py + 7), fill=sc)
                px += n * pw + 4
            d.text((px, py + 5), _ellipsize(d, " · ".join(meta_parts), f_bold(11), x + w - 8 - px), font=f_bold(11),
                   fill=DIM, anchor="lm")
        # one hint per line, so a new tool step only repaints its own line
        lx = tx - 2
        return [((x + 3, y, lx - x - 3, h), card), ((lx, y, x + w - lx, 21), card),
                ((lx, y + 21, x + w - lx, py - y - 21), card), ((lx, py, x + w - lx, y + h - py), card)]
