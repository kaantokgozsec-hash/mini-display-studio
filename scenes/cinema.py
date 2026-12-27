"""Mini-movie player for the 3.5" display: animated illustrations + typewriter captions.

Rendering model: each frame redraws the scene (illustration at 2x, smoothed down) onto the canvas;
the dirty-rect renderer then sends only what moved (flame, falling drop, typed letters...), so a
story plays at ~8 fps over the 256 KB/s USB link. Nothing strobes; motion is slow and calm.
"""

from __future__ import annotations

import math
import random
import textwrap
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from scenes.planner_screen import Theme, _ellipsize, _font, _spaced, _wrap, f_black, f_bold, f_num, f_semi
from scenes.stories import STORIES, Scene, Story

RGB = Tuple[int, int, int]
SS = 2  # supersampling factor for illustrations


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    t = max(0.0, min(1.0, t))
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


@lru_cache(maxsize=32)
def _gradient(W: int, H: int, top: RGB, bottom: RGB) -> Image.Image:
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        d.line((0, y, W, y), fill=_mix(top, bottom, y / max(1, H - 1)))
    return img


@lru_cache(maxsize=16)
def _stars(seed: str, W: int, H: int, n: int) -> List[Tuple[int, int, int, float]]:
    rng = random.Random(seed)
    return [(rng.randrange(W), rng.randrange(int(H * 0.75)), rng.choice((2, 2, 3, 4)), rng.random() * 6.28) for _ in range(n)]


def _draw_stars(d, W, H, t, seed="sky", n=50, col=(230, 232, 255)):
    for x, y, r, ph in _stars(seed, W, H, n):
        k = 0.65 + 0.35 * math.sin(t * 0.7 + ph)  # slow, gentle shimmer (no blinking)
        c = _mix((20, 22, 40), col, k)
        d.ellipse((x - r, y - r, x + r, y + r), fill=c)


def _figure(d, x, y, s, col, step=0.0, staff=False):
    """Simple bold human silhouette at (x, y) = feet center; s = height."""
    hr = s * 0.11
    d.ellipse((x - hr, y - s, x + hr, y - s + 2 * hr), fill=col)
    d.line((x, y - s + 2 * hr, x, y - s * 0.42), fill=col, width=int(s * 0.09))
    sw = math.sin(step) * s * 0.16
    d.line((x, y - s * 0.42, x - sw, y), fill=col, width=int(s * 0.08))
    d.line((x, y - s * 0.42, x + sw, y), fill=col, width=int(s * 0.08))
    d.line((x, y - s * 0.72, x + sw * 0.8, y - s * 0.45), fill=col, width=int(s * 0.07))
    d.line((x, y - s * 0.72, x - sw * 0.8, y - s * 0.45), fill=col, width=int(s * 0.07))
    if staff:
        d.line((x + s * 0.22, y - s * 0.85, x + s * 0.22, y), fill=(150, 120, 90), width=int(s * 0.05))


# --------------------------------------------------------------------------------------
# Illustrations: art(d, W, H, t, th, param) drawing on a 2x image
# --------------------------------------------------------------------------------------


def art_stars(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (6, 8, 22), (20, 24, 52)))
    _draw_stars(d, W, H, t, "stars", 70)
    mx, my, r = W * 0.78, H * 0.22, H * 0.1
    d.ellipse((mx - r, my - r, mx + r, my + r), fill=(236, 232, 210))
    d.ellipse((mx - r + r * 0.45, my - r - r * 0.1, mx + r + r * 0.45, my + r - r * 0.1), fill=(14, 16, 38))
    pts = [(W * 0.12, H * 0.55), (W * 0.24, H * 0.42), (W * 0.36, H * 0.5), (W * 0.48, H * 0.36), (W * 0.58, H * 0.48)]
    k = min(len(pts) - 1, t * 0.8)
    for i in range(int(k)):
        d.line((*pts[i], *pts[i + 1]), fill=(120, 140, 220), width=3)
    if int(k) < len(pts) - 1:
        a, b = pts[int(k)], pts[int(k) + 1]
        f = k - int(k)
        d.line((*a, a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f), fill=(120, 140, 220), width=3)
    for x, y in pts:
        d.ellipse((x - 6, y - 6, x + 6, y + 6), fill=(255, 250, 220))
    d.rectangle((0, H * 0.86, W, H), fill=(8, 8, 14))


def art_candle(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (8, 6, 6), (22, 14, 10)))
    cx, top = W * 0.5, H * 0.46
    for i, r in enumerate(range(int(H * 0.42), int(H * 0.08), -int(H * 0.04))):
        c = _mix((22, 14, 10), (120, 70, 26), (i + 1) / 10.0 * (0.9 + 0.1 * math.sin(t * 1.3)))
        d.ellipse((cx - r, top - r, cx + r, top + r), fill=c)
    d.rectangle((0, H * 0.8, W, H), fill=(46, 30, 20))
    d.rectangle((cx - W * 0.05, top + H * 0.06, cx + W * 0.05, H * 0.8), fill=(236, 226, 204))
    d.line((cx, top + H * 0.06, cx, top + H * 0.02), fill=(40, 30, 24), width=4)
    sway = math.sin(t * 2.1) * 6 + math.sin(t * 4.7) * 2
    fl = [(cx + sway, top - H * 0.16), (cx + W * 0.03, top - H * 0.04), (cx, top + H * 0.035), (cx - W * 0.03, top - H * 0.04)]
    d.polygon(fl, fill=(255, 170, 60))
    inner = [(cx + sway * 0.7, top - H * 0.09), (cx + W * 0.015, top - H * 0.02), (cx, top + H * 0.02), (cx - W * 0.015, top - H * 0.02)]
    d.polygon(inner, fill=(255, 240, 190))
    d.rectangle((W * 0.14, H * 0.74, W * 0.34, H * 0.8), fill=(214, 196, 150))


