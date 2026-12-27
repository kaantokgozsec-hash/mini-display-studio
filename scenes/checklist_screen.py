"""On-screen checklist for the 3.5" panel (320x480 vertical / 480x320 horizontal).

Drawn for a slow (~256 KB/s) USB link:
- fixed row slots and page-style scrolling: the list only moves when the selection leaves the page,
  so moving the selection usually repaints two rows and the detail card;
- every region sits on a solid background, and draw() returns those regions as fill hints so the engine
  can clear a changed region with one 12-byte hardware fill and then send only the new text pixels;
- nothing animates except the confirm countdown bar. No flashing.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, List, Optional, Tuple

from PIL import Image, ImageDraw

from core.checklist import Checklist, Row
from core.planner import DaySnapshot, TaskView, fmt_hhmm
from scenes.planner_screen import (
    Theme,
    _cat_color,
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
    resolve_theme,
)

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]  # x, y, w, h
FillHint = Tuple[Rect, RGB]

OK_GREEN: RGB = (60, 214, 136)
BAD_RED: RGB = (240, 96, 96)
FLAME: RGB = (255, 138, 48)
FLAME_CORE: RGB = (255, 214, 96)


@dataclass(frozen=True)
class Layout:
    w: int
    h: int
    header: Rect
    list_x: int
    list_y: int
    list_w: int
    row_h: int
    capacity: int
    detail: Rect
    footer: Rect

    @property
    def landscape(self) -> bool:
        return self.w > self.h


def layout_for(w: int, h: int) -> Layout:
    if w > h:
        return Layout(w, h, (0, 0, w, 40), 0, 42, 300, 30, 8, (304, 44, w - 310, 236), (0, 286, w, h - 286))
    return Layout(w, h, (0, 0, w, 50), 0, 52, w, 32, 9, (8, 346, w - 16, 94), (0, 446, w, h - 446))


# ---------------------------------------------------------------------------
# Supersampled icons (cached RGBA tiles, pasted with alpha)
# ---------------------------------------------------------------------------

SS = 4


@lru_cache(maxsize=256)
def _icon(kind: str, size: int, col: RGB, inner: RGB) -> Image.Image:
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = S / 2
    lw = max(2, int(S * 0.13))
    if kind == "done":
        d.ellipse((0, 0, S - 1, S - 1), fill=col)
        d.line([(S * 0.27, S * 0.52), (S * 0.44, S * 0.69), (S * 0.75, S * 0.34)], fill=inner, width=lw, joint="curve")
    elif kind == "skip":
        d.ellipse((lw // 2, lw // 2, S - 1 - lw // 2, S - 1 - lw // 2), outline=col, width=lw)
        a = S * 0.31
        d.line([(c - a, c - a), (c + a, c + a)], fill=col, width=lw)
        d.line([(c - a, c + a), (c + a, c - a)], fill=col, width=lw)
    elif kind == "ask":
        d.ellipse((0, 0, S - 1, S - 1), fill=col)
        d.text((c, c + S * 0.02), "?", font=f_black(int(S * 0.78)), fill=inner, anchor="mm")
    elif kind == "now":
        d.ellipse((0, 0, S - 1, S - 1), fill=col)
        r = S * 0.2
        d.ellipse((c - r, c - r, c + r, c + r), fill=inner)
    elif kind == "todo":
        m = S * 0.12
        d.ellipse((m, m, S - 1 - m, S - 1 - m), outline=col, width=lw)
    elif kind == "dot":
        r = S * 0.17
        d.ellipse((c - r, c - r, c + r, c + r), fill=col)
    elif kind == "dash":
        d.rounded_rectangle((S * 0.25, c - lw / 2, S * 0.75, c + lw / 2), radius=lw // 2, fill=col)
    elif kind == "flame":
        d.polygon([(S * 0.50, 0), (S * 0.80, S * 0.34), (S * 0.92, S * 0.66), (S * 0.74, S * 0.92), (S * 0.50, S),
                   (S * 0.26, S * 0.92), (S * 0.08, S * 0.66), (S * 0.22, S * 0.40), (S * 0.36, S * 0.52)], fill=col)
        d.polygon([(S * 0.52, S * 0.40), (S * 0.70, S * 0.68), (S * 0.62, S * 0.88), (S * 0.50, S * 0.94),
                   (S * 0.38, S * 0.88), (S * 0.32, S * 0.70)], fill=inner)
    elif kind.startswith("key_"):
        d.rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill=inner)
        a = S * 0.25
        tri = {
            "key_right": [(c - a * 0.8, c - a), (c + a, c), (c - a * 0.8, c + a)],
            "key_left": [(c + a * 0.8, c - a), (c - a, c), (c + a * 0.8, c + a)],
            "key_up": [(c - a, c + a * 0.8), (c, c - a), (c + a, c + a * 0.8)],
            "key_down": [(c - a, c - a * 0.8), (c, c + a), (c + a, c - a * 0.8)],
        }[kind]
        d.polygon(tri, fill=col)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _paste_icon(canvas: Image.Image, kind: str, x: int, y: int, size: int, col: RGB, inner: RGB = (0, 0, 0)) -> None:
    tile = _icon(kind, size, tuple(col), tuple(inner))
    canvas.paste(tile, (int(x), int(y)), tile)


def _keys(canvas: Image.Image, x: int, y: int, size: int, kinds: Tuple[str, ...], col: RGB, cap: RGB, gap: int = 2) -> int:
    for i, k in enumerate(kinds):
        _paste_icon(canvas, f"key_{k}", x + i * (size + gap), y, size, col, cap)
    return len(kinds) * size + (len(kinds) - 1) * gap


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


class ChecklistRenderer:
    def __init__(self) -> None:
        self._layout: Optional[Layout] = None

    def layout(self, w: int, h: int) -> Layout:
        if self._layout is None or (self._layout.w, self._layout.h) != (w, h):
            self._layout = layout_for(w, h)
        return self._layout

    @staticmethod
    def content_key(cl: Checklist, snap: DaySnapshot, t: float, streak: int, closes_in: Optional[int]) -> Tuple[Any, ...]:
        vis = cl.rows[cl.top: cl.top + cl.capacity]
        rows = tuple((r.key, r.note, r.view.done, r.view.skipped, r.view.status) if r.view else (r.key, r.label, r.note)
                     for r in vis)
        sel = cl.current_row()
        sel_sig = None
        if sel is not None and sel.view is not None:
            v = sel.view
            sel_sig = (sel.key, v.done, v.skipped, v.status, v.remaining_min, int(snap.minute_of_day))
        conf = (cl.confirm.action, cl.confirm.row_key, int(cl.confirm_left(t) * 16)) if cl.confirm else None
        return (snap.theme, snap.now.strftime("%Y-%m-%d %H:%M"), rows, cl.top, len(cl.rows), sel_sig, conf,
                cl.flash[:2] if cl.flash else None, snap.done_count, snap.total_count,
                sum(1 for v in snap.tasks if v.check and v.skipped), streak, closes_in)

    def draw(self, canvas: Image.Image, cl: Checklist, snap: DaySnapshot, t: float, *, streak: int = 0,
             habit: int = 0, closes_in: Optional[int] = None) -> List[FillHint]:
        w, h = canvas.size
        L = self.layout(w, h)
        th = resolve_theme(snap.theme, snap.now.date())
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=th.bg)
        hints: List[FillHint] = []
        hints.append(self._header(d, canvas, L, th, snap, streak))
        hints += self._list(d, canvas, L, th, cl)
        hints.append(self._detail(d, canvas, L, th, cl, snap, habit))
        hints.append(self._footer(d, canvas, L, th, cl, t, closes_in))
        return hints

    # ---- header: title, clock, counts, progress bar, streak ----

    def _header(self, d, canvas, L: Layout, th: Theme, snap: DaySnapshot, streak: int) -> FillHint:
        x0, y0, hw, hh = L.header
        pad = 12 if L.landscape else 14
        tw = _spaced(d, (pad, y0 + (6 if L.landscape else 8)), "CHECKLIST", f_black(15), th.accent, spacing=1.8)
        d.text((pad + tw + 10, y0 + (5 if L.landscape else 7)), snap.now.strftime("%H:%M"), font=f_num(17), fill=th.text_mid)
        total, done = snap.total_count, snap.done_count
        skipped = sum(1 for v in snap.tasks if v.check and v.skipped)
        all_done = total > 0 and done == total
        right = f"{done}/{total} DONE" if not all_done else "DAY COMPLETE"
        _spaced(d, (hw - pad, y0 + (6 if L.landscape else 8)), right, f_bold(15), OK_GREEN if all_done else th.text_hi,
                spacing=1.2, anchor="ra")

        by = y0 + (30 if L.landscape else 36)
        bar_x1 = hw - pad
        if streak > 0:
            label = f"{streak}"
            lw = d.textlength(label, font=f_num(15))
            fx = int(hw - pad - lw - 16)
            _paste_icon(canvas, "flame", fx, by - 5, 14, FLAME, FLAME_CORE)
            d.text((hw - pad, by + 4), label, font=f_num(15), fill=th.text_hi, anchor="rm")
            bar_x1 = fx - 8
        bw = bar_x1 - pad
        d.rectangle((pad, by, bar_x1, by + 6), fill=th.ash)
        if total:
            dx = pad + int(bw * done / total)
            if done:
                d.rectangle((pad, by, dx, by + 6), fill=OK_GREEN)
            if skipped:
                sx = dx + int(bw * skipped / total)
                d.rectangle((dx + 1, by, sx, by + 6), fill=_lerp(BAD_RED, th.ash, 0.45))
        return (x0, y0, hw, hh), th.bg

    # ---- list ----

    def _list(self, d, canvas, L: Layout, th: Theme, cl: Checklist) -> List[FillHint]:
        hints: List[FillHint] = []
        cl.set_capacity(L.capacity)
        vis = cl.rows[cl.top: cl.top + L.capacity]
        sel = cl.current_row()
        scroll_w = 6 if len(cl.rows) > L.capacity else 0
        inner_w = L.list_w - scroll_w
        for i in range(L.capacity):
            y = L.list_y + i * L.row_h
            r = vis[i] if i < len(vis) else None
            selected = r is not None and sel is not None and r.key == sel.key
            bg = _lerp(th.bg, th.accent, 0.16) if selected else th.bg
            if selected:
                d.rectangle((L.list_x, y, L.list_x + inner_w - 1, y + L.row_h - 1), fill=bg)
                d.rectangle((L.list_x, y, L.list_x + 3, y + L.row_h - 1), fill=th.accent)
            hints.append(((L.list_x + 4, y, inner_w - 4, L.row_h), bg))
            if r is None:
                continue
            if r.is_item:
                self._item_row(d, canvas, L, th, r, y, inner_w, selected, cl)
            else:
                self._section_row(d, L, th, r, y, inner_w, cl)
        if scroll_w:
            sx = L.list_x + L.list_w - 4
            top_y, track_h = L.list_y + 2, L.capacity * L.row_h - 4
            d.rectangle((sx, top_y, sx + 2, top_y + track_h), fill=th.ash)
            n = len(cl.rows)
            th_h = max(18, int(track_h * L.capacity / n))
            ty = top_y + int((track_h - th_h) * (cl.top / max(1, n - L.capacity)))
            d.rectangle((sx, ty, sx + 2, ty + th_h), fill=th.text_dim)
        return hints

    def _section_row(self, d, L: Layout, th: Theme, r: Row, y: int, inner_w: int, cl: Checklist) -> None:
        col = {"yesterday": th.prompt, "today": th.accent}.get(r.section, th.text_dim)
        note = r.note
        if r.section == "today":
            waiting = sum(1 for x in cl.rows if x.section == "today" and x.needs_answer)
            if waiting:
                note = f"{waiting} TO ANSWER"
        cy = y + L.row_h // 2 + 3
        label_w = _spaced(d, (12, cy - 9), r.label, f_black(13), col, spacing=1.5)
        if note:
            _spaced(d, (inner_w - 8, cy - 9), note, f_bold(13), th.prompt if "ANSWER" in note else th.text_dim,
                    spacing=1.2, anchor="ra")
        d.rectangle((12, y + L.row_h - 4, min(inner_w - 8, 12 + label_w), y + L.row_h - 3), fill=_lerp(col, th.bg, 0.55))

    def _item_row(self, d, canvas, L: Layout, th: Theme, r: Row, y: int, inner_w: int, selected: bool, cl: Checklist) -> None:
        v: TaskView = r.view
        cy = y + L.row_h // 2
        settled = v.settled
        tomorrow = r.section == "tomorrow"
        current = v.status == "current" and r.section == "today"
        if tomorrow or not v.check:
            tcol, ticol = th.text_dim, th.text_dim
        elif settled:
            tcol, ticol = _lerp(th.text_mid, th.bg, 0.25), th.text_dim
        elif current:
            tcol, ticol = th.text_hi, th.text_hi
        elif r.needs_answer:
            tcol, ticol = th.text_hi, th.prompt
        else:
            tcol, ticol = th.text_mid, th.text_mid
        if selected:
            tcol = th.text_hi
        d.text((12, cy), fmt_hhmm(v.start_min), font=f_num(17), fill=ticol, anchor="lm")

        icon_x = 64
        isz = 16
        iy = cy - isz // 2
        bg = th.card if selected else th.bg
        if not v.check:
            _paste_icon(canvas, "dash", icon_x, iy, isz, th.text_dim)
        elif tomorrow:
            _paste_icon(canvas, "dot", icon_x, iy, isz, th.text_dim)
        elif v.done:
            _paste_icon(canvas, "done", icon_x, iy, isz, OK_GREEN, bg)
        elif v.skipped:
            _paste_icon(canvas, "skip", icon_x, iy, isz, _lerp(BAD_RED, th.bg, 0.2))
        elif r.needs_answer:
            _paste_icon(canvas, "ask", icon_x, iy, isz, th.prompt, bg)
        elif current:
            _paste_icon(canvas, "now", icon_x, iy, isz, th.accent, bg)
        else:
            _paste_icon(canvas, "todo", icon_x, iy, isz, th.text_dim)

        tx = 88
        font = f_bold(17) if selected else f_semi(17)
        title = _ellipsize(d, v.title, font, inner_w - tx - 8)
        d.text((tx, cy + 1), title, font=font, fill=tcol, anchor="lm")
        if v.skipped and not selected:
            tw = d.textlength(title, font=font)
            d.rectangle((tx, cy + 1, tx + tw, cy + 2), fill=_lerp(BAD_RED, th.bg, 0.45))
        armed = cl.confirm is not None and cl.confirm.row_key == r.key
        if armed:
            col = {"done": OK_GREEN, "skip": BAD_RED}.get(cl.confirm.action, th.text_hi)
            d.rectangle((L.list_x + 4, y + L.row_h - 3, L.list_x + inner_w - 1, y + L.row_h - 1), fill=col)

    # ---- detail card for the selected row ----

    def _detail(self, d, canvas, L: Layout, th: Theme, cl: Checklist, snap: DaySnapshot, habit: int) -> FillHint:
        x, y, w, h = L.detail
        d.rectangle((x, y, x + w - 1, y + h - 1), fill=th.card)
        hint = ((x, y + 3, w, h - 3), th.card)
        r = cl.current_row()
        if r is None or r.view is None:
            d.text((x + 12, y + 14), "Nothing planned.", font=f_bold(17), fill=th.text_mid)
            return hint
        v = r.view
        cat = _cat_color(v)
        d.rectangle((x, y, x + w - 1, y + 2), fill=cat if r.section != "tomorrow" else th.text_dim)
        px, inner = x + 12, w - 24
        tf = f_bold(17 if L.landscape else 18)
        max_lines = 4 if L.landscape else 2
        lines = _wrap(d, v.title, tf, inner)
        if len(lines) > max_lines:
            lines = lines[: max_lines - 1] + [_ellipsize(d, " ".join(lines[max_lines - 1:]), tf, inner)]
        ty = y + (10 if L.landscape else 8)
        lh = 22
        for ln in lines:
            d.text((px, ty), ln, font=tf, fill=th.text_hi)
            ty += lh

        end = "24:00" if v.end_min >= 1440 else fmt_hhmm(v.end_min)
        span = f"{fmt_hhmm(v.start_min)}–{end} · {_fmt_dur(v.end_min - v.start_min).upper()}"
        meta_font = f_semi(14)
        if L.landscape:
            d.text((px, ty + 4), span, font=meta_font, fill=th.text_mid)
            ty += 24
            if v.note:
                for ln in _wrap(d, v.note, meta_font, inner)[:2]:
                    d.text((px, ty), ln, font=meta_font, fill=th.text_dim)
                    ty += 19
        else:
            meta = span + (f" · {v.note}" if v.note else "")
            d.text((px, ty + 1), _ellipsize(d, meta, meta_font, inner), font=meta_font, fill=th.text_mid)

        status, tone = self._status(r, snap)
        sy = y + h - (24 if L.landscape else 22)
        sw = _spaced(d, (px, sy), status, f_black(13), tone, spacing=1.3)
        if habit >= 2 and v.check and r.section != "tomorrow":
            label = f"{habit} IN A ROW"
            lw = _spaced_w(d, label, f_bold(13), 1.1)
            if px + sw + 30 + lw <= x + w - 12:
                _spaced(d, (x + w - 12, sy), label, f_bold(13), FLAME, spacing=1.1, anchor="ra")
                _paste_icon(canvas, "flame", x + w - 12 - lw - 16, sy - 1, 13, FLAME, FLAME_CORE)
        if r.section == "today" and v.status == "current" and not v.settled:
            bx1, by = x + w - 12, y + h - 5
            d.rectangle((px, by, bx1, by + 2), fill=th.ash)
            d.rectangle((px, by, px + int((bx1 - px) * max(0.0, min(1.0, v.progress))), by + 2), fill=cat)
        return hint

    @staticmethod
    def _status(r: Row, snap: DaySnapshot) -> Tuple[str, RGB]:
        v = r.view
        th = resolve_theme(snap.theme, snap.now.date())
        if r.section == "tomorrow":
            return "TOMORROW · VIEW ONLY", th.text_dim
        if not v.check:
            return "ON THE SCHEDULE", th.text_dim
        if v.done:
            return "DONE", OK_GREEN
        if v.skipped:
            return "NOT DONE", BAD_RED
        if r.section == "yesterday":
            return "YESTERDAY · DID YOU?", th.prompt
        minute = snap.minute_of_day
        if v.status == "past":
            ago = int(minute - v.end_min)
            return (f"ENDED {_fmt_dur(ago).upper()} AGO · DID YOU?" if ago >= 1 else "JUST ENDED · DID YOU?"), th.prompt
        if v.status == "current":
            return f"NOW · {_fmt_dur(v.remaining_min).upper()} LEFT", th.accent
        return f"IN {_fmt_dur(int(v.start_min - minute)).upper()}", th.text_mid

    # ---- footer: key hints, confirm prompt, feedback ----

    def _footer(self, d, canvas, L: Layout, th: Theme, cl: Checklist, t: float, closes_in: Optional[int]) -> FillHint:
        x, y, w, h = L.footer
        pad = 12
        cy = y + h // 2 - 1
        ks = 17
        conf = cl.confirm
        if conf is not None:
            fg, bg = {"done": (OK_GREEN, (14, 58, 34)), "skip": (BAD_RED, (70, 20, 26))}.get(conf.action, (th.text_hi, th.card))
            d.rectangle((x, y, x + w - 1, y + h - 1), fill=bg)
            key = "right" if conf.action == "done" else "left"
            kw = _keys(canvas, pad, cy - ks // 2, ks, (key,), fg, _lerp(bg, (255, 255, 255), 0.12))
            what = {"done": "AGAIN = DONE", "skip": "AGAIN = NOT DONE", "undo": "AGAIN = UNDO"}[conf.action]
            _spaced(d, (pad + kw + 8, cy - 9), what, f_black(14), fg, spacing=1.5)
            left = cl.confirm_left(t)
            d.rectangle((x, y + h - 4, x + int((w - 1) * left), y + h - 1), fill=fg)
            return (x, y, w, h), bg

        d.rectangle((x, y, x + w - 1, y + h - 1), fill=th.bg)
        d.rectangle((x + pad, y, x + w - pad, y + 1), fill=th.card_border)
        if cl.flash is not None:
            text, tone, _ = cl.flash
            col = {"ok": OK_GREEN, "bad": BAD_RED, "warn": th.prompt}.get(tone, th.text_mid)
            ix = pad
            if tone == "ok":
                _paste_icon(canvas, "done", ix, cy - 8, 16, OK_GREEN, th.bg)
                ix += 22
            elif tone == "bad":
                _paste_icon(canvas, "skip", ix, cy - 8, 16, BAD_RED)
                ix += 22
            label = text.split(" · ", 1)
            head = label[0]
            hw = _spaced(d, (ix, cy - 9), head, f_black(14), col, spacing=1.4)
            if len(label) > 1:
                rest = _ellipsize(d, label[1], f_semi(15), w - pad - (ix + hw + 10))
                d.text((ix + hw + 10, cy + 1), rest, font=f_semi(15), fill=th.text_mid, anchor="lm")
            return (x, y + 2, w, h - 2), th.bg

        if closes_in is not None and closes_in <= 5:
            _spaced(d, (x + w // 2, cy - 8), f"CLOSING IN {closes_in}", f_bold(13), th.text_dim, spacing=1.4, anchor="ma")
            return (x, y + 2, w, h - 2), th.bg

        r = cl.current_row()
        cap = th.card_border
        f = f_bold(13)
        if r is not None and r.view is not None and r.section != "tomorrow" and r.view.check:
            v = r.view
            xx = pad
            if not v.done:
                xx += _keys(canvas, xx, cy - ks // 2, ks, ("right", "right"), OK_GREEN, cap)
                xx += 5 + _spaced(d, (xx + 5, cy - 8), "DONE", f, OK_GREEN, spacing=1.2) + 14
            left_word = "UNDO" if v.settled else "SKIP"
            left_col = th.text_mid if v.settled else BAD_RED
            xx += _keys(canvas, xx, cy - ks // 2, ks, ("left", "left"), left_col, cap)
            _spaced(d, (xx + 5, cy - 8), left_word, f, left_col, spacing=1.2)
        elif r is not None and r.section == "tomorrow":
            _spaced(d, (pad, cy - 8), "TOMORROW · VIEW ONLY", f, th.text_dim, spacing=1.2)
        close_w = _spaced_w(d, "CLOSE", f, 1.2)
        cx = x + w - pad - close_w
        _spaced(d, (cx, cy - 8), "CLOSE", f, th.text_dim, spacing=1.2)
        kx = cx - 6 - (ks * 2 + 2)
        _keys(canvas, kx, cy - ks // 2, ks, ("up", "down"), th.text_mid, cap)
        return (x, y + 2, w, h - 2), th.bg
