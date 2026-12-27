"""Persistent Studio state, managed media library, templates, and playlist queue."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SUPPORTED_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
SUPPORTED_ANIM_EXTS = {".gif", ".webp"}
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp"}
SUPPORTED_MEDIA_EXTS = SUPPORTED_VIDEO_EXTS | SUPPORTED_ANIM_EXTS | SUPPORTED_IMAGE_EXTS


ZONE_PRESETS: Dict[str, Dict[str, Any]] = {
    "micro_80": {
        "label": "Micro 80x80 (~20+ FPS)",
        "vertical": (80, 80),
        "horizontal": (80, 80),
    },
    "fast_100": {
        "label": "Fast 100x100 (~13-20 FPS)",
        "vertical": (100, 100),
        "horizontal": (100, 100),
    },
    "compact_120": {
        "label": "Compact 120x120 (~9-15 FPS)",
        "vertical": (120, 120),
        "horizontal": (120, 120),
    },
    "balanced_160": {
        "label": "Balanced 160x160 (~5-10 FPS)",
        "vertical": (160, 160),
        "horizontal": (160, 160),
    },
    "wide_strip": {
        "label": "Wide Strip (~6-12 FPS)",
        "vertical": (240, 100),
        "horizontal": (260, 110),
    },
    "large_240": {
        "label": "Large 240x240 (~2.5-5 FPS)",
        "vertical": (240, 240),
        "horizontal": (240, 240),
    },
    "fullscreen": {
        "label": "Full Screen (320x480 / 480x320)",
        "vertical": (320, 480),
        "horizontal": (480, 320),
    },
}


def resolve_zone_size(zone_preset: str, logical_w: int, logical_h: int) -> Tuple[int, int]:
    info = ZONE_PRESETS.get(zone_preset, ZONE_PRESETS["balanced_160"])
    key = "horizontal" if logical_w > logical_h else "vertical"
    zw, zh = info[key]
    return min(zw, logical_w), min(zh, logical_h)


@dataclass
class MediaAsset:
    id: str
    name: str
    filename: str
    media_type: str  # "video" | "gif" | "image"
    width: int = 0
    height: int = 0
    frame_count: int = 1
    duration_s: float = 0.0
    file_size_bytes: int = 0
    is_builtin: bool = False
    added_at: float = field(default_factory=time.time)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MediaAsset":
        return cls(
            id=str(d["id"]),
            name=str(d.get("name", "Untitled")),
            filename=str(d["filename"]),
            media_type=str(d.get("media_type", "gif")),
            width=int(d.get("width", 0)),
            height=int(d.get("height", 0)),
            frame_count=int(d.get("frame_count", 1)),
            duration_s=float(d.get("duration_s", 0.0)),
            file_size_bytes=int(d.get("file_size_bytes", 0)),
            is_builtin=bool(d.get("is_builtin", False)),
            added_at=float(d.get("added_at", time.time())),
        )


@dataclass
class TemplatePreset:
    id: str
    name: str
    template_type: str  # "hud" | "clock"
    accent_color: str = "#00E5FF"
    title: str = "SYSTEM HUD"
    update_interval_s: float = 0.5
    use_24h: bool = True
    show_gpu: bool = True
    show_seconds: bool = True

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TemplatePreset":
        return cls(
            id=str(d["id"]),
            name=str(d.get("name", "Template")),
            template_type=str(d.get("template_type", "hud")),
            accent_color=str(d.get("accent_color", "#00E5FF")),
            title=str(d.get("title", "SYSTEM HUD")),
            update_interval_s=float(d.get("update_interval_s", 0.5)),
            use_24h=bool(d.get("use_24h", True)),
            show_gpu=bool(d.get("show_gpu", True)),
            show_seconds=bool(d.get("show_seconds", True)),
        )


@dataclass
class PlaylistItem:
    id: str
    kind: str  # "media" | "template"
    ref_id: str
    name: str
    enabled: bool = True
    advance_mode: str = "seconds"  # "seconds" | "loops" | "forever"
    duration_s: float = 12.0
    loop_count: int = 3
    orientation: str = "global"  # "global" | "0" | "90" | "180" | "270"
    zone_preset: str = "fast_100"
    fit_mode: str = "contain"  # "contain" | "cover"
    fps_cap: int = 24
    show_status_bar: bool = True
    render_mode: str = "auto"  # "auto" | "smart_turbo" | "exact"
    backdrop_asset_id: Optional[str] = None

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PlaylistItem":
        return cls(
            id=str(d["id"]),
            kind=str(d.get("kind", "media")),
            ref_id=str(d["ref_id"]),
            name=str(d.get("name", "Item")),
            enabled=bool(d.get("enabled", True)),
            advance_mode=str(d.get("advance_mode", "seconds")),
            duration_s=max(1.0, float(d.get("duration_s", 12.0))),
            loop_count=max(1, int(d.get("loop_count", 3))),
            orientation=str(d.get("orientation", "global")),
            zone_preset=str(d.get("zone_preset", "fast_100")),
            fit_mode=str(d.get("fit_mode", "contain")),
            fps_cap=max(1, min(30, int(d.get("fps_cap", 24)))),
            show_status_bar=bool(d.get("show_status_bar", True)),
            render_mode=str(d.get("render_mode", "auto")),
            backdrop_asset_id=d.get("backdrop_asset_id") or None,
        )


@dataclass
class StudioSettings:
    protocol: str = "auto"
    baudrate: int = 115200
    port: Optional[str] = None
    rotation: int = 0  # 0 (V), 90 (H), 180 (V flip), 270 (H flip)
    brightness: int = 80
    reconnect_interval_s: float = 1.0
    turn_off_on_exit: bool = False
    max_ram_cache_mb: int = 128
    max_video_frames: int = 240
    start_minimized: bool = True
    hotkey_next: str = "<ctrl>+<alt>+s"
    hotkey_flip: str = "<ctrl>+<alt>+r"
    hotkey_orient: str = "<ctrl>+<alt>+h"
    hotkey_wt_toggle: str = "<ctrl>+<alt>+m"
    hotkey_task_done: str = "<ctrl>+<alt>+d"
    hotkey_task_skip: str = "<ctrl>+<alt>+x"
    hotkey_story: str = "<ctrl>+<alt>+p"
    antigravity_auto_takeover: bool = True
    antigravity_done_hold_s: int = 18
    antigravity_done_sound: bool = True
    claude_auto_takeover: bool = True
    wt_auto_takeover: bool = True
    wt_view_mode: str = "auto"  # "auto" (Air=Radar / Ground=Map) | "radar" | "map"
    wt_map_zoom: str = "zone"  # "zone" (static battle-zone crop) | "full"
    wt_map_show_grid: bool = True
    wt_radar_x: int = 1530
    wt_radar_y: int = 24
    wt_radar_w: int = 365
    wt_radar_h: int = 290
    wt_radar_color: str = "green"
    wt_color_threshold: int = 38
    wt_radar_fps: int = 15
    wt_ew_enabled: bool = True
    wt_ew_backlight_pulse: bool = True
    wt_rwr_x: int = 24
    wt_rwr_y: int = 740
    wt_rwr_w: int = 250
    wt_rwr_h: int = 250
    wt_rwr_sensitivity: int = 55  # 15..120 red-dominance threshold (lower = more sensitive)
    wt_kill_hype_enabled: bool = True
    wt_kill_hype_sound: bool = True
    wt_player_name: str = ""  # Optional; auto-detected from /hudmsg when blank

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "StudioSettings":
        wt_view_mode = str(d.get("wt_view_mode", "auto")).lower()
        if wt_view_mode not in ("auto", "radar", "map"):
            wt_view_mode = "auto"
        wt_map_zoom = str(d.get("wt_map_zoom", "zone")).lower()
        if wt_map_zoom not in ("zone", "full"):
            wt_map_zoom = "zone"
        return cls(
            protocol=str(d.get("protocol", "auto")),
            baudrate=int(d.get("baudrate", 115200)),
            port=d.get("port") or None,
            rotation=int(d.get("rotation", 0)) % 360,
            brightness=max(0, min(100, int(d.get("brightness", 80)))),
            reconnect_interval_s=max(0.25, float(d.get("reconnect_interval_s", 1.0))),
            turn_off_on_exit=bool(d.get("turn_off_on_exit", False)),
            max_ram_cache_mb=max(16, min(1024, int(d.get("max_ram_cache_mb", 128)))),
            max_video_frames=max(30, min(600, int(d.get("max_video_frames", 240)))),
            start_minimized=bool(d.get("start_minimized", True)),
            hotkey_next=str(d.get("hotkey_next", "<ctrl>+<alt>+s")),
            hotkey_flip=str(d.get("hotkey_flip", "<ctrl>+<alt>+r")),
            hotkey_orient=str(d.get("hotkey_orient", "<ctrl>+<alt>+h")),
            hotkey_wt_toggle=str(d.get("hotkey_wt_toggle", "<ctrl>+<alt>+m")),
            hotkey_task_done=str(d.get("hotkey_task_done", "<ctrl>+<alt>+d")),
            hotkey_task_skip=str(d.get("hotkey_task_skip", "<ctrl>+<alt>+x")),
            hotkey_story=str(d.get("hotkey_story", "<ctrl>+<alt>+p")),
            antigravity_auto_takeover=bool(d.get("antigravity_auto_takeover", True)),
            antigravity_done_hold_s=max(4, min(60, int(d.get("antigravity_done_hold_s", 18)))),
            antigravity_done_sound=bool(d.get("antigravity_done_sound", True)),
            claude_auto_takeover=bool(d.get("claude_auto_takeover", True)),
            wt_auto_takeover=bool(d.get("wt_auto_takeover", True)),
            wt_view_mode=wt_view_mode,
            wt_map_zoom=wt_map_zoom,
            wt_map_show_grid=bool(d.get("wt_map_show_grid", True)),
            wt_radar_x=max(0, int(d.get("wt_radar_x", 1530))),
            wt_radar_y=max(0, int(d.get("wt_radar_y", 24))),
            wt_radar_w=max(64, int(d.get("wt_radar_w", 365))),
            wt_radar_h=max(64, int(d.get("wt_radar_h", 290))),
            wt_radar_color=str(d.get("wt_radar_color", "green")),
            wt_color_threshold=max(12, min(140, int(d.get("wt_color_threshold", 38)))),
            wt_radar_fps=max(5, min(24, int(d.get("wt_radar_fps", 15)))),
            wt_ew_enabled=bool(d.get("wt_ew_enabled", True)),
            wt_ew_backlight_pulse=bool(d.get("wt_ew_backlight_pulse", True)),
            wt_rwr_x=max(0, int(d.get("wt_rwr_x", 24))),
            wt_rwr_y=max(0, int(d.get("wt_rwr_y", 740))),
            wt_rwr_w=max(64, int(d.get("wt_rwr_w", 250))),
            wt_rwr_h=max(64, int(d.get("wt_rwr_h", 250))),
            wt_rwr_sensitivity=max(15, min(120, int(d.get("wt_rwr_sensitivity", 55)))),
            wt_kill_hype_enabled=bool(d.get("wt_kill_hype_enabled", True)),
            wt_kill_hype_sound=bool(d.get("wt_kill_hype_sound", True)),
            wt_player_name=str(d.get("wt_player_name", "")).strip(),
        )


class StudioStorage:
    """Manages persistent `data/state.json`, uploaded media library, and thumbnails."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.data_dir = project_root / "data"
        self.library_dir = self.data_dir / "library"
        self.thumbs_dir = self.data_dir / "thumbnails"
        self.state_file = self.data_dir / "state.json"

        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)

        self.settings: StudioSettings = StudioSettings()
        self.assets: Dict[str, MediaAsset] = {}
        self.templates: Dict[str, TemplatePreset] = {}
        self.playlist: List[PlaylistItem] = []

        self._load_or_initialize()

    def asset_path(self, asset: MediaAsset) -> Path:
        return self.library_dir / asset.filename

    def thumbnail_path(self, asset_id: str) -> Path:
        return self.thumbs_dir / f"{asset_id}.png"

    def _load_or_initialize(self) -> None:
        if self.state_file.exists():
            try:
                raw = json.loads(self.state_file.read_text(encoding="utf-8"))
                self.settings = StudioSettings.from_dict(raw.get("settings", {}))
                self.assets = {
                    a["id"]: MediaAsset.from_dict(a) for a in raw.get("assets", [])
                }
                self.templates = {
                    t["id"]: TemplatePreset.from_dict(t) for t in raw.get("templates", [])
                }
                self.playlist = [
                    PlaylistItem.from_dict(p) for p in raw.get("playlist", [])
                ]
                self._ensure_defaults()
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to parse %s (%s); recreating defaults", self.state_file, exc)

        self._seed_defaults()
        self.save()

    def _ensure_defaults(self) -> None:
        changed = False
        if not self.templates:
            self._seed_default_templates()
            changed = True
        else:
            if "tpl_viz_default" not in self.templates:
                self.templates["tpl_viz_default"] = TemplatePreset(
                    id="tpl_viz_default",
                    name="Full-Screen Neon Bars (30 FPS HW)",
                    template_type="visualizer",
                    accent_color="#00E5FF",
                    title="NEON PULSE",
                    update_interval_s=0.04,
                )
                changed = True
            if "tpl_agy_default" not in self.templates:
                self.templates["tpl_agy_default"] = TemplatePreset(
                    id="tpl_agy_default",
                    name="Antigravity Live Monitor",
                    template_type="antigravity",
                    accent_color="#00E0FF",
                    title="ANTIGRAVITY",
                    update_interval_s=0.5,
                )
                changed = True
            if "tpl_claude_default" not in self.templates:
                self.templates["tpl_claude_default"] = TemplatePreset(
                    id="tpl_claude_default",
                    name="Claude Code Live Monitor",
                    template_type="claude",
                    accent_color="#D97757",
                    title="CLAUDE CODE",
                    update_interval_s=0.5,
                )
                changed = True
            if "tpl_planner_default" not in self.templates:
                self.templates["tpl_planner_default"] = TemplatePreset(
                    id="tpl_planner_default",
                    name="Daily Planner · Ember Dial",
                    template_type="planner",
                    accent_color="#E86C2C",
                    title="TODAY",
                    update_interval_s=0.5,
                )
                changed = True
            if "tpl_wt_default" not in self.templates:
                self.templates["tpl_wt_default"] = TemplatePreset(
                    id="tpl_wt_default",
                    name="War Thunder FCR MFD",
                    template_type="warthunder",
                    accent_color="#26FF78",
                    title="WT FCR MFD",
                    update_interval_s=0.08,
                )
                changed = True
        # Remove assets whose files are missing on disk
        missing = [aid for aid, a in self.assets.items() if not self.asset_path(a).exists()]
        for aid in missing:
            del self.assets[aid]
            changed = True
        if changed:
            self.save()

    def _seed_default_templates(self) -> None:
        hud = TemplatePreset(
            id="tpl_hud_default",
            name="RTX System HUD",
            template_type="hud",
            accent_color="#00E5FF",
            title="SYSTEM HUD",
            update_interval_s=0.5,
            show_gpu=True,
        )
        clk = TemplatePreset(
            id="tpl_clock_default",
            name="Minimal Neon Clock",
            template_type="clock",
            accent_color="#9D7BFF",
            title="MINI DISPLAY",
            update_interval_s=0.5,
            use_24h=True,
            show_gpu=True,
            show_seconds=True,
        )
        viz = TemplatePreset(
            id="tpl_viz_default",
            name="Full-Screen Neon Bars (30 FPS HW)",
            template_type="visualizer",
            accent_color="#00E5FF",
            title="NEON PULSE",
            update_interval_s=0.04,
        )
        agy = TemplatePreset(
            id="tpl_agy_default",
            name="Antigravity Live Monitor",
            template_type="antigravity",
            accent_color="#00E0FF",
            title="ANTIGRAVITY",
            update_interval_s=0.5,
        )
        wt = TemplatePreset(
            id="tpl_wt_default",
            name="War Thunder FCR MFD",
            template_type="warthunder",
            accent_color="#26FF78",
            title="WT FCR MFD",
            update_interval_s=0.08,
        )
        self.templates[hud.id] = hud
        self.templates[clk.id] = clk
        self.templates[viz.id] = viz
        self.templates[agy.id] = agy
        self.templates[wt.id] = wt
        cc = TemplatePreset(
            id="tpl_claude_default",
            name="Claude Code Live Monitor",
            template_type="claude",
            accent_color="#D97757",
            title="CLAUDE CODE",
            update_interval_s=0.5,
        )
        self.templates[cc.id] = cc
        pl = TemplatePreset(
            id="tpl_planner_default",
            name="Daily Planner · Ember Dial",
            template_type="planner",
            accent_color="#E86C2C",
            title="TODAY",
            update_interval_s=0.5,
        )
        self.templates[pl.id] = pl

    def _seed_defaults(self) -> None:
        self.settings = StudioSettings()
        self.assets = {}
        self.templates = {}
        self.playlist = []
        self._seed_default_templates()

        # Copy existing default_anim.gif into library if present
        default_gif = self.project_root / "assets" / "default_anim.gif"
        if default_gif.exists():
            asset = self.import_media(default_gif, display_name="Demo: Neon Orb", is_builtin=True)
            self.playlist.append(
                PlaylistItem(
                    id=f"pl_{uuid.uuid4().hex[:8]}",
                    kind="media",
                    ref_id=asset.id,
                    name=asset.name,
                    enabled=True,
                    advance_mode="loops",
                    loop_count=3,
                    duration_s=10.0,
                    orientation="global",
                    zone_preset="balanced_160",
                    fps_cap=16,
                    show_status_bar=True,
                )
            )

        # Add starter HUD & Clock items to the queue so cycling works right away
        self.playlist.append(
            PlaylistItem(
                id=f"pl_{uuid.uuid4().hex[:8]}",
                kind="template",
                ref_id="tpl_hud_default",
                name="RTX System HUD",
                enabled=True,
                advance_mode="seconds",
                duration_s=12.0,
                orientation="global",
            )
        )
        self.playlist.append(
            PlaylistItem(
                id=f"pl_{uuid.uuid4().hex[:8]}",
                kind="template",
                ref_id="tpl_clock_default",
                name="Minimal Neon Clock",
                enabled=True,
                advance_mode="seconds",
                duration_s=8.0,
                orientation="global",
            )
        )

    def save(self) -> None:
        payload = {
            "version": 1,
            "settings": asdict(self.settings),
            "assets": [asdict(a) for a in self.assets.values()],
            "templates": [asdict(t) for t in self.templates.values()],
            "playlist": [asdict(p) for p in self.playlist],
        }
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def import_media(
        self,
        source_path: Path,
        *,
        display_name: Optional[str] = None,
        is_builtin: bool = False,
    ) -> MediaAsset:
        """Copy a user video/GIF/image into the managed library and probe its metadata + thumbnail."""
        from .media_cache import probe_media_and_thumbnail

        src = Path(source_path)
        if not src.exists():
            raise FileNotFoundError(f"Media file not found: {src}")
        ext = src.suffix.lower()
        if ext not in SUPPORTED_MEDIA_EXTS:
            raise ValueError(
                f"Unsupported file format '{ext}'. Supported: {', '.join(sorted(SUPPORTED_MEDIA_EXTS))}"
            )

        existing = self.find_duplicate_asset(src)
        if existing is not None:
            logger.info("Skipped duplicate import '%s' (identical to library asset '%s')", src.name, existing.name)
            return existing

        asset_id = f"med_{uuid.uuid4().hex[:10]}"
        dest_filename = f"{asset_id}{ext}"
        dest_path = self.library_dir / dest_filename
        shutil.copy2(src, dest_path)

        if ext in SUPPORTED_VIDEO_EXTS:
            mtype = "video"
        elif ext in SUPPORTED_ANIM_EXTS:
            mtype = "gif"
        else:
            mtype = "image"

        meta = probe_media_and_thumbnail(dest_path, self.thumbnail_path(asset_id))
        asset = MediaAsset(
            id=asset_id,
            name=display_name or src.stem,
            filename=dest_filename,
            media_type=mtype,
            width=meta["width"],
            height=meta["height"],
            frame_count=meta["frame_count"],
            duration_s=meta["duration_s"],
            file_size_bytes=dest_path.stat().st_size,
            is_builtin=is_builtin,
        )
        self.assets[asset.id] = asset
        self.save()
        logger.info("Imported media '%s' -> %s (%s)", asset.name, dest_filename, mtype)
        return asset

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def find_duplicate_asset(self, source_path: Path) -> Optional[MediaAsset]:
        """Return an existing library asset byte-identical to `source_path` (size pre-filter, then SHA-256)."""
        try:
            size = source_path.stat().st_size
        except OSError:
            return None
        candidates = [
            a for a in self.assets.values()
            if a.file_size_bytes == size and self.asset_path(a).exists()
        ]
        if not candidates:
            return None
        src_hash = self._file_sha256(source_path)
        for a in candidates:
            try:
                if self._file_sha256(self.asset_path(a)) == src_hash:
                    return a
            except OSError:
                continue
        return None

    def delete_media(self, asset_id: str) -> None:
        asset = self.assets.pop(asset_id, None)
        if asset is not None:
            p = self.asset_path(asset)
            if p.exists():
                p.unlink(missing_ok=True)
            tp = self.thumbnail_path(asset_id)
            if tp.exists():
                tp.unlink(missing_ok=True)
        # Also drop playlist entries pointing to deleted media
        self.playlist = [
            it for it in self.playlist if not (it.kind == "media" and it.ref_id == asset_id)
        ]
        self.save()

    def add_playlist_media(self, asset_id: str, **overrides: Any) -> PlaylistItem:
        asset = self.assets[asset_id]
        default_mode = "loops" if asset.media_type in ("video", "gif") else "seconds"
        item = PlaylistItem(
            id=f"pl_{uuid.uuid4().hex[:8]}",
            kind="media",
            ref_id=asset.id,
            name=asset.name,
            advance_mode=str(overrides.get("advance_mode", default_mode)),
            duration_s=float(overrides.get("duration_s", 12.0)),
            loop_count=int(overrides.get("loop_count", 2)),
            orientation=str(overrides.get("orientation", "global")),
            zone_preset=str(overrides.get("zone_preset", "balanced_160")),
            fit_mode=str(overrides.get("fit_mode", "contain")),
            fps_cap=int(overrides.get("fps_cap", 15)),
            show_status_bar=bool(overrides.get("show_status_bar", True)),
        )
        self.playlist.append(item)
        self.save()
        return item

    def add_playlist_template(self, template_id: str, **overrides: Any) -> PlaylistItem:
        tpl = self.templates[template_id]
        item = PlaylistItem(
            id=f"pl_{uuid.uuid4().hex[:8]}",
            kind="template",
            ref_id=tpl.id,
            name=tpl.name,
            advance_mode=str(overrides.get("advance_mode", "seconds")),
            duration_s=float(overrides.get("duration_s", 12.0)),
            orientation=str(overrides.get("orientation", "global")),
        )
        self.playlist.append(item)
        self.save()
        return item

    def save_template(self, preset: TemplatePreset) -> None:
        self.templates[preset.id] = preset
        # Keep playlist item display names in sync if unchanged
        for it in self.playlist:
            if it.kind == "template" and it.ref_id == preset.id:
                it.name = preset.name
        self.save()

    def delete_template(self, template_id: str) -> None:
        if len(self.templates) <= 1:
            return
        self.templates.pop(template_id, None)
        self.playlist = [
            it for it in self.playlist if not (it.kind == "template" and it.ref_id == template_id)
        ]
        self.save()

    def disk_usage_bytes(self) -> int:
        total = 0
        for folder in (self.library_dir, self.thumbs_dir):
            for p in folder.rglob("*"):
                if p.is_file():
                    total += p.stat().st_size
        return total