def art_tent(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (6, 8, 20), (18, 20, 40)))
    _draw_stars(d, W, H, t, "tent", 45)
    d.rectangle((0, H * 0.78, W, H), fill=(22, 20, 18))
    for x in (0.12, 0.86, 0.95):
        k = 0.8 + 0.2 * math.sin(t * 1.5 + x * 9)
        d.ellipse((W * x - 6, H * 0.8 - 6, W * x + 6, H * 0.8 + 6), fill=_mix((60, 30, 10), (255, 150, 60), k))
    a, b, c = (W * 0.5, H * 0.3), (W * 0.2, H * 0.8), (W * 0.8, H * 0.8)
    d.polygon([a, b, c], fill=(92, 66, 48))
    k = 0.85 + 0.15 * math.sin(t * 1.2)
    d.polygon([(W * 0.5, H * 0.5), (W * 0.42, H * 0.8), (W * 0.58, H * 0.8)], fill=_mix((120, 70, 20), (255, 196, 100), k))
    d.line((W * 0.5, H * 0.3, W * 0.5, H * 0.12), fill=(140, 110, 80), width=5)
    wave = [(W * 0.5, H * 0.12 + i * 2 + math.sin(t * 3 + i * 0.6) * 4) for i in range(0)]
    fx = [(W * 0.5 + i * 8, H * 0.12 + math.sin(t * 2.6 + i * 0.7) * 5) for i in range(8)]
    d.polygon(fx + [(fx[-1][0], fx[-1][1] + 26), (W * 0.5, H * 0.12 + 26)], fill=(170, 40, 40))


def art_scroll(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (16, 12, 10), (28, 20, 14)))
    x0, x1, y0, y1 = W * 0.12, W * 0.88, H * 0.12, H * 0.88
    d.rectangle((x0, y0, x1, y1), fill=(226, 206, 166))
    for yy in (y0, y1):
        d.rounded_rectangle((x0 - 12, yy - 14, x1 + 12, yy + 14), radius=14, fill=(176, 150, 110))
    lines = 6
    written = t * 2.2
    for i in range(lines):
        frac = max(0.0, min(1.0, written - i))
        if frac <= 0:
            break
        ly = y0 + 34 + i * ((y1 - y0 - 60) / lines)
        lx1 = x0 + 24 + (x1 - x0 - 48) * frac * (0.75 if i == lines - 1 else 1.0)
        d.line((x0 + 24, ly, lx1, ly), fill=(80, 58, 40), width=6)
        if frac < 1 or i == lines - 1:
            qx, qy = lx1, ly
            d.polygon([(qx, qy), (qx + 40, qy - 70), (qx + 52, qy - 64), (qx + 8, qy + 2)], fill=(245, 245, 240))
            d.line((qx, qy, qx + 46, qy - 68), fill=(170, 170, 170), width=2)


def art_chains(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (10, 8, 12), (24, 18, 22)))
    cx, cy = W * 0.5, H * 0.5
    for i in range(14):
        ang = i / 14 * math.tau + t * 0.05
        d.polygon([(cx, cy), (cx + math.cos(ang) * W, cy + math.sin(ang) * W),
                   (cx + math.cos(ang + 0.08) * W, cy + math.sin(ang + 0.08) * W)], fill=(40, 32, 22))
    gap = min(W * 0.18, 20 + t * 10)
    col = (170, 172, 180)
    for side in (-1, 1):
        x = cx + side * gap
        k = 0
        while 0 <= x <= W and k < 8:
            vertical = k % 2 == 1
            rw, rh = (26, 44) if vertical else (54, 30)
            d.ellipse((x - rw, cy - rh, x + rw, cy + rh), outline=col, width=9)
            x += side * 66
            k += 1


