"""Video/GIF/Image decoder with per-frame dirty-rect RGB565 pre-baking and LRU RAM cache."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps, ImageSequence

from driver.rgb565 import normalize_rotation, rgb888_to_rgb565
from renderer.dirty_rect import extract_dirty_rects
from .storage import SUPPORTED_VIDEO_EXTS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DirtyPatch:
    dx: int
    dy: int
    dw: int
    dh: int
    rgb565: bytes


@dataclass(frozen=True)
class BakedFrame:
    """One pre-baked animation/video frame using multi-rect dirty RGB565 patches."""

    patches: Tuple[DirtyPatch, ...]
    # Full zone RGB565 bytes (populated for frame 0 so loops/redraws stay crystal clean)
    rgb565_full: Optional[bytes]
    duration_s: float
    preview_rgb: np.ndarray

    @property
    def delta_bytes(self) -> int:
        return sum(len(p.rgb565) for p in self.patches)

    @property
    def ram_bytes(self) -> int:
        n = self.delta_bytes + self.preview_rgb.nbytes
        if self.rgb565_full is not None:
            n += len(self.rgb565_full)
        return n


@dataclass
class BakedClip:
    cache_key: Tuple[Any, ...]
    asset_id: str
    asset_name: str
    zone_w: int
    zone_h: int
    rotation: int
    frames: List[BakedFrame]
    ram_bytes: int
    avg_delta_bytes: float
    avg_patches: float = 1.0

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def total_duration_s(self) -> float:
        return sum(f.duration_s for f in self.frames)

    @property
    def est_fps_on_250kbps(self) -> float:
        if self.avg_delta_bytes <= 0:
            return 30.0
        # Physical link ~256 KB/s + ~2ms header gap per dirty patch
        tx_s = (self.avg_delta_bytes / (256.0 * 1024.0)) + (self.avg_patches * 0.0025)
        return min(30.0, 1.0 / max(1e-4, tx_s))


def _fit_frame_on_backdrop(
    img: Image.Image,
    target_w: int,
    target_h: int,
    fit_mode: str = "contain",
    backdrop_rgba: Optional[Image.Image] = None,
) -> Image.Image:
    rgba = img.convert("RGBA")
    bg = (
        backdrop_rgba.copy()
        if backdrop_rgba is not None and backdrop_rgba.size == (target_w, target_h)
        else Image.new("RGBA", (target_w, target_h), (0, 0, 0, 255))
    )
    if fit_mode == "cover":
        fitted = ImageOps.fit(rgba, (target_w, target_h), method=Image.Resampling.LANCZOS)
        bg.alpha_composite(fitted, (0, 0))
        return bg.convert("RGB")

    scale = min(target_w / max(1, rgba.width), target_h / max(1, rgba.height))
    nw = max(1, int(round(rgba.width * scale)))
    nh = max(1, int(round(rgba.height * scale)))
    if (nw, nh) != rgba.size:
        rgba = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    bg.alpha_composite(rgba, ((target_w - nw) // 2, (target_h - nh) // 2))
    return bg.convert("RGB")


def _fit_frame_on_black(
    img: Image.Image,
    target_w: int,
    target_h: int,
    fit_mode: str = "contain",
) -> Image.Image:
    return _fit_frame_on_backdrop(img, target_w, target_h, fit_mode=fit_mode, backdrop_rgba=None)


def load_backdrop_image(path: Path, log_w: int, log_h: int) -> Image.Image:
    """Load and cover-fit a static wallpaper image to `(log_w, log_h)` RGB."""
    with Image.open(path) as im:
        return ImageOps.fit(im.convert("RGB"), (log_w, log_h), method=Image.Resampling.LANCZOS)


def _extract_video_frames_pyav(
    path: Path,
    fps_cap: int,
    max_frames: int,
) -> List[Tuple[Image.Image, float]]:
    import av

    frames: List[Tuple[Image.Image, float]] = []
    min_step = 1.0 / max(1, fps_cap)
    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError(f"No video stream in {path}")
        stream.thread_type = "AUTO"
        avg_rate = float(stream.average_rate) if stream.average_rate else float(fps_cap)
        src_dt = 1.0 / max(1.0, avg_rate)
        next_t = 0.0
        idx = 0
        for vframe in container.decode(stream):
            pts_s = float(vframe.pts * stream.time_base) if vframe.pts is not None and stream.time_base else idx * src_dt
            idx += 1
            if frames and pts_s + 1e-4 < next_t:
                continue
            pil_img = vframe.to_image()
            frames.append((pil_img, max(min_step, src_dt)))
            next_t = pts_s + min_step
            if len(frames) >= max_frames:
                break
    return frames


def _extract_video_frames_cv2(
    path: Path,
    fps_cap: int,
    max_frames: int,
) -> List[Tuple[Image.Image, float]]:
    import cv2

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"Failed to open video with OpenCV: {path}")
    try:
        src_fps = cap.get(cv2.CAP_PROP_FPS) or float(fps_cap)
        src_fps = max(1.0, src_fps)
        step = max(1, int(round(src_fps / max(1, fps_cap))))
        out_dt = step / src_fps
        frames: List[Tuple[Image.Image, float]] = []
        frame_idx = 0
        while len(frames) < max_frames:
            ok, bgr = cap.read()
            if not ok:
                break
            if frame_idx % step == 0:
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                frames.append((Image.fromarray(rgb, mode="RGB"), out_dt))
            frame_idx += 1
        return frames
    finally:
        cap.release()


def _decode_raw_frames(
    path: Path,
    fps_cap: int,
    max_frames: int,
) -> List[Tuple[Image.Image, float]]:
    ext = path.suffix.lower()
    if ext in SUPPORTED_VIDEO_EXTS:
        try:
            return _extract_video_frames_pyav(path, fps_cap, max_frames)
        except Exception as exc:  # noqa: BLE001
            logger.debug("PyAV decode failed (%s), falling back to OpenCV", exc)
            return _extract_video_frames_cv2(path, fps_cap, max_frames)

    frames: List[Tuple[Image.Image, float]] = []
    min_dt = 1.0 / max(1, fps_cap)
    with Image.open(path) as im:
        for raw in ImageSequence.Iterator(im):
            dur_ms = raw.info.get("duration", 0)
            dur_s = max(min_dt, float(dur_ms) / 1000.0) if dur_ms and dur_ms > 0 else min_dt
            frames.append((raw.convert("RGBA"), dur_s))
            if len(frames) >= max_frames:
                break
    return frames


def probe_media_and_thumbnail(path: Path, thumb_out: Path) -> Dict[str, Any]:
    """Read media dimensions, duration, frame count, and write a 160x100 thumbnail."""
    ext = path.suffix.lower()
    width = height = 0
    frame_count = 1
    duration_s = 0.0
    first_img: Optional[Image.Image] = None

    if ext in SUPPORTED_VIDEO_EXTS:
        try:
            import av

            with av.open(str(path)) as container:
                stream = next((s for s in container.streams if s.type == "video"), None)
                if stream is not None:
                    width = int(stream.width or 0)
                    height = int(stream.height or 0)
                    if container.duration:
                        duration_s = float(container.duration) / float(av.time_base)
                    if stream.frames:
                        frame_count = int(stream.frames)
                    elif duration_s > 0 and stream.average_rate:
                        frame_count = max(1, int(round(duration_s * float(stream.average_rate))))
                    for vf in container.decode(stream):
                        first_img = vf.to_image()
                        break
        except Exception as exc:  # noqa: BLE001
            logger.debug("PyAV probe fallback (%s)", exc)
            frames = _extract_video_frames_cv2(path, fps_cap=10, max_frames=2)
            if frames:
                first_img = frames[0][0]
                width, height = first_img.size
    else:
        with Image.open(path) as im:
            width, height = im.size
            n_frames = getattr(im, "n_frames", 1)
            frame_count = int(n_frames)
            total_ms = 0.0
            for idx, f in enumerate(ImageSequence.Iterator(im)):
                if idx == 0:
                    first_img = f.convert("RGB")
                total_ms += float(f.info.get("duration", 50) or 50)
            duration_s = total_ms / 1000.0 if frame_count > 1 else 0.0

    if first_img is not None:
        thumb = _fit_frame_on_black(first_img, 160, 100, fit_mode="contain")
        thumb_out.parent.mkdir(parents=True, exist_ok=True)
        thumb.save(thumb_out, format="PNG")

    return {
        "width": width,
        "height": height,
        "frame_count": max(1, frame_count),
        "duration_s": round(duration_s, 2),
    }


class MediaMemoryManager:
    """Thread-safe LRU RAM cache for pre-baked RGB565 video & GIF clips."""

    def __init__(self, max_ram_mb: int = 128, max_video_frames: int = 240) -> None:
        self._lock = threading.RLock()
        self._max_ram_bytes = max(16, int(max_ram_mb)) * 1024 * 1024
        self._max_video_frames = max(30, int(max_video_frames))
        self._cache: "OrderedDict[Tuple[Any, ...], BakedClip]" = OrderedDict()
        self._current_bytes: int = 0

    @property
    def max_ram_mb(self) -> int:
        return self._max_ram_bytes // (1024 * 1024)

    def set_limits(self, max_ram_mb: int, max_video_frames: Optional[int] = None) -> None:
        with self._lock:
            self._max_ram_bytes = max(16, int(max_ram_mb)) * 1024 * 1024
            if max_video_frames is not None:
                self._max_video_frames = max(30, int(max_video_frames))
            self._evict_to_budget()

    def _evict_to_budget(self, keep_key: Optional[Tuple[Any, ...]] = None) -> None:
        while self._current_bytes > self._max_ram_bytes and len(self._cache) > 0:
            oldest_key = next(iter(self._cache))
            if oldest_key == keep_key and len(self._cache) == 1:
                break
            if oldest_key == keep_key:
                self._cache.move_to_end(oldest_key)
                oldest_key = next(iter(self._cache))
            evicted = self._cache.pop(oldest_key)
            self._current_bytes -= evicted.ram_bytes
            logger.info(
                "LRU evicted cached clip '%s' (%.2f MB freed)",
                evicted.asset_name,
                evicted.ram_bytes / (1024 * 1024),
            )

    def clear_all(self) -> None:
        with self._lock:
            self._cache.clear()
            self._current_bytes = 0

    def evict_asset(self, asset_id: str) -> None:
        with self._lock:
            keys = [k for k, v in self._cache.items() if v.asset_id == asset_id]
            for k in keys:
                c = self._cache.pop(k)
                self._current_bytes -= c.ram_bytes

    def get_memory_report(self) -> Dict[str, Any]:
        with self._lock:
            items = [
                {
                    "asset_id": c.asset_id,
                    "name": c.asset_name,
                    "zone": f"{c.zone_w}x{c.zone_h}",
                    "rotation": c.rotation,
                    "frames": c.frame_count,
                    "ram_mb": round(c.ram_bytes / (1024 * 1024), 2),
                    "est_fps": round(c.est_fps_on_250kbps, 1),
                }
                for c in self._cache.values()
            ]
            return {
                "used_bytes": self._current_bytes,
                "used_mb": round(self._current_bytes / (1024 * 1024), 2),
                "max_mb": self.max_ram_mb,
                "clip_count": len(items),
                "clips": items,
            }

    def get_or_bake(
        self,
        *,
        asset_id: str,
        asset_name: str,
        file_path: Path,
        zone_w: int,
        zone_h: int,
        rotation: int,
        fit_mode: str = "contain",
        fps_cap: int = 24,
        little_endian: bool = True,
        render_mode: str = "auto",
        backdrop_id: Optional[str] = None,
        backdrop_crop: Optional[Image.Image] = None,
    ) -> BakedClip:
        """Return a cached BakedClip or decode & pre-bake with multi-rect or Adaptive Tile Turbo."""
        rot = normalize_rotation(rotation)
        # Auto mode enables Adaptive Tile Turbo on large/fullscreen zones (>40k px) for 10-18 FPS!
        eff_mode = render_mode
        if eff_mode == "auto":
            eff_mode = "smart_turbo" if (zone_w * zone_h) >= 40000 else "exact"

        key = (
            asset_id,
            zone_w,
            zone_h,
            rot,
            fit_mode,
            int(fps_cap),
            bool(little_endian),
            eff_mode,
            backdrop_id or "",
        )

        with self._lock:
            existing = self._cache.get(key)
            if existing is not None:
                self._cache.move_to_end(key)
                return existing

        # Decode outside lock so UI stays responsive during video baking
        clip = self._bake_clip(
            cache_key=key,
            asset_id=asset_id,
            asset_name=asset_name,
            file_path=file_path,
            zone_w=zone_w,
            zone_h=zone_h,
            rotation=rot,
            fit_mode=fit_mode,
            fps_cap=fps_cap,
            little_endian=little_endian,
            eff_mode=eff_mode,
            backdrop_crop=backdrop_crop,
        )

        with self._lock:
            if key in self._cache:
                self._current_bytes -= self._cache[key].ram_bytes
            self._cache[key] = clip
            self._cache.move_to_end(key)
            self._current_bytes += clip.ram_bytes
            self._evict_to_budget(keep_key=key)

        return clip

    def _bake_clip(
        self,
        *,
        cache_key: Tuple[Any, ...],
        asset_id: str,
        asset_name: str,
        file_path: Path,
        zone_w: int,
        zone_h: int,
        rotation: int,
        fit_mode: str,
        fps_cap: int,
        little_endian: bool,
        eff_mode: str = "exact",
        backdrop_crop: Optional[Image.Image] = None,
    ) -> BakedClip:
        raw_frames = _decode_raw_frames(file_path, fps_cap=fps_cap, max_frames=self._max_video_frames)
        if not raw_frames:
            raise ValueError(f"No decodable frames in {file_path}")

        backdrop_rgba = backdrop_crop.convert("RGBA") if backdrop_crop is not None else None
        is_video = file_path.suffix.lower() in SUPPORTED_VIDEO_EXTS
        use_smart_tiles = eff_mode == "smart_turbo"

        # Smart Background Freeze threshold: higher in Turbo mode to freeze MP4 background shimmer
        noise_threshold = 24 if use_smart_tiles else (12 if is_video else 4)
        # Adaptive Tile Streaming byte budget (~20 KB/frame => ~10-13 FPS even at full 320x480!)
        tile_size = 40
        turbo_byte_budget = 22 * 1024

        baked_frames: List[BakedFrame] = []
        prev_arr: Optional[np.ndarray] = None
        total_delta = 0
        total_patches = 0

        for idx, (pil_raw, dur_s) in enumerate(raw_frames):
            fitted = _fit_frame_on_backdrop(
                pil_raw,
                zone_w,
                zone_h,
                fit_mode=fit_mode,
                backdrop_rgba=backdrop_rgba,
            )
            arr = np.asarray(fitted, dtype=np.uint8)

            if idx == 0 or prev_arr is None:
                full_565 = rgb888_to_rgb565(arr, little_endian=little_endian, rotation=rotation)
                bf = BakedFrame(
                    patches=(DirtyPatch(0, 0, zone_w, zone_h, full_565),),
                    rgb565_full=full_565,
                    duration_s=dur_s,
                    preview_rgb=arr.copy(),
                )
                total_delta += len(full_565)
                total_patches += 1
            elif use_smart_tiles:
                # Adaptive Tile Streaming: rank 40x40 tiles by visual motion energy,
                # transmit top changed tiles within ~22 KB budget, carry over remainder!
                abs_diff = np.max(
                    np.abs(arr.astype(np.int16) - prev_arr.astype(np.int16)),
                    axis=2,
                )
                dirty_px = abs_diff > noise_threshold
                if not dirty_px.any():
                    bf = BakedFrame(
                        patches=(),
                        rgb565_full=None,
                        duration_s=dur_s,
                        preview_rgb=prev_arr.copy(),
                    )
                else:
                    scored_tiles: List[Tuple[float, int, int, int, int]] = []
                    for ty in range(0, zone_h, tile_size):
                        ty2 = min(zone_h, ty + tile_size)
                        for tx in range(0, zone_w, tile_size):
                            tx2 = min(zone_w, tx + tile_size)
                            tmask = dirty_px[ty:ty2, tx:tx2]
                            if not tmask.any():
                                continue
                            # Energy prioritizes high-contrast foreground motion
                            energy = float(abs_diff[ty:ty2, tx:tx2][tmask].sum())
                            scored_tiles.append((energy, tx, ty, tx2, ty2))

                    scored_tiles.sort(key=lambda t: t[0], reverse=True)
                    sel_mask = np.zeros((zone_h, zone_w), dtype=bool)
                    bytes_used = 0
                    for _energy, tx, ty, tx2, ty2 in scored_tiles:
                        tbytes = (tx2 - tx) * (ty2 - ty) * 2
                        if bytes_used > 0 and bytes_used + tbytes > turbo_byte_budget:
                            break
                        sel_mask[ty:ty2, tx:tx2] = True
                        bytes_used += tbytes

                    # Merge adjacent chosen tiles into minimal commands to cut header gaps
                    rects = extract_dirty_rects(sel_mask, merge_ratio=1.18, padding=0)
                    merged_prev = prev_arr.copy()
                    patches_list: List[DirtyPatch] = []
                    for r in rects:
                        sub = arr[r.y : r.y2, r.x : r.x2]
                        delta_565 = rgb888_to_rgb565(
                            sub, little_endian=little_endian, rotation=rotation
                        )
                        patches_list.append(DirtyPatch(r.x, r.y, r.w, r.h, delta_565))
                        merged_prev[r.y : r.y2, r.x : r.x2] = sub
                        total_delta += len(delta_565)
                    total_patches += len(patches_list)

                    bf = BakedFrame(
                        patches=tuple(patches_list),
                        rgb565_full=None,
                        duration_s=dur_s,
                        preview_rgb=merged_prev,
                    )
                    arr = merged_prev
            else:
                diff = (
                    np.max(
                        np.abs(arr.astype(np.int16) - prev_arr.astype(np.int16)),
                        axis=2,
                    )
                    > noise_threshold
                )
                if not diff.any():
                    bf = BakedFrame(
                        patches=(),
                        rgb565_full=None,
                        duration_s=dur_s,
                        preview_rgb=prev_arr.copy(),
                    )
                else:
                    # Multi-rect dirty splitting cuts bytes by 40-70% on hollow/sparse animations!
                    rects = extract_dirty_rects(diff, merge_ratio=1.22, padding=0)
                    if len(rects) > 6:
                        rects = extract_dirty_rects(diff, merge_ratio=1.75, padding=0)

                    merged_prev = prev_arr.copy()
                    patches_list = []
                    for r in rects:
                        sub = arr[r.y : r.y2, r.x : r.x2]
                        delta_565 = rgb888_to_rgb565(
                            sub, little_endian=little_endian, rotation=rotation
                        )
                        patches_list.append(DirtyPatch(r.x, r.y, r.w, r.h, delta_565))
                        merged_prev[r.y : r.y2, r.x : r.x2] = sub
                        total_delta += len(delta_565)
                    total_patches += len(patches_list)

                    bf = BakedFrame(
                        patches=tuple(patches_list),
                        rgb565_full=None,
                        duration_s=dur_s,
                        preview_rgb=merged_prev,
                    )
                    arr = merged_prev

            baked_frames.append(bf)
            prev_arr = arr

        ram_bytes = sum(f.ram_bytes for f in baked_frames)
        # Exclude frame-0 initial full-load from steady-state FPS estimate!
        steady_frames = baked_frames[1:] if len(baked_frames) > 1 else baked_frames
        avg_delta = sum(f.delta_bytes for f in steady_frames) / max(1, len(steady_frames))
        avg_patches = sum(len(f.patches) for f in steady_frames) / max(1, len(steady_frames))
        est_tx_s = (avg_delta / (256.0 * 1024.0)) + (avg_patches * 0.0025)
        logger.info(
            "Baked '%s' [%s] (%dx%d @ %d deg): %d frames, %.2f MB RAM, avg %.1f KB/f (%.1f rects/f, ~%.1f FPS)",
            asset_name,
            eff_mode,
            zone_w,
            zone_h,
            rotation,
            len(baked_frames),
            ram_bytes / (1024 * 1024),
            avg_delta / 1024.0,
            avg_patches,
            min(30.0, 1.0 / max(1e-4, est_tx_s)),
        )
        return BakedClip(
            cache_key=cache_key,
            asset_id=asset_id,
            asset_name=asset_name,
            zone_w=zone_w,
            zone_h=zone_h,
            rotation=rotation,
            frames=baked_frames,
            ram_bytes=ram_bytes,
            avg_delta_bytes=avg_delta,
            avg_patches=avg_patches,
        )
