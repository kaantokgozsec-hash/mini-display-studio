"""Shadow-framebuffer dirty-rectangle renderer supporting 0/90/180/270-deg orientations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from driver.connection import DisplayConnection
from driver.rgb565 import logical_dimensions, rgb888_to_rgb565


@dataclass(frozen=True)
class DirtyRect:
    x: int
    y: int
    w: int
    h: int

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    def union(self, other: "DirtyRect") -> "DirtyRect":
        x1 = min(self.x, other.x)
        y1 = min(self.y, other.y)
        x2 = max(self.x2, other.x2)
        y2 = max(self.y2, other.y2)
        return DirtyRect(x1, y1, x2 - x1, y2 - y1)


@dataclass(frozen=True)
class RenderStats:
    rects_sent: int
    pixels_sent: int
    bytes_sent: int
    full_frame: bool


# Every bitmap command has a fixed cost on top of its pixels. 450 was the fastest of 450 / 2000 / 3500 for
# real scenes on a Rev A panel (which moves about 165 KB/s). Changed regions closer than that are cheaper
# to send as one rectangle (this keeps text diffs from exploding into one rectangle per glyph), and
# regions further apart are cheaper to send separately. `merge_ratio` is kept for API compatibility.
RECT_OVERHEAD_PX = 450
MAX_COL_GAP = 32
PAIRWISE_MERGE_LIMIT = 40


def _find_true_runs(mask_1d: np.ndarray, max_gap: int = 0) -> List[Tuple[int, int]]:
    """Return [start, end) intervals where a 1D boolean mask is True (gaps <= max_gap are bridged)."""
    if not mask_1d.any():
        return []
    padded = np.empty(mask_1d.size + 2, dtype=np.bool_)
    padded[0] = False
    padded[1:-1] = mask_1d
    padded[-1] = False
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    runs = [(int(edges[i]), int(edges[i + 1])) for i in range(0, len(edges), 2)]
    if max_gap <= 0 or len(runs) < 2:
        return runs
    merged = [runs[0]]
    for a, b in runs[1:]:
        if a - merged[-1][1] <= max_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


SPLIT_MIN_AREA = 6000
SPLIT_TILE = 8


def _split_sparse(mask: np.ndarray) -> List[Tuple[int, int, int, int]]:
    """Split a mostly-empty changed box into the boxes of its separate blobs ((x0, y0, x1, y1) each).

    Row/column projections can't separate blobs arranged in an L (two icons beside a tall card), so
    this labels 8x8 tiles that contain changes (8-connected) and returns each group's exact bounds."""
    h, w = mask.shape
    T = SPLIT_TILE
    th, tw = -(-h // T), -(-w // T)
    pad = np.zeros((th * T, tw * T), dtype=np.bool_)
    pad[:h, :w] = mask
    tiles = pad.reshape(th, T, tw, T).any(axis=(1, 3))
    label = np.zeros((th, tw), dtype=np.int32)
    out: List[Tuple[int, int, int, int]] = []
    n = 0
    for ty, tx in zip(*np.nonzero(tiles)):
        if label[ty, tx]:
            continue
        n += 1
        label[ty, tx] = n
        stack = [(int(ty), int(tx))]
        a0, b0, a1, b1 = ty, tx, ty, tx
        while stack:
            cy, cx = stack.pop()
            a0, a1, b0, b1 = min(a0, cy), max(a1, cy), min(b0, cx), max(b1, cx)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    yy, xx = cy + dy, cx + dx
                    if 0 <= yy < th and 0 <= xx < tw and tiles[yy, xx] and not label[yy, xx]:
                        label[yy, xx] = n
                        stack.append((yy, xx))
        px0, py0 = int(b0) * T, int(a0) * T
        px1, py1 = min(w, (int(b1) + 1) * T), min(h, (int(a1) + 1) * T)
        blob = mask[py0:py1, px0:px1] & (label[py0 // T:(py1 - 1) // T + 1, px0 // T:(px1 - 1) // T + 1]
                                          .repeat(T, 0).repeat(T, 1)[: py1 - py0, : px1 - px0] == n)
        ys = np.flatnonzero(blob.any(axis=1))
        xs = np.flatnonzero(blob.any(axis=0))
        out.append((px0 + int(xs[0]), py0 + int(ys[0]), px0 + int(xs[-1]) + 1, py0 + int(ys[-1]) + 1))
    return out


def extract_dirty_rects(
    diff_mask: np.ndarray,
    *,
    merge_ratio: float = 1.30,
    padding: int = 0,
) -> List[DirtyRect]:
    """Extract minimal non-overlapping dirty bounding boxes from a 2D boolean diff mask."""
    if not diff_mask.any():
        return []

    height, width = diff_mask.shape
    raw_rects: List[DirtyRect] = []

    row_mask = diff_mask.any(axis=1)
    for y0, y1 in _find_true_runs(row_mask):
        band = diff_mask[y0:y1, :]
        col_mask = band.any(axis=0)
        gap = min(MAX_COL_GAP, RECT_OVERHEAD_PX // max(1, y1 - y0))
        for x0, x1 in _find_true_runs(col_mask, gap):
            sub = band[:, x0:x1]
            ys = np.flatnonzero(sub.any(axis=1))
            if ys.size == 0:
                continue
            ty0, ty1 = int(ys[0]), int(ys[-1]) + 1
            tight = sub[ty0:ty1]
            if tight.size > SPLIT_MIN_AREA and np.count_nonzero(tight) < 0.5 * tight.size:
                parts = _split_sparse(tight)
            else:
                parts = [(0, 0, tight.shape[1], tight.shape[0])]
            for px0, py0, px1, py1 in parts:
                ry0 = max(0, y0 + ty0 + py0 - padding)
                ry1 = min(height, y0 + ty0 + py1 + padding)
                rx0 = max(0, x0 + px0 - padding)
                rx1 = min(width, x0 + px1 + padding)
                raw_rects.append(DirtyRect(rx0, ry0, rx1 - rx0, ry1 - ry0))

    if len(raw_rects) <= 1:
        return raw_rects
    return merge_rects_by_cost(raw_rects)


def merge_rects_by_cost(rects: Sequence[DirtyRect], overhead_px: int = RECT_OVERHEAD_PX) -> List[DirtyRect]:
    """Greedily merge the pair whose bounding box adds the fewest unchanged pixels, while that waste costs
    less than one extra bitmap command. (A ratio rule would glue whole text lines into one near-full-screen
    rectangle after a hardware clear; an absolute cost keeps only the text boxes.)"""
    if len(rects) < 2:
        return list(rects)
    a = np.array([[r.x, r.y, r.x2, r.y2] for r in rects], dtype=np.int64)
    if len(a) > PAIRWISE_MERGE_LIMIT:
        # Many rects: first one linear pass over neighbours (they arrive band by band, left to right)
        out = [a[0].copy()]
        for r in a[1:]:
            o = out[-1]
            u = (min(o[0], r[0]), min(o[1], r[1]), max(o[2], r[2]), max(o[3], r[3]))
            extra = (u[2] - u[0]) * (u[3] - u[1]) - (o[2] - o[0]) * (o[3] - o[1]) - (r[2] - r[0]) * (r[3] - r[1])
            if extra <= overhead_px:
                out[-1] = np.array(u, dtype=np.int64)
            else:
                out.append(r.copy())
        a = np.array(out, dtype=np.int64)
    big = np.iinfo(np.int64).max
    while len(a) > 1:
        x0 = np.minimum.outer(a[:, 0], a[:, 0])
        y0 = np.minimum.outer(a[:, 1], a[:, 1])
        x1 = np.maximum.outer(a[:, 2], a[:, 2])
        y1 = np.maximum.outer(a[:, 3], a[:, 3])
        area = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
        extra = (x1 - x0) * (y1 - y0) - area[:, None] - area[None, :]
        np.fill_diagonal(extra, big)
        k = int(np.argmin(extra))
        i, j = divmod(k, len(a))
        if extra[i, j] > overhead_px:
            break
        a[i] = (x0[i, j], y0[i, j], x1[i, j], y1[i, j])
        a = np.delete(a, j, axis=0)
    return [DirtyRect(int(r[0]), int(r[1]), int(r[2] - r[0]), int(r[3] - r[1])) for r in a]


class ShadowSyncedFill:
    """Connection-like facade whose `fill_rect` also writes the renderer's shadow framebuffer.

    Hardware CMD 0x88 fills bypass `present()`, so without this the shadow keeps stale pixels and a
    later diff-based `present()` can skip regions that differ on the physical panel (ghost artifacts).
    Pass `renderer.hw` anywhere a scene expects a `DisplayConnection` for fills.
    """

    def __init__(self, renderer: "DirtyRectRenderer") -> None:
        self._renderer = renderer

    @property
    def is_connected(self) -> bool:
        return self._renderer.connection.is_connected

    def supports_hw_fill_rect(self) -> bool:
        return self._renderer.connection.supports_hw_fill_rect()

    def fill_rect(self, x: int, y: int, w: int, h: int, rgb: Tuple[int, int, int], **kwargs) -> bool:
        ok = self._renderer.connection.fill_rect(x, y, w, h, rgb, **kwargs)
        if ok:
            self._renderer.write_shadow(x, y, w, h, rgb)
        return ok

    def __getattr__(self, name: str):
        return getattr(self._renderer.connection, name)


class DirtyRectRenderer:
    """Shadow-buffered partial-region display renderer with dynamic 0/90/180/270 support."""

    def __init__(
        self,
        connection: DisplayConnection,
        *,
        merge_ratio: float = 1.30,
        padding: int = 0,
    ) -> None:
        self.connection = connection
        self.merge_ratio = merge_ratio
        self.padding = padding
        self._shadow: Optional[np.ndarray] = None
        self._shadow_rotation: Optional[int] = None
        self.hw = ShadowSyncedFill(self)

    def write_shadow(self, x: int, y: int, w: int, h: int, rgb: Tuple[int, int, int]) -> None:
        """Record a solid fill already sent to the panel (no-op without a valid shadow)."""
        if not self.has_shadow or w <= 0 or h <= 0:
            return
        sh, sw = self._shadow.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(sw, x + w), min(sh, y + h)
        if x1 > x0 and y1 > y0:
            self._shadow[y0:y1, x0:x1] = rgb

    def reset_shadow_to_color(self, rgb: Tuple[int, int, int]) -> None:
        """Mark the whole panel as a solid color (after a full-screen hardware fill)."""
        log_w, log_h = self.width, self.height
        self._shadow = np.full((log_h, log_w, 3), rgb, dtype=np.uint8)
        self._shadow_rotation = self.connection.rotation

    @property
    def width(self) -> int:
        return self.connection.logical_width

    @property
    def height(self) -> int:
        return self.connection.logical_height

    def invalidate(self) -> None:
        """Force the next present() call to transmit the full framebuffer."""
        self._shadow = None
        self._shadow_rotation = None

    @property
    def has_shadow(self) -> bool:
        return self._shadow is not None and self._shadow_rotation == self.connection.rotation

    def _to_rgb_array(
        self, frame: Union[Image.Image, np.ndarray], log_w: int, log_h: int
    ) -> np.ndarray:
        if isinstance(frame, Image.Image):
            if frame.size != (log_w, log_h):
                frame = frame.resize((log_w, log_h), Image.Resampling.BILINEAR)
            if frame.mode != "RGB":
                frame = frame.convert("RGB")
            return np.asarray(frame, dtype=np.uint8)
        arr = np.asarray(frame, dtype=np.uint8)
        if arr.shape != (log_h, log_w, 3):
            raise ValueError(f"Expected frame shape {(log_h, log_w, 3)}, got {arr.shape}")
        return arr

    def present(
        self,
        frame: Union[Image.Image, np.ndarray],
        *,
        force_full: bool = False,
        explicit_rects: Optional[Sequence[DirtyRect]] = None,
        prefill: Optional[Sequence[Tuple[Tuple[int, int, int, int], Tuple[int, int, int]]]] = None,
    ) -> RenderStats:
        """Diff `frame` against the shadow framebuffer and send ONLY changed sub-regions.

        `prefill`: ((x, y, w, h), rgb) regions whose background is that solid color. A region that changed
        a lot (or whose background changed) is first cleared with one 12-byte hardware fill, so only the
        new foreground pixels (text, icons) travel as bitmaps.
        """
        if not self.connection.is_connected:
            return RenderStats(0, 0, 0, False)

        rot = self.connection.rotation
        log_w, log_h = logical_dimensions(self.connection.width, self.connection.height, rot)
        arr = self._to_rgb_array(frame, log_w, log_h)
        little_endian = (
            self.connection.protocol.little_endian_rgb565
            if self.connection.protocol is not None
            else True
        )

        if (
            force_full
            or self._shadow is None
            or self._shadow_rotation != rot
            or self._shadow.shape != arr.shape
        ):
            payload = rgb888_to_rgb565(
                arr,
                little_endian=little_endian,
                rotation=rot,
            )
            ok = self.connection.send_bitmap(
                0,
                0,
                log_w,
                log_h,
                payload,
                already_rotated=True,
                rotation_override=rot,
            )
            if ok:
                self._shadow = arr.copy()
                self._shadow_rotation = rot
                return RenderStats(1, log_w * log_h, len(payload), True)
            self.invalidate()
            return RenderStats(0, 0, 0, True)

        fills = 0
        if prefill and explicit_rects is None and self.connection.supports_hw_fill_rect():
            fills = self._prefill(arr, prefill)

        if explicit_rects is not None:
            rects = list(explicit_rects)
        else:
            diff_mask = np.any(arr != self._shadow, axis=2)
            rects = extract_dirty_rects(
                diff_mask,
                merge_ratio=self.merge_ratio,
                padding=self.padding,
            )

        if not rects:
            return RenderStats(0, 0, fills * 12, False)

        pixels_sent = 0
        bytes_sent = fills * 12
        rects_sent = 0

        for rect in rects:
            sub = arr[rect.y : rect.y2, rect.x : rect.x2]
            payload = rgb888_to_rgb565(
                sub,
                little_endian=little_endian,
                rotation=rot,
            )
            ok = self.connection.send_bitmap(
                rect.x,
                rect.y,
                rect.w,
                rect.h,
                payload,
                already_rotated=True,
                rotation_override=rot,
            )
            if not ok:
                self.invalidate()
                return RenderStats(rects_sent, pixels_sent, bytes_sent, False)

            self._shadow[rect.y : rect.y2, rect.x : rect.x2] = sub
            rects_sent += 1
            pixels_sent += rect.area
            bytes_sent += len(payload)

        return RenderStats(rects_sent, pixels_sent, bytes_sent, False)

    def _prefill(self, arr: np.ndarray, hints) -> int:
        fills = 0
        H, W = arr.shape[:2]
        for (x, y, w, h), rgb in hints:
            x0, y0 = max(0, int(x)), max(0, int(y))
            x1, y1 = min(W, int(x + w)), min(H, int(y + h))
            if x1 <= x0 or y1 <= y0:
                continue
            new = arr[y0:y1, x0:x1]
            old = self._shadow[y0:y1, x0:x1]
            changed = np.any(new != old, axis=2)
            count = int(np.count_nonzero(changed))
            if count == 0:
                continue
            color = np.asarray(rgb, dtype=np.uint8)
            if not np.any(old[0, 0] != color) and count < 0.12 * changed.size:
                continue  # same background, small change: a plain diff is cheaper
            if not self.connection.fill_rect(x0, y0, x1 - x0, y1 - y0, tuple(int(c) for c in rgb)):
                return fills
            self._shadow[y0:y1, x0:x1] = color
            fills += 1
        return fills

    def present_prebaked_rgb565(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb565_payload: bytes,
        *,
        already_rotated: bool = True,
    ) -> RenderStats:
        """Zero-conversion fast path for pre-baked RGB565 video/GIF patches."""
        if not self.connection.is_connected:
            return RenderStats(0, 0, 0, False)

        ok = self.connection.send_bitmap(
            x,
            y,
            w,
            h,
            rgb565_payload,
            already_rotated=already_rotated,
        )
        if not ok:
            self.invalidate()
            return RenderStats(0, 0, 0, False)
        return RenderStats(1, w * h, len(rgb565_payload), False)