def art_hourglass(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (10, 9, 12), (24, 20, 26)))
    cx = W * 0.5
    top, bot, half = H * 0.12, H * 0.88, W * 0.2
    wood = (120, 84, 52)
    d.rectangle((cx - half - 16, top - 12, cx + half + 16, top + 6), fill=wood)
    d.rectangle((cx - half - 16, bot - 6, cx + half + 16, bot + 12), fill=wood)
    mid = H * 0.5
    glass = (150, 170, 190)
    d.line((cx - half, top + 6, cx - 8, mid, cx - half, bot - 6), fill=glass, width=5)
    d.line((cx + half, top + 6, cx + 8, mid, cx + half, bot - 6), fill=glass, width=5)
    ph = min(1.0, t / 9.0)
    sand = th.h_morning
    k = 1 - ph
    ty = mid - (mid - top - 10) * k
    w_at = lambda y: half * (mid - y) / (mid - top)  # noqa: E731
    d.polygon([(cx - w_at(ty) + 6, ty), (cx + w_at(ty) - 6, ty), (cx, mid - 4)], fill=sand)
    hb = (bot - mid - 10) * ph
    by = bot - 8 - hb
    d.polygon([(cx - half + 8, bot - 8), (cx + half - 8, bot - 8), (cx + half * 0.5 * ph, by), (cx - half * 0.5 * ph, by)], fill=th.h_evening)
    if ph < 1:
        for i in range(6):
            yy = mid + ((t * 160 + i * 34) % (bot - mid - 16))
            if yy < by:
                d.ellipse((cx - 3, yy - 3, cx + 3, yy + 3), fill=sand)


def art_sunrise(img, d, W, H, t, th, p):
    k = min(1.0, t / 8.0)
    img.paste(_gradient(W, H, _mix((10, 12, 34), (60, 90, 160), k), _mix((60, 30, 40), (255, 170, 100), k)))
    sy = H * 0.78 - k * H * 0.32
    r = H * 0.13
    for i in range(8):
        ang = i / 8 * math.tau + t * 0.15
        d.line((W * 0.5 + math.cos(ang) * r * 1.3, sy + math.sin(ang) * r * 1.3,
                W * 0.5 + math.cos(ang) * r * 1.9, sy + math.sin(ang) * r * 1.9), fill=(255, 220, 150), width=6)
    d.ellipse((W * 0.5 - r, sy - r, W * 0.5 + r, sy + r), fill=(255, 214, 130))
    d.polygon([(0, H), (0, H * 0.7), (W * 0.2, H * 0.56), (W * 0.42, H * 0.74), (W * 0.62, H * 0.6), (W * 0.82, H * 0.72), (W, H * 0.62), (W, H)], fill=(40, 30, 50))
    d.polygon([(0, H), (0, H * 0.84), (W * 0.3, H * 0.76), (W * 0.55, H * 0.86), (W * 0.8, H * 0.78), (W, H * 0.86), (W, H)], fill=(20, 16, 28))


def art_drop(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (8, 10, 14), (18, 22, 30)))
    depth = float(p or 0.4)
    sx0, sx1, sy0 = W * 0.2, W * 0.8, H * 0.7
    d.rounded_rectangle((sx0, sy0, sx1, H * 0.98), radius=18, fill=(104, 108, 120))
    hd = 8 + depth * H * 0.16
    d.ellipse((W * 0.5 - W * 0.12, sy0 - hd * 0.5, W * 0.5 + W * 0.12, sy0 + hd), fill=(40, 46, 60))
    d.rectangle((W * 0.47, 0, W * 0.53, H * 0.06), fill=(70, 74, 86))
    period = 1.6
    ph = (t % period) / period
    if ph < 0.75:
        f = ph / 0.75
        y = H * 0.06 + (sy0 - H * 0.06) * f * f
        d.ellipse((W * 0.5 - 9, y - 14, W * 0.5 + 9, y + 10), fill=(120, 190, 255))
    else:
        f = (ph - 0.75) / 0.25
        rr = 14 + f * 40
        d.arc((W * 0.5 - rr, sy0 - rr * 0.4, W * 0.5 + rr, sy0 + rr * 0.4), 190, 350, fill=(120, 190, 255), width=4)


def art_village(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (14, 18, 34), (60, 70, 96)))
    _draw_stars(d, W, H, t, "village", 25)
    d.polygon([(0, H * 0.62), (W * 0.22, H * 0.3), (W * 0.42, H * 0.56), (W * 0.62, H * 0.24), (W * 0.86, H * 0.5), (W, H * 0.4), (W, H), (0, H)], fill=(52, 58, 76))
    d.polygon([(W * 0.62, H * 0.24), (W * 0.56, H * 0.33), (W * 0.68, H * 0.33)], fill=(220, 226, 236))
    d.polygon([(0, H * 0.78), (W * 0.3, H * 0.66), (W * 0.6, H * 0.74), (W, H * 0.64), (W, H), (0, H)], fill=(30, 36, 34))
    for i, (hx, hy) in enumerate(((0.18, 0.74), (0.3, 0.71), (0.42, 0.73), (0.72, 0.7))):
        x, y = W * hx, H * hy
        d.rectangle((x - 22, y - 26, x + 22, y + 10), fill=(120, 96, 70))
        d.polygon([(x - 28, y - 26), (x, y - 50), (x + 28, y - 26)], fill=(80, 50, 40))
        d.rectangle((x - 7, y - 16, x + 7, y - 2), fill=(255, 200, 110))
    path = [(W * 0.5, H), (W * 0.56, H * 0.86), (W * 0.62, H * 0.78), (W * 0.7, H * 0.72)]
    d.line(path, fill=(110, 100, 80), width=10)
    f = (t * 0.06) % 1.0
    seg = min(len(path) - 2, int(f * (len(path) - 1)))
    lf = f * (len(path) - 1) - seg
    (ax, ay), (bx, by) = path[seg], path[seg + 1]
    _figure(d, ax + (bx - ax) * lf, ay + (by - ay) * lf, 46, (240, 236, 226), t * 6, staff=True)


