"""TOKEN WARS: this week's token burn for Claude, ChatGPT (Codex) and Gemini (Antigravity), in dollars,
with the three of them brawling in a little arena on top.

Layout (portrait 320x480; landscape puts the numbers in two columns under a wide arena):
    TOKEN WARS                      28 NOV – 4 DEC
    ┌ arena ────────────────────────────────────┐   fights: dashes, punches (arms out), POW bursts,
    │   👑            POW!                       │   damage numbers, HP bars, K.O.; after every match a
    │  [claude]     [gemini]       [codex]      │   podium by weekly burn with cheer / wave / sulk poses
    └───────────────────────────────────────────┘
       · · · · ·  $192.47  · · · · ·        jackpot total: counts up, shakes, cycles colour, chasing lights
    ◉ CLAUDE  ▰▰▰▰▰▰▰▰▰▰▰▱   $155.10
    ◉ GEMINI  ▰▱▱▱▱▱▱▱▱▱▱▱    $19.36
    ◉ GPT     ▰▱▱▱▱▱▱▱▱▱▱▱    $17.33
    [7-day stacked bars]  <->  [top models]       switches every 5 s
    CLAUDE LEADS BY $136                           a new line every 2 s (one is a "top secret" water estimate)

The fight and podium are choreographed from the clock (3 frames a second), so every frame is
reproducible. The arena changes every frame, the total every third frame, the rest only now and then.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from core.token_usage import Usage, fmt_money, fmt_tokens, short_model
from scenes.claude_mascot import CLAUDE_ORANGE, mascot_cells
from scenes.planner_screen import _ellipsize, _lerp, _spaced, _spaced_w, f_black, f_bold
from scenes.token_screen import _gradient_text, _sparkle

RGB = Tuple[int, int, int]
Rect = Tuple[int, int, int, int]
FillHint = Tuple[Rect, RGB]

BG: RGB = (10, 9, 14)
ARENA: RGB = BG  # same as the page: the arena costs nothing to clear
FLOOR: RGB = (44, 38, 58)
LINE: RGB = (52, 46, 64)
TEXT: RGB = (248, 244, 236)
MID: RGB = (192, 186, 200)
DIM: RGB = (120, 112, 134)
GOLD: RGB = (255, 204, 72)
GOLD_HI: RGB = (255, 240, 170)
ORANGE: RGB = (255, 128, 48)
PINK: RGB = (255, 92, 150)
CYAN: RGB = (96, 220, 255)
VIOLET: RGB = (176, 128, 255)
BURST: RGB = (255, 226, 80)
BURST_EDGE: RGB = (255, 120, 40)
HP_LOW: RGB = (240, 80, 80)
SECRET: RGB = (230, 60, 60)
BULB_DIM: RGB = (70, 52, 30)

FPS = 3
ROUND = 9  # frames per exchange
MATCH = 6  # exchanges per match
PODIUM = 15  # frames of podium after every match
CYCLE = MATCH * ROUND + PODIUM
SCALE = 4
HYPE_FRAMES = 6  # a new hype line every 2 s
CHART_FRAMES = 15  # chart view switches every 5 s
HERO_FRAMES = 4  # the jackpot total jumps every 4 frames (it is the biggest repaint)

# Water: a rough public estimate (Li et al. 2023, "Making AI Less Thirsty": ~0.5 L per 10-50 medium
# replies) works out near 30 ml per 1,000 generated tokens. Input costs far less compute than output,
# and cached input less again, so they are weighted down.
WATER_L_PER_1K = 0.03
WATER_WEIGHTS = {"output": 1.0, "input": 0.1, "cache_write": 0.1, "cache_read": 0.01}

# Codex-style character for GPT: a rounded terminal with a >_ prompt for a face
CODEX_GRID = (
    "..HHHHHHHH..",
    ".HHHHHHHHHH.",
    "HHDDDDDDDDHH",
    "HHDPDDDDDDHH",
    "HHDDPDDDDDHH",
    "HHDPDDUUUDHH",
    "HHDDDDDDDDHH",
    ".HHHHHHHHHH.",
)
GEMINI_GRID = (
    ".....SS.....",
    "....SSSS....",
    "...SSSSSS...",
    "SSSSSSSSSSSS",
    ".SSESSSSESS.",
    "..SSSSSSSS..",
    "...SSSSSS...",
    "....SSSS....",
)
SHOULDER = {"CLAUDE": 4, "GPT": 3, "GEMINI": 3}
WORDS = ("POW!", "BAM!", "WHAM!", "ZAP!", "BONK!", "KAPOW!", "CRIT!", "OOF!", "SMASH!", "BOOM!")
JACKPOT = ((GOLD_HI, ORANGE), (GOLD_HI, PINK), (CYAN, GOLD_HI), (GOLD, VIOLET), (PINK, GOLD_HI), (GOLD_HI, CYAN))


def water_liters(u: Usage) -> float:
    w = (u.output * WATER_WEIGHTS["output"] + u.input * WATER_WEIGHTS["input"]
         + u.cache_write * WATER_WEIGHTS["cache_write"] + u.cache_read * WATER_WEIGHTS["cache_read"])
    return w / 1000 * WATER_L_PER_1K


@dataclass(frozen=True)
class Fighter:
    key: str  # wheel/logo key of its own token screen
    name: str
    color: RGB
    home: float  # arena x, 0..1
    week_cost: float
    week_tokens: int
    days: Tuple[float, ...]  # last 7 days, dollars, oldest first
    ready: bool
    output: int = 0
    replies: int = 0
    water: float = 0.0


@dataclass(frozen=True)
class WarStats:
    fighters: Tuple[Fighter, ...]
    first: date
    today: date
    version: Tuple[int, ...]
    models: Tuple[Tuple[str, float, int, RGB], ...] = ()  # (short name, dollars, tokens, colour), top first

    @property
    def total(self) -> float:
        return sum(f.week_cost for f in self.fighters)

    @property
    def water(self) -> float:
        return sum(f.water for f in self.fighters)

    @property
    def leader(self) -> Optional[Fighter]:
        best = max(self.fighters, key=lambda f: f.week_cost)
        return best if best.week_cost > 0 else None

    def ranking(self) -> List[int]:
        return sorted(range(len(self.fighters)), key=lambda i: -self.fighters[i].week_cost)


FIGHTER_DEFS = (  # ledger key, name, colour, home slot
    ("tokens", "CLAUDE", CLAUDE_ORANGE, 0.2),
    ("tokens_agy", "GEMINI", (96, 170, 255), 0.5),
    ("tokens_gpt", "GPT", (64, 214, 176), 0.8),
)


def war_stats(ledgers: Dict[str, Any], today: Optional[date] = None) -> WarStats:
    """Build the week's numbers from the engine's three ledgers (claude, antigravity, codex)."""
    today = today or date.today()
    out = []
    versions = []
    models: List[Tuple[str, float, int, RGB]] = []
    first = today
    for key, name, color, home in FIGHTER_DEFS:
        led = ledgers.get(key)
        days = led.week(today) if led is not None else []
        if days:
            first = days[0][0]
        tot = Usage()
        for _, u in days:
            tot.add(u)
        out.append(Fighter(key, name, color, home, tot.cost, tot.tokens, tuple(u.cost for _, u in days) or (0.0,) * 7,
                           bool(led is not None and led.summary(today).ready), tot.output, tot.replies,
                           water_liters(tot)))
        versions.append(led.version if led is not None else -1)
        if led is not None:
            merged: Dict[str, Tuple[float, int]] = {}
            for m, u in led.week_models(today).items():
                nm = short_model(m)
                c, t = merged.get(nm, (0.0, 0))
                merged[nm] = (c + u.cost, t + u.tokens)
            models += [(nm, c, t, color) for nm, (c, t) in merged.items() if c > 0]
    models.sort(key=lambda m: -m[1])
    return WarStats(tuple(out), first, today, tuple(versions), tuple(models[:4]))


# ---------------------------------------------------------------------------
# sprites
# ---------------------------------------------------------------------------


def _grid(f: Fighter, pose: str, frame: int) -> List[List[Optional[RGB]]]:
    eye = (24, 16, 14)
    hurt = pose in ("hit", "sad")
    if f.name == "CLAUDE":
        step = 2 if pose in ("idle", "hit", "sad", "cheer", "wave") else frame % 2
        return mascot_cells(step=step, blink=hurt, happy=pose in ("cheer", "wave"), body=f.color, eye=eye)
    if f.name == "GPT":
        screen = (14, 30, 30)
        glow = (150, 255, 230)
        pal = {"H": f.color, "D": screen, "P": screen if hurt else glow, "U": glow if not hurt else (90, 160, 140)}
        rows = CODEX_GRID
        grid = [[pal.get(ch) for ch in row] for row in rows]
        if hurt:  # the prompt turns into a little "x"
            for (r, c) in ((3, 3), (3, 5), (4, 4), (5, 3), (5, 5)):
                grid[r][c] = glow
    else:
        pal = {"S": f.color, "E": f.color if hurt else eye}
        grid = [[pal.get(ch) for ch in row] for row in GEMINI_GRID]
    legs = [None] * 12
    lifted = pose in ("dash", "attack") and frame % 2
    for c in (3, 8):
        legs[c] = f.color
    grid.append(list(legs))
    grid.append([None] * 12 if lifted else list(legs))
    return grid


def _arm_cells(f: Fighter, pose: str, frame: int, facing: int) -> List[Tuple[int, int]]:
    """Arm cells outside the 12-wide body, as (col, row); col -1 is left of the body, 12 right of it."""
    s = SHOULDER[f.name]
    front = 12 if facing > 0 else -1
    step = 1 if facing > 0 else -1
    if pose == "attack":
        return [(front, s), (front + step, s), (front + 2 * step, s - 1), (front + 2 * step, s)]
    if pose == "cheer":
        return [(-1, s - 1), (-1, s - 2), (-1, s - 3), (12, s - 1), (12, s - 2), (12, s - 3)]
    if pose == "wave":
        up = [(12, s - 1), (12, s - 2), (13 if frame % 2 else 12, s - 3)]
        return [(-1, s), (-1, s + 1)] + up
    if pose == "sad":
        return [(-1, s + 1), (-1, s + 2), (12, s + 1), (12, s + 2)]
    if pose == "hit":
        return [(-1, s - 1), (12, s - 1)]
    return []


def _draw_sprite(d: ImageDraw.ImageDraw, f: Fighter, pose: str, frame: int, x: int, y: int,
                 facing: int = 1) -> Tuple[int, int]:
    """Draw with the feet at (x center, y). Returns the body's top-left."""
    g = _grid(f, pose, frame)
    w, h = 12 * SCALE, len(g) * SCALE
    x0, y0 = int(x - w / 2), int(y - h)
    for r, row in enumerate(g):
        for c, col in enumerate(row):
            if col is not None:
                d.rectangle((x0 + c * SCALE, y0 + r * SCALE, x0 + (c + 1) * SCALE - 1, y0 + (r + 1) * SCALE - 1),
                            fill=col)
    fist = _lerp(f.color, (255, 255, 255), 0.35)
    cells = _arm_cells(f, pose, frame, facing)
    for i, (c, r) in enumerate(cells):
        col = fist if (pose == "attack" and i >= 2) else f.color
        d.rectangle((x0 + c * SCALE, y0 + r * SCALE, x0 + (c + 1) * SCALE - 1, y0 + (r + 1) * SCALE - 1), fill=col)
    return x0, y0


