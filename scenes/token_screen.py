"""Daily token tracker: today's Claude tokens, their API-equal dollar value, and a loud cheer.

Layout (portrait 320x480; landscape uses two columns):
    ◎ TOKENS TODAY                 WED 2 DEC
         ✦   $59.38   ✦          big gold number, slow twinkling sparkles
          API-EQUAL VALUE
    126.2M tokens · 291 replies · 5 sessions
    ▰▰▰▰▰▰▰▰▰▰▰▰▱▱  read / write / in / out
    ▁▂▅█▃ ... 24 hourly bars, the current hour lit
    NEXT BADGE $75 ▰▰▰▰▰▱▱  79%
    WEEK $122 · BEST $45 · 3-DAY STREAK
    ╭─ ON FIRE ────────────────╮      the cheer card: gradient headline + one fact
    │ Claude wrote 4.5 novels  │
    ╰──────────────────────────╯

Only the sparkles move (twice a second, tiny regions). Numbers change when the ledger rescans (15 s).
The cheer rotates every 20 s. Nothing blinks.
"""

from __future__ import annotations

import math
from datetime import datetime
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, List, Optional, Tuple

from PIL import Image, ImageDraw

from core.token_usage import TokenSummary, fmt_money, fmt_tokens
from scenes.planner_screen import _ellipsize, _lerp, _spaced, _spaced_w, _wrap, f_black, f_bold, f_num, f_semi

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]
FillHint = Tuple[Rect, RGB]

BG: RGB = (13, 11, 9)
CARD: RGB = (28, 24, 20)
LINE: RGB = (52, 46, 40)
TEXT: RGB = (248, 244, 236)
MID: RGB = (196, 188, 176)
DIM: RGB = (122, 114, 104)
GOLD: RGB = (255, 204, 72)
GOLD_HI: RGB = (255, 240, 170)
ORANGE: RGB = (255, 138, 48)
PINK: RGB = (255, 92, 150)
CYAN: RGB = (96, 210, 255)
GREEN: RGB = (60, 214, 136)

MILESTONES = (1, 5, 10, 25, 50, 75, 100, 150, 200, 300, 500, 750, 1000, 1500, 2000)
KIND_COLORS = {"read": (92, 150, 255), "write": (176, 128, 255), "in": CYAN, "out": GOLD}

NOVEL_TOKENS = 160_000  # ~120k words
BIBLE_TOKENS = 1_000_000  # ~780k words


@dataclass(frozen=True)
class Provider:
    key: str  # wheel / logo key
    title: str  # header
    who: str  # "Claude wrote ..."
    hi: RGB  # money gradient
    lo: RGB


PROVIDERS = {
    "tokens": Provider("tokens", "CLAUDE TOKENS", "Claude", GOLD_HI, ORANGE),
    "tokens_agy": Provider("tokens_agy", "ANTIGRAVITY TOKENS", "Antigravity", (200, 232, 255), (80, 140, 255)),
    "tokens_gpt": Provider("tokens_gpt", "CODEX TOKENS", "Codex", (200, 255, 236), (40, 190, 150)),
}


def next_milestone(cost: float) -> Tuple[float, float]:
    """(previous milestone, next milestone)."""
    prev = 0.0
    for m in MILESTONES:
        if cost < m:
            return prev, float(m)
        prev = float(m)
    step = 1000.0
    return prev + step * math.floor((cost - prev) / step), prev + step * (math.floor((cost - prev) / step) + 1)