def art_prison(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (22, 22, 26), (34, 34, 40)))
    for row in range(10):
        y = row * H / 10
        off = 0 if row % 2 else W / 12
        for col in range(-1, 7):
            x = off + col * W / 6
            d.rectangle((x + 3, y + 3, x + W / 6 - 3, y + H / 10 - 3), outline=(44, 44, 52), width=3)
    wx0, wy0, wx1, wy1 = W * 0.36, H * 0.12, W * 0.64, H * 0.36
    d.rectangle((wx0, wy0, wx1, wy1), fill=(180, 196, 236))
    for i in range(1, 5):
        x = wx0 + (wx1 - wx0) * i / 5
        d.line((x, wy0, x, wy1), fill=(40, 40, 46), width=8)
    sway = math.sin(t * 0.25) * W * 0.06
    d.polygon([(wx0, wy1), (wx1, wy1), (wx1 + W * 0.12 + sway, H), (wx0 - W * 0.02 + sway, H)], fill=(52, 56, 70))
    n = min(30, int(t * 2.4))
    for i in range(n):
        g, k = divmod(i, 5)
        x = W * 0.08 + g * 34
        if k < 4:
            d.line((x + k * 7, H * 0.6, x + k * 7, H * 0.72), fill=(200, 200, 190), width=4)
        else:
            d.line((x - 4, H * 0.7, x + 28, H * 0.62), fill=(200, 200, 190), width=4)


def art_parachute(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (90, 130, 190), (230, 190, 160)))
    for i, (cx, cy) in enumerate(((0.2, 0.3), (0.75, 0.2), (0.5, 0.75))):
        x = (W * cx + t * 12 * (1 + i * 0.3)) % (W + 160) - 80
        d.ellipse((x - 70, H * cy - 22, x + 70, H * cy + 22), fill=(240, 240, 246))
    px = W * 0.5 + math.sin(t * 0.9) * 22
    py = H * 0.22 + t * 6
    r = W * 0.18
    d.pieslice((px - r, py - r * 0.8, px + r, py + r * 0.8), 180, 360, fill=(236, 236, 240))
    for i in range(3):
        a0 = 180 + i * 60
        d.pieslice((px - r, py - r * 0.8, px + r, py + r * 0.8), a0, a0 + 30, fill=(220, 70, 60))
    fy = py + r * 1.1
    for dx in (-r, -r * 0.4, r * 0.4, r):
        d.line((px + dx, py, px, fy - 34), fill=(60, 60, 70), width=2)
    _figure(d, px, fy + 10, 44, (40, 40, 50))


def art_board(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (26, 20, 14), (34, 26, 18)))
    d.rectangle((W * 0.06, H * 0.08, W * 0.94, H * 0.86), fill=(110, 78, 46))
    d.rectangle((W * 0.08, H * 0.11, W * 0.92, H * 0.83), fill=(24, 52, 40))
    txt = p or ""
    n = int(max(0.0, t - 0.4) * 10)
    shown = txt[:n]
    if shown:
        size = 46 * SS // 2
        font = _font("segoepr.ttf", size) if _font("segoepr.ttf", size) else f_bold(size)
        while d.textlength(txt, font=font) > W * 0.8 and size > 20:
            size -= 4
            font = _font("segoepr.ttf", size)
        d.text((W * 0.12, H * 0.47), shown, font=font, fill=(236, 240, 232), anchor="lm")
    d.rectangle((W * 0.7, H * 0.84, W * 0.78, H * 0.87), fill=(240, 240, 236))


def art_terminal(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (14, 14, 18), (24, 24, 30)))
    d.rounded_rectangle((W * 0.06, H * 0.06, W * 0.94, H * 0.84), radius=18, fill=(50, 52, 60))
    d.rectangle((W * 0.1, H * 0.12, W * 0.9, H * 0.78), fill=(6, 12, 8))
    d.polygon([(W * 0.4, H * 0.84), (W * 0.6, H * 0.84), (W * 0.66, H * 0.95), (W * 0.34, H * 0.95)], fill=(44, 46, 54))
    lines = (p or "$").split("|")
    font = _font("CascadiaMono.ttf", 15 * SS)
    budget = int(max(0.0, t - 0.3) * 22)
    y = H * 0.17
    part = ""
    for ln in lines:
        if budget <= 0:
            break
        part = ln[:budget]
        budget -= len(ln)
        d.text((W * 0.13, y), part, font=font, fill=(90, 255, 150))
        y += 15 * SS * 1.5
    cur_x = W * 0.13 + d.textlength(part, font=font) + 4
    cur_y = max(H * 0.17, y - 15 * SS * 1.5)
    d.rectangle((cur_x, cur_y + 4, cur_x + 14, cur_y + 15 * SS + 4), fill=(90, 255, 150))  # steady cursor