def _crown(d: ImageDraw.ImageDraw, cx: int, top: int, s: int = 2) -> None:
    pts = ["G.G.G", "GGGGG", "GGGGG"]
    x0 = cx - (5 * s) // 2
    for r, row in enumerate(pts):
        for c, ch in enumerate(row):
            if ch == "G":
                d.rectangle((x0 + c * s, top + r * s, x0 + c * s + s - 1, top + r * s + s - 1), fill=GOLD)


INNER = 0.62  # a burst's valleys sit at 62-72% of its radius; the word must fit inside that ellipse
SQUASH = 0.72  # bursts are drawn flattened vertically


def _burst_fit(r: float, word: str) -> Tuple[float, Any, Tuple[int, int, int, int]]:
    """Fit the word inside the burst's inner ellipse: keep the text readable (13 px or more) and grow the
    burst for long words, up to 1.75x (1.55x for the big centre bursts, which have less headroom).
    Only if that is not enough does the text get smaller. Returns (radius, font, ink bbox)."""
    probe = ImageDraw.Draw(Image.new("L", (4, 4)))
    cap = r * (1.55 if r > 30 else 1.75)

    def fits(rr: float, size: int):
        fnt = f_black(size)
        l, t, rgt, b = probe.textbbox((0, 0), word, font=fnt)
        # a w x h box fits an ellipse with semi-axes A, B when (w/2A)^2 + (h/2B)^2 <= 1
        A, B = INNER * rr - 2, INNER * rr * SQUASH - 1
        ok = A > 0 and B > 0 and ((rgt - l) / (2 * A)) ** 2 + ((b - t) / (2 * B)) ** 2 <= 1.0
        return ok, fnt, (l, t, rgt, b)

    for sizes, start in (((16, 15, 14, 13), r), ((12, 11, 10), cap)):  # smaller text only in the biggest star
        rr = start
        while True:
            for size in sizes:
                ok, fnt, bb = fits(rr, size)
                if ok:
                    return rr, fnt, bb
            if rr >= cap:
                break
            rr = min(cap, rr * 1.06)
    ok, fnt, bb = fits(cap, 10)
    return cap, fnt, bb


