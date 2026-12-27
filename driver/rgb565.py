"""Fast vectorized RGB888 -> RGB565 conversion and 4-way orientation utilities."""

from __future__ import annotations

from typing import Tuple

import numpy as np
from PIL import Image

VALID_ROTATIONS = (0, 90, 180, 270)


def normalize_rotation(rotation: int) -> int:
    """Normalize rotation angle to one of 0, 90, 180, 270 degrees clockwise."""
    r = int(rotation) % 360
    if r not in VALID_ROTATIONS:
        raise ValueError(f"Unsupported rotation {rotation}; expected one of {VALID_ROTATIONS}")
    return r


def logical_dimensions(phys_w: int, phys_h: int, rotation: int) -> Tuple[int, int]:
    """Return `(logical_w, logical_h)` for a physical `(phys_w, phys_h)` panel at `rotation`."""
    r = normalize_rotation(rotation)
    if r in (90, 270):
        return phys_h, phys_w
    return phys_w, phys_h


def rotate_rgb_array(rgb_array: np.ndarray, rotation: int) -> np.ndarray:
    """Rotate an (H, W, 3) logical RGB array to physical panel orientation."""
    r = normalize_rotation(rotation)
    if r == 0:
        return rgb_array
    if r == 180:
        return rgb_array[::-1, ::-1]
    if r == 90:
        # 90 deg clockwise
        return np.rot90(rgb_array, k=-1)
    # 270 deg clockwise (90 deg CCW)
    return np.rot90(rgb_array, k=1)


def map_logical_rect_to_physical(
    x: int,
    y: int,
    w: int,
    h: int,
    phys_w: int,
    phys_h: int,
    rotation: int,
) -> Tuple[int, int, int, int]:
    """Map a logical rectangle `(x, y, w, h)` to physical panel coordinates `(px, py, pw, ph)`."""
    r = normalize_rotation(rotation)
    if r == 0:
        return x, y, w, h
    if r == 180:
        return phys_w - x - w, phys_h - y - h, w, h
    if r == 90:
        # Logical (480x320) rotated 90 CW -> Physical (320x480)
        return phys_w - y - h, x, h, w
    # 270 CW (90 CCW): Logical (480x320) -> Physical (320x480)
    return y, phys_h - x - w, h, w


def rgb888_to_rgb565(
    rgb_array: np.ndarray,
    *,
    little_endian: bool = True,
    rotate_180: bool = False,
    rotation: int = 0,
) -> bytes:
    """Convert an (H, W, 3) uint8 RGB array to packed RGB565 bytes with optional rotation."""
    eff_rot = 180 if (rotate_180 and rotation == 0) else normalize_rotation(rotation)
    arr = rotate_rgb_array(rgb_array, eff_rot)

    r = (arr[:, :, 0].astype(np.uint16) & 0xF8) << 8
    g = (arr[:, :, 1].astype(np.uint16) & 0xFC) << 3
    b = arr[:, :, 2].astype(np.uint16) >> 3
    packed = r | g | b

    dtype = "<u2" if little_endian else ">u2"
    return np.ascontiguousarray(packed, dtype=dtype).tobytes()


def pil_to_rgb565(
    image: Image.Image,
    *,
    little_endian: bool = True,
    rotate_180: bool = False,
    rotation: int = 0,
) -> bytes:
    """Convert a PIL Image to packed RGB565 bytes."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    arr = np.asarray(image, dtype=np.uint8)
    return rgb888_to_rgb565(
        arr,
        little_endian=little_endian,
        rotate_180=rotate_180,
        rotation=rotation,
    )


def rotate_rgb565_buffer(rgb565_bytes: bytes, width: int, height: int, rotation: int) -> bytes:
    """Rotate a pre-converted RGB565 buffer by 0, 90, 180, or 270 degrees clockwise."""
    r = normalize_rotation(rotation)
    if r == 0:
        return rgb565_bytes
    arr = np.frombuffer(rgb565_bytes, dtype=np.uint16).reshape((height, width))
    if r == 180:
        out = arr[::-1, ::-1]
    elif r == 90:
        out = np.rot90(arr, k=-1)
    else:
        out = np.rot90(arr, k=1)
    return np.ascontiguousarray(out).tobytes()


def rotate_rgb565_180(rgb565_bytes: bytes, width: int, height: int) -> bytes:
    """Backward-compatible 180-degree RGB565 rotator."""
    return rotate_rgb565_buffer(rgb565_bytes, width, height, 180)