def art_lens(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (4, 4, 6), (8, 8, 12)))
    d.rectangle((0, 0, W * 0.28, H), fill=(120, 180, 240))
    d.ellipse((W * 0.04, H * 0.06, W * 0.12, H * 0.14), fill=(255, 230, 140))
    d.rectangle((W * 0.12, H * 0.5, W * 0.15, H * 0.84), fill=(110, 76, 50))
    d.ellipse((W * 0.04, H * 0.24, W * 0.23, H * 0.54), fill=(70, 160, 80))
    d.rectangle((0, H * 0.84, W * 0.28, H), fill=(60, 120, 50))
    d.rectangle((W * 0.28, 0, W * 0.32, H), fill=(40, 40, 46))
    hy = H * 0.5
    d.rectangle((W * 0.28, hy - 6, W * 0.32, hy + 6), fill=(4, 4, 6))
    k = min(1.0, t / 4.0)
    ray = _mix((4, 4, 6), (255, 236, 160), 0.55 * k)
    for (sx, sy), (ex, ey) in (((W * 0.14, H * 0.26), (W * 0.94, H * 0.82)), ((W * 0.14, H * 0.84), (W * 0.94, H * 0.16))):
        d.line((sx, sy, W * 0.3, hy), fill=ray, width=3)
        d.line((W * 0.3, hy, ex, ey), fill=ray, width=3)
    tree = _mix((4, 4, 6), (70, 160, 80), k)
    trunk = _mix((4, 4, 6), (110, 76, 50), k)
    d.rectangle((W * 0.9, H * 0.16, W * 0.93, H * 0.48), fill=trunk)
    d.ellipse((W * 0.82, H * 0.44, W * 0.99, H * 0.82), fill=tree)


def art_coil(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (12, 12, 16), (22, 22, 30)))
    for i in range(9):
        x = W * 0.46 + i * 22
        d.ellipse((x - 14, H * 0.38, x + 14, H * 0.68), outline=(214, 140, 70), width=6)
    mx = W * 0.2 + math.sin(t * 1.6) * W * 0.1
    d.rectangle((mx - 70, H * 0.47, mx, H * 0.59), fill=(220, 60, 60))
    d.rectangle((mx, H * 0.47, mx + 70, H * 0.59), fill=(70, 110, 220))
    gx, gy, gr = W * 0.24, H * 0.24, H * 0.13
    d.ellipse((gx - gr, gy - gr, gx + gr, gy + gr), fill=(236, 230, 214), outline=(90, 90, 100), width=5)
    ang = -math.pi / 2 + math.cos(t * 1.6) * 0.9
    d.line((gx, gy, gx + math.cos(ang) * gr * 0.85, gy + math.sin(ang) * gr * 0.85), fill=(200, 40, 40), width=5)
    d.line((gx + gr, gy, W * 0.46, H * 0.4), fill=(214, 140, 70), width=4)
    d.line((gx + gr * 0.7, gy + gr * 0.7, W * 0.84, H * 0.68), fill=(214, 140, 70), width=4)


def art_apple(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (20, 24, 50), (70, 70, 96)))
    _draw_stars(d, W, H, t, "apple", 20)
    d.ellipse((W * 0.78, H * 0.08, W * 0.9, H * 0.26), fill=(236, 232, 210))
    d.rectangle((0, H * 0.86, W, H), fill=(34, 60, 34))
    d.rectangle((W * 0.3, H * 0.4, W * 0.36, H * 0.86), fill=(90, 62, 42))
    for (x, y, r) in ((0.33, 0.3, 0.17), (0.2, 0.38, 0.12), (0.46, 0.38, 0.12)):
        d.ellipse((W * x - W * r, H * y - W * r * 0.8, W * x + W * r, H * y + W * r * 0.8), fill=(46, 110, 52))
    period = 3.2
    ph = (t % period) / period
    y0, y1 = H * 0.42, H * 0.84
    y = y0 + (y1 - y0) * min(1.0, (ph / 0.55) ** 2)
    d.ellipse((W * 0.5 - 12, y - 12, W * 0.5 + 12, y + 12), fill=(220, 50, 50))
    _figure(d, W * 0.62, H * 0.86, 90, (30, 30, 40), step=0.5)


def art_runner(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (80, 120, 180), (170, 190, 220)))
    d.rectangle((0, H * 0.62, W, H), fill=(180, 70, 50))
    off = (t * 220) % 120
    for i in range(-1, 8):
        x = i * 120 - off
        d.line((x, H * 0.62, x - 60, H), fill=(240, 220, 210), width=5)
    for y in (0.72, 0.84):
        d.line((0, H * y, W, H * y), fill=(240, 220, 210), width=4)
    cx, base = W * 0.5, H * 0.78
    s = H * 0.5
    a = math.sin(t * 9) * 0.7
    col = (20, 20, 26)
    hip = (cx, base - s * 0.45)
    d.ellipse((cx - s * 0.08 + 10, base - s * 1.02, cx + s * 0.08 + 10, base - s * 0.86), fill=col)
    d.line((cx + 10, base - s * 0.86, *hip), fill=col, width=12)
    for sgn in (1, -1):
        kx = hip[0] + math.sin(a * sgn) * s * 0.22
        ky = hip[1] + s * 0.22
        d.line((*hip, kx, ky), fill=col, width=11)
        d.line((kx, ky, kx - s * 0.12 + math.sin(a * sgn) * s * 0.1, base), fill=col, width=10)
        shoulder = (cx + 8, base - s * 0.78)
        d.line((*shoulder, shoulder[0] - math.sin(a * sgn) * s * 0.22, shoulder[1] + s * 0.2), fill=col, width=9)