def cheer(s: TokenSummary, now: datetime, who: str = "Claude") -> Tuple[str, str, Tuple[RGB, RGB]]:
    """(headline, fact, gradient) for the cheer card. Rotates every 20 s through the facts that apply."""
    u = s.usage
    if not s.ready:
        return "COUNTING…", f"Reading today's {who} transcripts", (GOLD, ORANGE)
    if u.replies == 0:
        return "FRESH START", "The first prompt of the day sets the tone", (CYAN, GREEN)
    facts: List[Tuple[str, str, Tuple[RGB, RGB]]] = []
    if s.best_cost > 0 and u.cost > s.best_cost:
        pct = int(round((u.cost / s.best_cost - 1) * 100))
        facts.append(("NEW RECORD!", f"Best day this week, {pct}% above the old high", (GOLD_HI, ORANGE)))
    elif s.best_cost > 0 and u.cost >= 0.6 * s.best_cost:
        facts.append(("CLOSING IN", f"{int(u.cost / s.best_cost * 100)}% of your best day ({fmt_money(s.best_cost)})",
                      (GOLD, PINK)))
    novels = u.output / NOVEL_TOKENS
    if novels >= 0.5:
        facts.append(("WORDSMITH", f"{who} wrote {novels:.1f} novels' worth for you today", (PINK, ORANGE)))
    bibles = u.cache_read / BIBLE_TOKENS
    if bibles >= 1:
        facts.append(("DEEP FOCUS", f"Context read: about {bibles:.0f} Bibles of text", (CYAN, (176, 128, 255))))
    if s.streak >= 2:
        facts.append((f"{s.streak}-DAY STREAK", "Keep the chain alive. Build something today too", (ORANGE, PINK)))
    if s.limits:
        lim = " · ".join(f"{k} {v:.0f}%" for k, v in s.limits)
        facts.append(("PLAN ROOM", f"Plan used: {lim}. Plenty left to build" if max(v for _, v in s.limits) < 70
                      else f"Plan used: {lim}. Spend it on what matters", (CYAN, GREEN)))
    if s.top_project:
        facts.append(("SHIPPING", f"{s.top_project} led the day", (GREEN, CYAN)))
    peak = max(range(24), key=lambda h: s.hours[h]) if any(s.hours) else None
    if peak is not None and s.hours[peak] > 0:
        facts.append(("PEAK HOUR", f"{peak:02d}:00 was your strongest hour: {fmt_money(s.hours[peak])}", (GOLD, ORANGE)))
    if u.cost >= 50:
        facts.append(("UNSTOPPABLE", f"{fmt_money(u.cost)} of frontier compute put to work", (GOLD_HI, PINK)))
    elif u.cost >= 10:
        facts.append(("ON FIRE", f"{fmt_money(u.cost)} of frontier compute put to work", (GOLD, ORANGE)))
    else:
        facts.append(("WARMING UP", "Every big build starts with one small prompt", (CYAN, GOLD)))
    i = (int(now.timestamp()) // 20) % len(facts)
    return facts[i]


@lru_cache(maxsize=32)
def _gradient_text(text: str, size: int, c1: RGB, c2: RGB, spacing: float) -> Image.Image:
    font = f_black(size)
    tmp = ImageDraw.Draw(Image.new("L", (4, 4)))
    w = _spaced_w(tmp, text, font, spacing) + 4
    h = size + 8
    mask = Image.new("L", (w, h), 0)
    _spaced(ImageDraw.Draw(mask), (1, 1), text, font, 255, spacing=spacing)
    grad = Image.new("RGB", (w, h))
    gd = ImageDraw.Draw(grad)
    for x in range(w):
        gd.line([(x, 0), (x, h)], fill=_lerp(c1, c2, x / max(1, w - 1)))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    return out


def _sparkle(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, col: RGB) -> None:
    if r < 1:
        return
    k = r * 0.28
    d.polygon([(cx, cy - r), (cx + k, cy - k), (cx + r, cy), (cx + k, cy + k), (cx, cy + r), (cx - k, cy + k),
               (cx - r, cy), (cx - k, cy - k)], fill=col)


class TokenScreenRenderer:
    SPARK_BOX = 22

    def __init__(self, provider: str = "tokens") -> None:
        self.p = PROVIDERS.get(provider, PROVIDERS["tokens"])

    def _geom(self, w: int, h: int):
        if w > h:
            return dict(land=True, hero=(0, 36, 236, 104), stats=(12, 142, 224, 64), hours=(250, 44, 218, 112),
                        mile=(250, 166, 218, 46), cheer=(12, 214, w - 24, h - 222), header=(0, 0, w, 32))
        return dict(land=False, hero=(0, 36, w, 104), stats=(12, 142, w - 24, 62), hours=(12, 210, w - 24, 96),
                    mile=(12, 314, w - 24, 52), cheer=(12, 374, w - 24, h - 382), header=(0, 0, w, 32))

    def content_key(self, s: TokenSummary, now: datetime, t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        return size, s.version, s.ready, s.today, now.hour, int(now.timestamp()) // 20, int(t)

    def draw(self, canvas: Image.Image, s: TokenSummary, now: datetime, t: float) -> List[FillHint]:
        w, h = canvas.size
        g = self._geom(w, h)
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=BG)
        hints: List[FillHint] = []
        u = s.usage

        # header
        from scenes.mode_wheel import paste_logo

        from scenes.mode_wheel import COLORS

        paste_logo(canvas, self.p.key, 24, 16, 22, COLORS.get(self.p.key, GOLD), BG)
        title = self.p.title if w > h or len(self.p.title) <= 14 else self.p.title.split()[0]
        _spaced(d, (42, 9), title, f_black(14), TEXT, spacing=2.0)
        _spaced(d, (w - 12, 11), now.strftime("%a %d %b").upper(), f_bold(12), DIM, spacing=1.3, anchor="ra")
        d.rectangle((12, 31, w - 12, 31), fill=LINE)
        hints.append(((0, 0, w, 30), BG))

        # hero: the dollar value, gold, with sparkles
        hx, hy, hw, hh = g["hero"]
        money = fmt_money(u.cost) if s.ready else "$…"
        size = 62 if len(money) <= 6 else 52
        cx = hx + hw // 2
        tile = _gradient_text(money, size, self.p.hi, self.p.lo, 0.5)
        tw = max(tile.width, 150)
        canvas.paste(tile, (cx - tile.width // 2, hy + 4), tile)
        _spaced(d, (cx, hy + size + 16), "API-EQUAL VALUE", f_bold(11), DIM, spacing=2.0, anchor="ma")
        hints.append(((cx - tw // 2 - 2, hy, tw + 4, hh), BG))
        b = self.SPARK_BOX
        lo, hi = hx + b // 2 + 1, hx + hw - b // 2 - 1
        half = tw // 2
        sparks = [(cx - half - 16, hy + 20, 0.0), (cx + half + 14, hy + 14, 1.7),
                  (cx - half - 6, hy + 66, 3.1), (cx + half + 20, hy + 60, 4.4)]
        for sx, sy, ph in sparks:
            sx = max(lo, min(hi, sx))
            if abs(sx - cx) < half + b // 2:
                continue  # no room beside the number
            phase = (math.sin(int(t) * 1.3 + ph) + 1) / 2  # slow swell 0..1, one step a second
            _sparkle(d, sx, sy, 3 + 6 * phase, _lerp(ORANGE, GOLD_HI, phase))
            hints.append(((sx - b // 2, sy - b // 2, b, b), BG))

        # stats line + composition bar
        x, y, sw, sh = g["stats"]
        bits = [f"{fmt_tokens(u.tokens)} tokens", f"{u.replies} replies",
                f"{s.sessions} session{'s' if s.sessions != 1 else ''}"]
        while len(bits) > 1 and d.textlength(" · ".join(bits), font=f_semi(15)) > sw:
            bits.pop()
        d.text((x + sw // 2, y), " · ".join(bits), font=f_semi(15), fill=MID, anchor="ma")
        parts = [("read", u.cache_read), ("write", u.cache_write), ("in", u.input), ("out", u.output)]
        tot = max(1, sum(v for _, v in parts))
        by = y + 24
        d.rounded_rectangle((x, by, x + sw - 1, by + 9), radius=4, fill=LINE)
        bx = x
        for i, (k, v) in enumerate(parts):
            seg = int(round((sw - 1) * v / tot))
            if k == "out":
                seg = max(seg, 4 if v else 0)  # the small but expensive part stays visible
            if seg <= 0:
                continue
            end = min(x + sw - 1, bx + seg)
            d.rectangle((bx, by, end, by + 9), fill=KIND_COLORS[k])
            bx = end
        ly = by + 15
        lx = x
        for k, v in parts:
            txt = f"{k.upper()} {fmt_tokens(v)}"
            nxt_w = 11 + _spaced_w(d, txt, f_bold(11), 0.6) + 10
            if lx + nxt_w - 10 > x + sw:
                break
            d.rectangle((lx, ly + 3, lx + 7, ly + 10), fill=KIND_COLORS[k])
            _spaced(d, (lx + 11, ly), txt, f_bold(11), DIM, spacing=0.6)
            lx += nxt_w
        hints.append(((x, y, sw, sh), BG))

        # hourly bars
        x, y, bw, bh = g["hours"]
        _spaced(d, (x, y), "BY HOUR", f_bold(11), DIM, spacing=1.6)
        if s.top_model:
            _spaced(d, (x + bw, y), s.top_model.upper(), f_bold(11), DIM, spacing=1.4, anchor="ra")
        top = y + 18
        base = y + bh - 16
        peak = max(s.hours) if any(s.hours) else 1.0
        col_w = bw / 24
        for hr in range(24):
            v = s.hours[hr]
            x0 = int(x + hr * col_w + 1)
            x1 = int(x + (hr + 1) * col_w - 2)
            if hr > now.hour:
                d.rectangle((x0, base - 1, x1, base), fill=LINE)
                continue
            hgt = int((base - top) * v / peak) if peak > 0 else 0
            c = GOLD if hr == now.hour else (_lerp(ORANGE, GOLD, v / peak) if v > 0 else LINE)
            d.rectangle((x0, base - max(2, hgt), x1, base), fill=c)
        for hr in (0, 6, 12, 18):
            d.text((x + hr * col_w + 1, base + 3), f"{hr:02d}", font=f_bold(10), fill=DIM)
        hints.append(((x, y, bw, bh), BG))

        # milestone + week line
        x, y, mw, mh = g["mile"]
        prev, nxt = next_milestone(u.cost)
        frac = 0.0 if nxt <= prev else (u.cost - prev) / (nxt - prev)
        lead = f"NEXT BADGE {fmt_money(nxt).replace('.00', '')}"
        _spaced(d, (x, y), lead, f_black(12), GOLD, spacing=1.4)
        _spaced(d, (x + mw, y), f"{int(frac * 100)}%", f_black(12), GOLD, spacing=1.0, anchor="ra")
        d.rounded_rectangle((x, y + 18, x + mw - 1, y + 25), radius=3, fill=LINE)
        d.rounded_rectangle((x, y + 18, x + max(6, int((mw - 1) * frac)), y + 25), radius=3, fill=GOLD)
        parts2 = [" ".join(f"{k} {v:.0f}%" for k, v in s.limits)] if s.limits else []
        parts2.append(f"WEEK {fmt_money(s.week_cost)}")
        if s.best_cost > 0:
            parts2.append(f"BEST {fmt_money(max(s.best_cost, u.cost))}")
        if s.streak >= 2:
            parts2.append(f"{s.streak}-DAY STREAK")
        while len(parts2) > 1 and _spaced_w(d, "  ·  ".join(parts2), f_bold(11), 1.0) > mw:
            parts2.pop()
        _spaced(d, (x, y + 32), "  ·  ".join(parts2), f_bold(11), MID, spacing=1.0)
        hints.append(((x, y, mw, mh), BG))

        # cheer card
        x, y, cw, ch = g["cheer"]
        head, fact, (c1, c2) = cheer(s, now, self.p.who)
        d.rounded_rectangle((x, y, x + cw - 1, y + ch - 1), radius=12, fill=CARD)
        # gradient frame along the top edge
        for i in range(cw - 24):
            d.point((x + 12 + i, y), fill=_lerp(c1, c2, i / max(1, cw - 25)))
            d.point((x + 12 + i, y + 1), fill=_lerp(c1, c2, i / max(1, cw - 25)))
        hs = 26 if len(head) <= 11 else 21
        tile = _gradient_text(head, hs, c1, c2, 1.6)
        canvas.paste(tile, (x + 14, y + 10), tile)
        fy = y + 14 + hs + 6
        for line in _wrap(d, fact, f_semi(15), cw - 28)[: max(1, (ch - (fy - y) - 4) // 19)]:
            d.text((x + 14, fy), line, font=f_semi(15), fill=MID)
            fy += 19
        hints.append(((x + 4, y + 4, cw - 8, ch - 8), CARD))
        return hints