def _burst(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, word: str, seed: int) -> None:
    r, fnt, (l, t, rgt, b) = _burst_fit(r, word)
    rng = random.Random(seed)
    pts = []
    n = 14
    for i in range(n):
        a = 2 * math.pi * i / n + rng.random() * 0.2
        rr = r if i % 2 == 0 else r * (INNER + rng.random() * 0.1)
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a) * SQUASH))
    d.polygon(pts, fill=BURST, outline=BURST_EDGE)
    # centre the word by its drawn pixels, not its font box
    d.text((cx - (l + rgt) / 2, cy - (t + b) / 2), word, font=fnt, fill=(40, 16, 10))


# ---------------------------------------------------------------------------
# choreography
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Beat:
    xs: Tuple[float, ...]  # feet x, 0..1 of arena width
    lift: Tuple[int, ...]  # pixels up
    poses: Tuple[str, ...]
    facing: Tuple[int, ...]
    burst: Optional[Tuple[float, float, str, bool]]  # x (0..1), height above floor, word, big
    dmg: Optional[Tuple[int, str, int]]  # fighter index, text, rise in px
    hp: Optional[Tuple[int, ...]]  # None on the podium
    podium: Optional[Tuple[int, ...]] = None  # fighter index per place (1st, 2nd, 3rd)
    podium_step: int = 0