def art_letter(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (10, 24, 44), (18, 40, 70)))
    for i in range(8):
        d.line((0, i * H / 7, W, i * H / 7), fill=(28, 52, 84), width=2)
        d.line((i * W / 7, 0, i * W / 7, H), fill=(28, 52, 84), width=2)
    a, b = (W * 0.8, H * 0.78), (W * 0.18, H * 0.22)
    for i in range(24):
        f = i / 24
        x = a[0] + (b[0] - a[0]) * f
        y = a[1] + (b[1] - a[1]) * f - math.sin(f * math.pi) * H * 0.2
        d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(120, 150, 200))
    for (x, y), name in ((a, "MADRAS"), (b, "CAMBRIDGE")):
        d.ellipse((x - 10, y - 10, x + 10, y + 10), fill=(255, 200, 90))
        d.text((x, y + 18), name, font=f_bold(13 * SS), fill=(220, 230, 250), anchor="ma")
    f = (t / 7.0) % 1.0
    x = a[0] + (b[0] - a[0]) * f
    y = a[1] + (b[1] - a[1]) * f - math.sin(f * math.pi) * H * 0.2
    d.polygon([(x - 26, y + 6), (x + 22, y - 14), (x - 6, y + 18)], fill=(250, 250, 250))
    d.polygon([(x - 6, y + 18), (x + 22, y - 14), (x - 2, y + 4)], fill=(200, 210, 220))


def art_eye(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (8, 8, 12), (16, 16, 24)))
    rng = random.Random(7)
    for i in range(14):
        x = rng.random() * W
        y = (rng.random() * H - t * 18 * (0.5 + rng.random())) % H
        d.text((x, y), rng.choice("0123456789πΣ∫e"), font=f_bold(22 * SS // 2 + 8), fill=(70, 80, 110))
    cx, cy = W * 0.5, H * 0.5
    ew, eh = W * 0.3, H * 0.2
    d.ellipse((cx - ew, cy - eh, cx + ew, cy + eh), fill=(236, 236, 240))
    d.ellipse((cx - eh * 0.8, cy - eh * 0.8, cx + eh * 0.8, cy + eh * 0.8), fill=(60, 110, 170))
    d.ellipse((cx - eh * 0.35, cy - eh * 0.35, cx + eh * 0.35, cy + eh * 0.35), fill=(10, 10, 14))
    close = min(0.88, t * 0.1)
    d.rectangle((cx - ew - 6, cy - eh - 6, cx + ew + 6, cy - eh + 2 * eh * close), fill=(16, 16, 24))
    d.line((cx - ew, cy - eh + 2 * eh * close, cx + ew, cy - eh + 2 * eh * close), fill=(140, 120, 110), width=6)


def _gear(d, cx, cy, r, teeth, ang, col):
    pts = []
    for i in range(teeth * 2):
        a = ang + i * math.pi / teeth
        rr = r if i % 2 == 0 else r * 0.82
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, fill=col)
    d.ellipse((cx - r * 0.25, cy - r * 0.25, cx + r * 0.25, cy + r * 0.25), fill=(20, 20, 24))


def art_gears(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (14, 14, 18), (26, 26, 34)))
    _gear(d, W * 0.36, H * 0.5, H * 0.3, 14, t * 0.5, (170, 160, 140))
    _gear(d, W * 0.36 + H * 0.52, H * 0.36, H * 0.22, 10, -t * 0.7 + 0.15, (200, 150, 70))
    _gear(d, W * 0.36 + H * 0.5, H * 0.78, H * 0.16, 8, -t * 0.95, (140, 150, 170))
    font = _font("CascadiaMono.ttf", 18 * SS)
    for i, ch in enumerate("ENIGMA"):
        d.text((W * 0.08 + i * 32, H * 0.06), ch if (int(t * 2) + i) % 6 else "?", font=font, fill=(110, 255, 160))


def art_earth(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (4, 6, 16), (10, 12, 28)))
    _draw_stars(d, W, H, t, "earth", 40)
    cx, cy, r = W * 0.5, H * 1.25, H * 0.95
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(40, 90, 170))
    for k in range(6):
        ph = (t * 0.08 + k / 6) % 1.0
        ew = abs(math.cos(ph * math.pi)) * r
        d.ellipse((cx - ew, cy - r, cx + ew, cy + r), outline=(80, 140, 210), width=3)
    mx, my = W * 0.5, cy - r
    d.polygon([(mx - 60, my + 4), (mx, my - 70), (mx + 60, my + 4)], fill=(90, 80, 70))
    _figure(d, mx, my - 70, 30, (240, 236, 226))
    d.line((mx, my - 84, W * 0.96, my - 20), fill=(255, 220, 120), width=3)
    d.line((mx, my - 84, W * 0.04, my - 20), fill=(255, 220, 120), width=3)


