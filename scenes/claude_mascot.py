"""Pixel-art Claude mascot drawn as solid blocks, animated with tiny CMD 0x88 hardware fills.

The figure is a 12x9 cell grid. Each cell is a solid square, so animating it (walking legs,
blinking, happy squint) only re-fills the handful of cells that change: a few dozen bytes per
frame over USB instead of a bitmap transfer.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

RGB = Tuple[int, int, int]

CLAUDE_ORANGE: RGB = (217, 119, 87)   # Claude terracotta
CLAUDE_EYE: RGB = (24, 16, 14)

GRID_W = 12
GRID_H = 9

# B = body, E = eye, . = background. Legs (rows 7-8) are generated per animation frame.
_BODY_ROWS = (
    ".BBBBBBBBBB.",
    ".BBBBBBBBBB.",
    ".BBEBBBBEBB.",
    ".BBEBBBBEBB.",
    "BBBBBBBBBBBB",
    ".BBBBBBBBBB.",
    ".BBBBBBBBBB.",
)
_LEG_COLS = (1, 3, 8, 10)

Cells = List[List[Optional[RGB]]]


def mascot_cells(
    *,
    step: int = 0,
    blink: bool = False,
    happy: bool = False,
    body: RGB = CLAUDE_ORANGE,
    eye: RGB = CLAUDE_EYE,
) -> Cells:
    """Return the 12x9 color grid (None = background) for one animation state.

    step 0/1 alternates which legs are lifted (walking); 2 = all legs down (standing).
    """
    grid: Cells = []
    for r, row in enumerate(_BODY_ROWS):
        out: List[Optional[RGB]] = []
        for ch in row:
            if ch == "B":
                out.append(body)
            elif ch == "E":
                if blink:
                    out.append(body)
                elif happy and r == 2:
                    out.append(body)  # squinty smiling eyes: only the lower half stays dark
                else:
                    out.append(eye)
            else:
                out.append(None)
        grid.append(out)

    for leg_row in (7, 8):
        out = [None] * GRID_W
        for i, c in enumerate(_LEG_COLS):
            lifted = step in (0, 1) and (i % 2 == step)
            if leg_row == 7 or not lifted:
                out[c] = body
        grid.append(out)
    return grid


def draw_cells(
    draw: ImageDraw.ImageDraw,
    cells: Cells,
    x: int,
    y: int,
    scale: int,
    bg: RGB,
) -> None:
    """Paint the full grid (including background cells) onto a PIL canvas."""
    draw.rectangle((x, y, x + GRID_W * scale - 1, y + GRID_H * scale - 1), fill=bg)
    for r, row in enumerate(cells):
        for c, col in enumerate(row):
            if col is not None:
                draw.rectangle(
                    (x + c * scale, y + r * scale, x + (c + 1) * scale - 1, y + (r + 1) * scale - 1),
                    fill=col,
                )


def draw_mascot(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    scale: int,
    bg: RGB,
    **state,
) -> Cells:
    cells = mascot_cells(**state)
    draw_cells(draw, cells, x, y, scale, bg)
    return cells


def mascot_size(scale: int) -> Tuple[int, int]:
    return GRID_W * scale, GRID_H * scale


class MascotAnimator:
    """Owns one on-screen mascot and pushes only changed cells via hardware fills."""

    def __init__(self) -> None:
        self.x = 0
        self.y = 0
        self.scale = 0
        self.bg: RGB = (0, 0, 0)
        self._cells: Optional[Cells] = None
        self._last_key: Optional[Tuple[int, bool, bool]] = None

    def place(self, draw: ImageDraw.ImageDraw, x: int, y: int, scale: int, bg: RGB, **state) -> None:
        """Draw the mascot as part of a full-frame redraw and remember what is on screen."""
        self.x, self.y, self.scale, self.bg = x, y, scale, bg
        self._cells = draw_mascot(draw, x, y, scale, bg, **state)
        self._last_key = (state.get("step", 0), state.get("blink", False), state.get("happy", False))

    def clear(self) -> None:
        self._cells = None
        self._last_key = None

    @property
    def placed(self) -> bool:
        return self._cells is not None

    def step(self, canvas: Image.Image, hw, *, step: int, blink: bool, happy: bool) -> bool:
        """Update to a new animation state; returns True if any cell changed."""
        if self._cells is None:
            return False
        key = (step, blink, happy)
        if key == self._last_key:
            return False
        new = mascot_cells(step=step, blink=blink, happy=happy)
        draw = ImageDraw.Draw(canvas)
        s = self.scale
        changed = False
        for r in range(GRID_H):
            old_row, new_row = self._cells[r], new[r]
            c = 0
            while c < GRID_W:
                if old_row[c] == new_row[c]:
                    c += 1
                    continue
                # Merge horizontal runs of identically-colored changed cells into one fill
                col = new_row[c] if new_row[c] is not None else self.bg
                start = c
                while (
                    c < GRID_W
                    and old_row[c] != new_row[c]
                    and (new_row[c] if new_row[c] is not None else self.bg) == col
                ):
                    c += 1
                px, py, pw = self.x + start * s, self.y + r * s, (c - start) * s
                draw.rectangle((px, py, px + pw - 1, py + s - 1), fill=col)
                if hw is not None and hw.is_connected:
                    hw.fill_rect(px, py, pw, s, col)
                changed = True
        self._cells = new
        self._last_key = key
        return changed


def walking_state(now: float, *, working: bool, done: bool) -> Tuple[int, bool, bool]:
    """Animation policy: walk while working, stand happy when done, blink every ~4 s."""
    blink = (now % 4.3) < 0.16
    if done:
        return 2, False, True
    if working:
        return int(now * 4.0) % 2, blink, False
    return 2, blink, False


def sequence_bytes(cells_a: Sequence[Sequence[Optional[RGB]]], cells_b: Sequence[Sequence[Optional[RGB]]]) -> int:
    """Diagnostic: number of changed cells between two states."""
    return sum(1 for ra, rb in zip(cells_a, cells_b) for a, b in zip(ra, rb) if a != b)