def _round_plan(stats: WarStats, r: int) -> Tuple[bool, int, int, int, str]:
    rng = random.Random(r * 7919 + stats.today.toordinal())
    total = stats.total or 1.0
    weights = [max(0.18, f.week_cost / total) for f in stats.fighters]
    mayhem = rng.random() < 0.2
    a = rng.choices(range(3), weights=weights)[0]
    d = rng.choice([i for i in range(3) if i != a])
    dmg = rng.randint(9, 22) + int(10 * weights[a])
    return mayhem, a, d, dmg, rng.choice(WORDS)


PODIUM_X = {0: 0.5, 1: 0.24, 2: 0.76}  # place -> x
PODIUM_H = {0: 26, 1: 18, 2: 12}  # place -> block height


def beat_at(stats: WarStats, frame: int) -> Beat:
    m, local = divmod(frame, CYCLE)
    homes = [f.home for f in stats.fighters]
    facing = [1 if h < 0.5 else -1 for h in homes]
    if local >= MATCH * ROUND:  # podium by weekly burn
        p = local - MATCH * ROUND
        rank = stats.ranking()
        xs, lift, poses = list(homes), [0, 0, 0], ["idle"] * 3
        for place, i in enumerate(rank):
            tx = PODIUM_X[place]
            if p < 2:  # walk over and jump up
                u = (p + 1) / 3
                xs[i] = homes[i] + (tx - homes[i]) * u
                lift[i] = 10 * p
                poses[i] = "dash"
            else:
                xs[i] = tx
                lift[i] = PODIUM_H[place]
                if place == 0:
                    poses[i] = "cheer"
                    lift[i] += 6 if p % 2 else 0  # victory hop
                elif place == 1:
                    poses[i] = "wave"
                else:
                    poses[i] = "sad"
            facing[i] = 1 if xs[i] < 0.5 else -1
        return Beat(tuple(xs), tuple(lift), tuple(poses), tuple(facing), None, None, None, tuple(rank), p)

    r = m * MATCH + local // ROUND
    k = local % ROUND
    xs = list(homes)
    lift = [0, 0, 0]
    poses = ["idle"] * 3
    burst = None
    dmg_t = None
    hp = [100, 100, 100]
    for rr in range(m * MATCH, r + 1):
        mayhem, a, dd, dmg, _ = _round_plan(stats, rr)
        if rr < r or k >= 3:
            if mayhem:
                for i in range(3):
                    hp[i] = max(4, hp[i] - dmg // 2)
            else:
                hp[dd] = max(4, hp[dd] - dmg)
    mayhem, a, d, dmg, word = _round_plan(stats, r)
    if local // ROUND == MATCH - 1 and k == ROUND - 1:  # K.O. on whoever is lowest
        loser = min(range(3), key=lambda i: hp[i])
        poses[loser] = "hit"
        return Beat(tuple(xs), (0, 0, 0), tuple(poses), tuple(facing), (homes[loser], 62, "K.O.!", True), None,
                    tuple(hp))
    if mayhem:
        mid = 0.5
        if k in (1, 2):
            u = k / 3
            for i in range(3):
                xs[i] = homes[i] + (mid + (i - 1) * 0.17 - homes[i]) * u
                lift[i] = 8 if k == 2 else 0
                poses[i] = "dash"
        elif k in (3, 4, 5):
            for i in range(3):
                shake = (2 if (k + i) % 2 else -2) / 320
                xs[i] = mid + (i - 1) * 0.17 + shake
                poses[i] = "hit" if k >= 4 and i != (k % 3) else "attack"
                facing[i] = 1 if i == 0 else (-1 if i == 2 else (1 if k % 2 else -1))
            burst = (mid, 62, "MAYHEM!", True)
        elif k in (6, 7):
            u = (k - 5) / 3
            for i in range(3):
                start = mid + (i - 1) * 0.17
                xs[i] = start + (homes[i] - start) * u
                poses[i] = "dash"
        return Beat(tuple(xs), tuple(lift), tuple(poses), tuple(facing), burst, None, tuple(hp))

    direction = 1 if homes[d] > homes[a] else -1
    facing[a] = direction
    facing[d] = -direction
    target = homes[d] - direction * 0.185
    if k in (1, 2):
        u = k / 3
        xs[a] = homes[a] + (target - homes[a]) * u
        lift[a] = 10 if k == 2 else 4
        poses[a] = "dash"
    elif k == 3:
        xs[a] = target
        poses[a] = "attack"
        xs[d] = homes[d] + direction * 0.02
        poses[d] = "hit"
        burst = ((target + homes[d]) / 2, 50, word, False)
        dmg_t = (d, f"-{dmg}", 0)
    elif k == 4:
        xs[a] = target
        poses[a] = "attack"
        xs[d] = homes[d] + direction * 0.05
        lift[d] = 6
        poses[d] = "hit"
        burst = ((target + homes[d]) / 2 + direction * 0.02, 54, word, False)
        dmg_t = (d, f"-{dmg}", 10)
    elif k == 5:
        xs[a] = target + (homes[a] - target) / 3
        poses[a] = "dash"
        facing[a] = -direction
        xs[d] = homes[d] + direction * 0.03
        poses[d] = "hit"
        dmg_t = (d, f"-{dmg} HP", 20)
    elif k in (6, 7):
        xs[a] = target + (homes[a] - target) * (k - 4) / 3
        poses[a] = "dash"
        facing[a] = -direction
    return Beat(tuple(xs), tuple(lift), tuple(poses), tuple(facing), burst, dmg_t, tuple(hp))


# ---------------------------------------------------------------------------
# hype lines
# ---------------------------------------------------------------------------


def hype_lines(stats: WarStats) -> List[Tuple[str, RGB, bool]]:
    """(text, colour, secret). Shown one after another, a new one every 2 s."""
    fs = sorted(stats.fighters, key=lambda f: -f.week_cost)
    if fs[0].week_cost <= 0:
        return [("THE ARENA IS WAITING", GOLD, False), ("FIRST PROMPT WINS", PINK, False)]
    out: List[Tuple[str, RGB, bool]] = []
    out.append((f"{fs[0].name} LEADS BY {fmt_money(fs[0].week_cost - fs[1].week_cost)}", fs[0].color, False))
    out.append((f"{fmt_tokens(sum(f.week_tokens for f in fs))} TOKENS BURNED", GOLD, False))
    if stats.water > 0:
        out.append((f"~{stats.water:,.0f} L OF WATER COOLED THE GPUS", SECRET, True))
    if stats.models:
        nm, c, _, col = stats.models[0]
        out.append((f"MVP: {nm.upper()} · {fmt_money(c)}", col, False))
    if fs[2].week_cost < fs[0].week_cost * 0.2:
        out.append((f"{fs[2].name} NEEDS A COMEBACK", fs[2].color, False))
    out.append((f"BURN RATE {fmt_money(stats.total / 7)} A DAY", PINK, False))
    best_day = max(range(7), key=lambda i: sum(f.days[i] for f in fs if len(f.days) > i))
    out.append((f"BIGGEST DAY {fmt_money(sum(f.days[best_day] for f in fs if len(f.days) > best_day))}", CYAN, False))
    for f in fs:
        if f.output > 0:
            out.append((f"{f.name} WROTE {fmt_tokens(f.output)} TOKENS", f.color, False))
    replies = sum(f.replies for f in fs)
    if replies:
        out.append((f"{replies:,} REPLIES. NO SLEEP", VIOLET, False))
    for f in fs[1:]:
        if f.week_cost > 0:
            out.append((f"{f.name} LANDED {fmt_money(f.week_cost)}", f.color, False))
    return out


# ---------------------------------------------------------------------------
# renderer
# ---------------------------------------------------------------------------


class TokenWarRenderer:
    def __init__(self) -> None:
        self._from = 0.0
        self._to: Optional[float] = None
        self._t0 = 0.0

    def _geom(self, w: int, h: int) -> Dict[str, Any]:
        if w > h:
            return dict(land=True, header=(0, 0, w, 28), arena=(0, 30, w, 112), hero=(0, 144, 238, 58),
                        rows=(10, 206, 228, 90), chart=(250, 146, w - 262, 104), hype=(250, 256, w - 262, 58))
        return dict(land=False, header=(0, 0, w, 28), arena=(0, 30, w, 124), hero=(0, 156, w, 62),
                    rows=(12, 222, w - 24, 96), chart=(12, 322, w - 24, 96), hype=(12, 422, w - 24, 54))

    @staticmethod
    def content_key(stats: WarStats, now: datetime, t: float, size: Tuple[int, int]) -> Tuple[Any, ...]:
        return size, stats.version, stats.today, int(t * FPS)

    def _shown_total(self, total: float, t: float) -> float:
        """Count up like a jackpot meter whenever the total changes."""
        if self._to is None:
            self._from, self._to, self._t0 = total * 0.6, total, t  # first sight: roll up to it
        elif abs(total - self._to) > 1e-6:
            self._from, self._to, self._t0 = self._value(t), total, t
        return self._value(t)

    def _value(self, t: float) -> float:
        u = min(1.0, max(0.0, (t - self._t0) / 2.0))
        u = 1 - (1 - u) ** 3
        return self._from + ((self._to or 0.0) - self._from) * u

    def draw(self, canvas: Image.Image, stats: WarStats, now: datetime, t: float) -> List[FillHint]:
        w, h = canvas.size
        g = self._geom(w, h)
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=BG)
        hints: List[FillHint] = []
        frame = int(t * FPS)
        from scenes.mode_wheel import paste_logo

        # header
        tile = _gradient_text("TOKEN WARS", 15, GOLD_HI, PINK, 2.0)
        canvas.paste(tile, (12, 6), tile)
        rng_txt = (f"{stats.first.day} {stats.first.strftime('%b').upper()} – "
                   f"{stats.today.day} {stats.today.strftime('%b').upper()}")
        _spaced(d, (w - 12, 9), rng_txt, f_bold(11), DIM, spacing=1.2, anchor="ra")
        hints.append(((0, 0, w, 28), BG))

        self._arena(d, g["arena"], stats, frame)
        hints.append(self._hero(canvas, d, g["hero"], stats, t, frame))
        hints.append(self._rows(canvas, d, g["rows"], stats))
        hints.append(self._chart(d, g["chart"], stats, frame))
        hints.append(self._hype(d, g["hype"], stats, frame))
        return hints

    # ---- jackpot total ----

    def _hero(self, canvas, d, box: Rect, stats: WarStats, t: float, frame: int) -> FillHint:
        x, y, hw, hh = box
        cx = x + hw // 2
        hf = frame // HERO_FRAMES  # the number moves once a second
        value = self._shown_total(stats.total, hf * HERO_FRAMES / FPS)
        money = f"${value:,.2f}"
        c1, c2 = JACKPOT[hf % len(JACKPOT)]
        # the light frame; the number is centred inside it by its drawn pixels (not its font box)
        half = min(118, hw // 2 - 12)  # leave room for the corner sparkles in a narrow column
        bx0, bx1 = cx - half, cx + half
        by0, by1 = y + 2, y + hh - 18
        max_w, max_h = (bx1 - bx0) - 28, (by1 - by0) - 12
        size = 40
        while True:
            tile = _gradient_text(money, size, c1, c2, 0.5)
            ink = tile.getbbox() or (0, 0, tile.width, tile.height)
            if (ink[2] - ink[0] <= max_w and ink[3] - ink[1] <= max_h) or size <= 18:
                break
            size -= 2
        rng = random.Random(hf)
        dx, dy = rng.randint(-2, 2), rng.randint(-1, 1)  # the shake stays inside the frame
        px = (bx0 + bx1) // 2 - (ink[0] + ink[2]) // 2 + dx
        py = (by0 + by1) // 2 - (ink[1] + ink[3]) // 2 + dy
        canvas.paste(tile, (px, py), tile)
        _spaced(d, (cx, by1 + 5), "BURNED THIS WEEK · API-EQUAL", f_bold(9), DIM, spacing=1.6, anchor="ma")
        # chasing marquee lights around the number (every frame; tiny squares)
        bulbs = []
        for bx in range(bx0, bx1 + 1, 9):
            bulbs.append((bx, by0))
            bulbs.append((bx, by1))
        # (top and bottom rows only: a closed ring would make the link resend the whole box every frame)
        for i, (bx, by) in enumerate(sorted(bulbs, key=lambda p: (p[1], p[0] if p[1] == by0 else -p[0]))):
            lit = (i + frame) % 3 == 0
            col = JACKPOT[(i // 3 + frame) % len(JACKPOT)][0] if lit else BULB_DIM
            d.rectangle((bx - 1, by - 1, bx + 1, by + 1), fill=col)
        # sparkles on the corners, swelling in turn
        for j, (sx, sy) in enumerate(((bx0 - 6, by0 + 4), (bx1 + 6, by0 + 4), (bx0 - 6, by1 - 4), (bx1 + 6, by1 - 4))):
            ph = (math.sin(hf * 1.7 + j * 1.6) + 1) / 2  # with the number, so they share its repaint
            _sparkle(d, sx, sy, 2 + 4 * ph, _lerp(GOLD, GOLD_HI, ph))
        return (bx0 + 3, by0 + 3, bx1 - bx0 - 5, by1 - by0 - 5), BG

    # ---- per app rows ----

    def _rows(self, canvas, d, box: Rect, stats: WarStats) -> FillHint:
        from scenes.mode_wheel import paste_logo

        x, y, rw, rh = box
        leader = stats.leader
        top = max((f.week_cost for f in stats.fighters), default=0.0) or 1.0
        row_h = rh // 3
        for i, f in enumerate(sorted(stats.fighters, key=lambda f: -f.week_cost)):
            ry = y + i * row_h
            cy = ry + row_h // 2
            paste_logo(canvas, f.key, x + 10, cy, 20, f.color, BG)
            _spaced(d, (x + 26, cy - 9), f.name, f_black(13), f.color, spacing=1.2)
            if f is leader:
                _crown(d, x + 26 + _spaced_w(d, f.name, f_black(13), 1.2) + 10, cy - 7)
            val = fmt_money(f.week_cost) if f.ready else "…"
            _spaced(d, (x + rw, cy - 9), val, f_black(13), TEXT, spacing=0.6, anchor="ra")
            bx0 = x + 104
            bx1 = x + rw - 70
            d.rounded_rectangle((bx0, cy - 3, bx1, cy + 3), radius=3, fill=LINE)
            if f.week_cost > 0:
                d.rounded_rectangle((bx0, cy - 3, bx0 + max(6, int((bx1 - bx0) * f.week_cost / top)), cy + 3),
                                    radius=3, fill=f.color)
            _spaced(d, (x + 26, cy + 6), fmt_tokens(f.week_tokens) + " TOK", f_bold(9), DIM, spacing=0.8)
        return (x, y, rw, rh), BG

    # ---- chart: 7 days <-> top models ----

    def _chart(self, d, box: Rect, stats: WarStats, frame: int) -> FillHint:
        x, y, cw, ch = box
        show_models = bool(stats.models) and (frame // CHART_FRAMES) % 2 == 1
        if show_models:
            _spaced(d, (x, y), "TOP MODELS THIS WEEK", f_bold(10), DIM, spacing=1.6)
            rows = stats.models[:4]
            peak = max(m[1] for m in rows) or 1.0
            rh = (ch - 16) // max(1, len(rows))
            name_w = 96
            for i, (nm, cost, toks, col) in enumerate(rows):
                ry = y + 16 + i * rh
                cy = ry + rh // 2
                _spaced(d, (x, cy - 7), _ellipsize(d, nm.upper(), f_bold(11), name_w - 4), f_bold(11), col, spacing=0.6)
                bx0, bx1 = x + name_w, x + cw - 62
                d.rectangle((bx0, cy - 4, bx0 + max(4, int((bx1 - bx0) * cost / peak)), cy + 4), fill=col)
                _spaced(d, (x + cw, cy - 7), fmt_money(cost), f_bold(11), TEXT, spacing=0.4, anchor="ra")
            return (x, y, cw, ch), BG
        _spaced(d, (x, y), "LAST 7 DAYS", f_bold(10), DIM, spacing=1.6)
        base = y + ch - 14
        top_y = y + 16
        totals = [sum(f.days[i] for f in stats.fighters if len(f.days) > i) for i in range(7)]
        peak = max(totals) or 1.0
        col_w = cw / 7
        for i in range(7):
            x0 = int(x + i * col_w + 4)
            x1 = int(x + (i + 1) * col_w - 5)
            yy = base
            for f in stats.fighters:
                v = f.days[i] if len(f.days) > i else 0.0
                hgt = int((base - top_y - 10) * v / peak)
                if hgt > 0:
                    d.rectangle((x0, yy - hgt, x1, yy), fill=f.color)
                    yy -= hgt
            if totals[i] <= 0:
                d.rectangle((x0, base - 1, x1, base), fill=LINE)
            dd = date.fromordinal(stats.today.toordinal() - 6 + i)
            d.text(((x0 + x1) // 2, base + 3), dd.strftime("%a")[:2].upper(), font=f_bold(9),
                   fill=TEXT if i == 6 else DIM, anchor="ma")
            if totals[i] > 0 and (x1 - x0) >= 24:
                d.text(((x0 + x1) // 2, yy - 2), f"{totals[i]:.0f}", font=f_bold(9), fill=MID, anchor="mb")
        return (x, y, cw, ch), BG

    # ---- hype line (fast) ----

    def _hype(self, d, box: Rect, stats: WarStats, frame: int) -> FillHint:
        x, y, hw, hh = box
        lines = hype_lines(stats)
        text, col, secret = lines[(frame // HYPE_FRAMES) % len(lines)]
        for i in range(hw - 20):
            d.point((x + 10 + i, y + 2), fill=_lerp(GOLD, PINK, i / max(1, hw - 21)))
        inner_x, inner_w = x, hw
        if secret:  # a red "top secret" stamp next to the line
            tag = "TOP SECRET"
            tw = _spaced_w(d, tag, f_black(9), 1.2) + 10
            ty = y + hh // 2 - 8
            d.rectangle((x + 4, ty, x + 4 + tw, ty + 15), outline=SECRET, width=2)
            _spaced(d, (x + 9, ty + 3), tag, f_black(9), SECRET, spacing=1.2)
            inner_x, inner_w = x + tw + 10, hw - tw - 10
        fnt = f_black(15)
        parts = [text]
        if _spaced_w(d, text, fnt, 1.1) > inner_w - 12:
            fnt = f_black(13)
            if _spaced_w(d, text, fnt, 1.0) > inner_w - 12:
                words = text.split()
                half = (len(words) + 1) // 2
                parts = [" ".join(words[:half]), " ".join(words[half:])]
        ly = y + 6 + (hh - 6) // 2 - (len(parts) * 17) // 2
        for ln in parts:
            _spaced(d, (inner_x + inner_w // 2, ly), _ellipsize(d, ln, fnt, inner_w - 8), fnt, col, spacing=1.0,
                    anchor="ma")
            ly += 17
        return (x, y + 5, hw, hh - 5), BG

    # ---- arena ----

    def _arena(self, d: ImageDraw.ImageDraw, box: Rect, stats: WarStats, frame: int) -> None:
        x, y, w, h = box
        floor = y + h - 14
        d.rectangle((x, floor, x + w - 1, floor + 1), fill=FLOOR)
        for i in range(0, w, 24):
            d.rectangle((x + i + 6, floor + 6, x + i + 14, floor + 6), fill=FLOOR)
        b = beat_at(stats, frame)
        leader = stats.leader
        if b.podium is not None:
            _spaced(d, (x + 8, y + 5), "WEEKLY PODIUM", f_bold(9), GOLD, spacing=1.4)
            for place, i in enumerate(b.podium):
                bx = int(x + w * PODIUM_X[place])
                bh = PODIUM_H[place]
                col = _lerp(stats.fighters[i].color, BG, 0.55)
                d.rectangle((bx - 30, floor - bh, bx + 30, floor - 1), fill=col)
                if bh >= 12:
                    d.text((bx, floor - bh // 2), str(place + 1), font=f_black(11 if bh < 20 else 14),
                           fill=TEXT, anchor="mm")
            # confetti over the winner (slot-machine payout vibes, a handful of pixels)
            if b.podium_step >= 2:
                rng = random.Random(7)
                wx = x + w * PODIUM_X[0]
                for c in range(18):
                    cx0 = wx + rng.randint(-70, 70)
                    fall = (b.podium_step * 9 + rng.randint(0, 60)) % 80
                    col = JACKPOT[c % len(JACKPOT)][c % 2]
                    d.rectangle((cx0, y + 12 + fall, cx0 + 2, y + 14 + fall), fill=col)
        else:
            r_in_match = (frame % CYCLE) // ROUND
            _spaced(d, (x + 8, y + 5), f"ROUND {min(MATCH, r_in_match + 1)}/{MATCH}", f_bold(9), DIM, spacing=1.4)
        order = sorted(range(3), key=lambda i: b.poses[i] in ("attack", "cheer"))  # attackers on top
        for i in order:
            f = stats.fighters[i]
            fx = int(x + w * b.xs[i])
            fy = floor - b.lift[i]
            sx, sy = _draw_sprite(d, f, b.poses[i], frame, fx, fy, b.facing[i])
            top = sy - (3 * SCALE if b.poses[i] == "cheer" else 0)
            if b.hp is not None:
                hp = b.hp[i]
                bw = 36
                hx, hy = fx - bw // 2, top - 8
                d.rectangle((hx, hy, hx + bw - 1, hy + 3), fill=FLOOR)
                d.rectangle((hx, hy, hx + max(1, int((bw - 1) * hp / 100)), hy + 3), fill=f.color if hp > 30 else HP_LOW)
                if leader is not None and f is leader:
                    _crown(d, fx, hy - 9)
            elif leader is not None and f is leader:
                _crown(d, fx, top - 12, 3)
        if b.burst is not None:
            bx, by, word, big = b.burst
            bxp = min(max(x + w * bx, x + 54), x + w - 54)  # room for a grown burst
            _burst(d, bxp, floor - by, 38 if big else 27, word, frame // ROUND)
        if b.dmg is not None:
            i, txt, rise = b.dmg
            fx = int(x + w * b.xs[i])
            d.text((min(fx + 18, x + w - 26), floor - 58 - rise), txt, font=f_black(13), fill=HP_LOW, anchor="mm")
        for f in stats.fighters if b.podium is None else ():
            d.text((x + w * f.home, floor + 3), f.name, font=f_bold(9), fill=_lerp(f.color, ARENA, 0.35), anchor="ma")