def art_laurel(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (12, 10, 8), (26, 22, 14)))
    cx, cy, r = W * 0.5, H * 0.52, H * 0.36
    gold = (220, 184, 90)
    n = 11
    shine = int(t * 3) % (2 * n)
    for side in (-1, 1):
        for i in range(n):
            a = math.pi / 2 + side * (0.35 + i * 0.22)
            x, y = cx + math.cos(a) * r, cy + math.sin(a) * r
            col = (255, 236, 160) if (i + (n if side > 0 else 0)) == shine else gold
            d.ellipse((x - 12, y - 22, x + 12, y + 22), fill=col)
    txt = p or ""
    size = 64
    font = f_num(size)
    while d.textlength(txt, font=font) > r * 1.5 and size > 24:
        size -= 6
        font = f_num(size)
    d.text((cx, cy), txt, font=font, fill=(255, 240, 200), anchor="mm")


def art_bear(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (110, 150, 200), (200, 210, 220)))
    d.polygon([(0, H * 0.6), (W * 0.3, H * 0.3), (W * 0.55, H * 0.55), (W * 0.8, H * 0.32), (W, H * 0.5), (W, H), (0, H)], fill=(110, 120, 130))
    d.rectangle((0, H * 0.8, W, H), fill=(80, 120, 60))
    lean = math.sin(t * 2.2) * 8
    _figure(d, W * 0.36 + lean, H * 0.84, H * 0.42, (40, 40, 50), step=1.1 + math.sin(t * 2.2) * 0.3)
    bx, by = W * 0.64 - lean, H * 0.84
    brown = (110, 70, 40)
    d.ellipse((bx - 60, by - 110, bx + 50, by - 10), fill=brown)
    d.ellipse((bx - 80, by - 150, bx - 20, by - 92), fill=brown)
    for ex in (-76, -30):
        d.ellipse((bx + ex - 12, by - 160, bx + ex + 10, by - 138), fill=brown)
    d.ellipse((bx - 94, by - 124, bx - 70, by - 104), fill=(170, 130, 90))
    d.ellipse((bx - 62, by - 136, bx - 54, by - 128), fill=(10, 10, 10))
    for lx in (-40, 20):
        d.rectangle((bx + lx, by - 30, bx + lx + 20, by), fill=brown)


def art_book(img, d, W, H, t, th, p):
    img.paste(_gradient(W, H, (20, 14, 10), (32, 22, 16)))
    d.rectangle((0, H * 0.78, W, H), fill=(60, 40, 26))
    cx, top, bot = W * 0.5, H * 0.18, H * 0.82
    d.polygon([(cx, top + 10), (W * 0.1, top), (W * 0.1, bot), (cx, bot + 10)], fill=(236, 226, 200))
    d.polygon([(cx, top + 10), (W * 0.9, top), (W * 0.9, bot), (cx, bot + 10)], fill=(240, 232, 208))
    for side in (-1, 1):
        for i in range(8):
            y = top + 30 + i * (bot - top - 50) / 8
            x0 = cx + side * 20
            x1 = cx + side * (W * 0.36)
            d.line((min(x0, x1), y, max(x0, x1), y), fill=(150, 130, 110), width=4)
    ph = (t % 4.0) / 4.0
    if ph < 0.4:
        f = ph / 0.4
        x = W * 0.9 - (W * 0.8) * f
        d.polygon([(cx, top + 10), (x, top - 20 * math.sin(f * math.pi)), (x, bot - 20 * math.sin(f * math.pi)), (cx, bot + 10)], fill=(250, 244, 226))


ART: Dict[str, Callable] = {
    "stars": art_stars, "candle": art_candle, "tent": art_tent, "scroll": art_scroll, "chains": art_chains,
    "hourglass": art_hourglass, "sunrise": art_sunrise, "drop": art_drop, "village": art_village,
    "prison": art_prison, "parachute": art_parachute, "board": art_board, "terminal": art_terminal,
    "lens": art_lens, "coil": art_coil, "apple": art_apple, "runner": art_runner, "letter": art_letter,
    "eye": art_eye, "gears": art_gears, "earth": art_earth, "laurel": art_laurel, "bear": art_bear,
    "book": art_book,
}


# --------------------------------------------------------------------------------------
# Player
# --------------------------------------------------------------------------------------


class CinemaPlayer:
    CPS = 26.0  # typewriter characters per second

    def __init__(self) -> None:
        self.story: Optional[Story] = None
        self._start = 0.0
        self._timeline: List[Tuple[float, float]] = []
        self._texts: List[str] = []
        self._paused_at: Optional[float] = None

    @property
    def active(self) -> bool:
        return self.story is not None

    def start(self, story: Story, now: float, ctx: Dict[str, str]) -> None:
        self.story = story
        self._start = now
        self._paused_at = None
        self._texts = []
        self._timeline = []
        t = 0.0
        for sc in story.scenes:
            try:
                text = sc.text.format(**ctx)
            except (KeyError, IndexError, ValueError):
                text = sc.text
            self._texts.append(text)
            dur = max(6.5, min(14.0, 2.6 + len(text) / self.CPS + 3.2))
            self._timeline.append((t, dur))
            t += dur
        self._total = t

    def stop(self) -> None:
        self.story = None
        self._paused_at = None

    def pause(self, now: float) -> None:
        """Freeze the film (e.g. while the checklist covers the screen)."""
        if self.story is not None and self._paused_at is None:
            self._paused_at = now

    def resume(self, now: float) -> None:
        if self._paused_at is not None:
            self._start += max(0.0, now - self._paused_at)
            self._paused_at = None

    def _clock(self, now: float) -> float:
        return self._paused_at if self._paused_at is not None else now

    def finished(self, now: float) -> bool:
        return self.story is None or (self._clock(now) - self._start) >= self._total

    def _pos(self, now: float) -> Tuple[int, float]:
        el = self._clock(now) - self._start
        for i, (s, dur) in enumerate(self._timeline):
            if el < s + dur:
                return i, el - s
        return len(self._timeline) - 1, self._timeline[-1][1]

    def content_key(self, now: float) -> Tuple[int, int, int]:
        i, t = self._pos(now)
        return i, int(max(0.0, t - 0.4) * self.CPS), int(t * 8)

    def draw(self, canvas: Image.Image, now: float, th: Theme) -> None:
        if self.story is None:
            return
        w, h = canvas.size
        horiz = w > h
        d = ImageDraw.Draw(canvas)
        d.rectangle((0, 0, w, h), fill=th.bg)
        i, t = self._pos(now)
        sc = self.story.scenes[i]
        n = len(self.story.scenes)

        # Header
        _spaced(d, (12, 8), _ellipsize(d, self.story.kicker, f_bold(13), w - 80), f_bold(13), th.accent, spacing=1.4)
        _spaced(d, (w - 12, 8), f"{i + 1}/{n}", f_bold(13), th.text_dim, spacing=1.2, anchor="ra")

        # Illustration
        if horiz:
            ax0, ay0, aw, ah = 10, 30, 232, 232
        else:
            ax0, ay0, aw, ah = 10, 30, 300, 196
        W, H = aw * SS, ah * SS
        art_img = Image.new("RGB", (W, H), (0, 0, 0))
        ad = ImageDraw.Draw(art_img)
        fn = ART.get(sc.art, art_stars)
        try:
            fn(art_img, ad, W, H, t, th, sc.param)
        except Exception:  # noqa: BLE001
            art_stars(art_img, ad, W, H, t, th, None)
        canvas.paste(art_img.resize((aw, ah), Image.Resampling.LANCZOS), (ax0, ay0))
        d.rectangle((ax0 - 1, ay0 - 1, ax0 + aw, ay0 + ah), outline=th.card_border, width=1)

        # Caption: title on the first scene, then typewriter text
        if horiz:
            cx0, cy0, cw, cbottom = 254, 30, w - 266, h - 24
        else:
            cx0, cy0, cw, cbottom = 14, ay0 + ah + 12, w - 28, h - 22
        y = cy0
        if i == 0:
            for ln in _wrap(d, self.story.title, f_black(21), cw)[:2]:
                d.text((cx0, y), ln, font=f_black(21), fill=th.warm)
                y += 26
            y += 4
        text = self._texts[i]
        reveal = int(max(0.0, t - 0.4) * self.CPS)
        last = i == n - 1
        if last:
            # The lesson: large serif, centered in the caption area
            size = 24 if not horiz else 20
            font = _font("georgiaz.ttf", size)
            lines = _wrap(d, text, font, cw)
            while len(lines) * (size + 8) > cbottom - y and size > 16:
                size -= 1
                font = _font("georgiaz.ttf", size)
                lines = _wrap(d, text, font, cw)
            y = y + max(0, (cbottom - y - len(lines) * (size + 8)) // 2)
            budget = reveal
            for ln in lines:
                if budget <= 0:
                    break
                part = ln[:budget]
                budget -= len(ln) + 1
                d.text((cx0 + cw // 2, y), part, font=font, fill=th.warm, anchor="ma")
                y += size + 8
        else:
            size = 21 if not horiz else 17
            font = f_semi(size)
            lines = _wrap(d, text, font, cw)
            while len(lines) * (size + 6) > cbottom - y and size > 15:
                size -= 1
                font = f_semi(size)
                lines = _wrap(d, text, font, cw)
            budget = reveal
            for ln in lines:
                if budget <= 0:
                    break
                part = ln[:budget]
                budget -= len(ln) + 1
                d.text((cx0, y), part, font=font, fill=th.text_hi)
                y += size + 6

        # Story progress: one segment per scene
        gap = 4
        seg = (w - 24 - gap * (n - 1)) / n
        for k in range(n):
            x0 = 12 + k * (seg + gap)
            if k < i:
                col = th.warm
            elif k == i:
                col = th.text_mid
            else:
                col = th.ash
            d.rounded_rectangle((x0, h - 12, x0 + seg, h - 6), radius=3, fill=col)
            if k == i:
                _, dur = self._timeline[i]
                f = max(0.0, min(1.0, t / dur))
                if f > 0.02:
                    d.rounded_rectangle((x0, h - 12, x0 + seg * f, h - 6), radius=3, fill=th.warm)


def story_for_day(day_ordinal: int, offset: int = 0) -> Story:
    return STORIES[(day_ordinal + offset) % len(STORIES)]
