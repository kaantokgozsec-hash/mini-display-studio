"""Base scene interface, monospace font helper, and dynamic scene plugin manager."""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Type

from PIL import Image, ImageFont

from renderer.dirty_rect import DirtyRectRenderer
from .telemetry import SystemTelemetry

logger = logging.getLogger(__name__)

_WIN_MONO_FONTS = (
    "C:/Windows/Fonts/CascadiaMono.ttf",
    "C:/Windows/Fonts/consolab.ttf",
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/lucon.ttf",
    "C:/Windows/Fonts/courbd.ttf",
    "C:/Windows/Fonts/cour.ttf",
)

_WIN_MONO_BOLD_FONTS = (
    "C:/Windows/Fonts/consolab.ttf",
    "C:/Windows/Fonts/CascadiaMono.ttf",
    "C:/Windows/Fonts/courbd.ttf",
    "C:/Windows/Fonts/consola.ttf",
)


@lru_cache(maxsize=64)
def load_mono_font(
    size: int,
    *,
    bold: bool = False,
    font_path: Optional[str] = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp monospace TTF font with cached lookup and safe fallback."""
    candidates: List[str] = []
    if font_path:
        candidates.append(font_path)
    candidates.extend(_WIN_MONO_BOLD_FONTS if bold else _WIN_MONO_FONTS)

    for candidate in candidates:
        p = Path(candidate)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


class BaseScene(ABC):
    """Plugin interface for all display scenes.

    To create a new custom screen, drop a `.py` file inside `scenes/` defining
    a subclass of `BaseScene` with a unique `scene_id`.
    """

    scene_id: str = ""
    display_name: str = "Unnamed Scene"
    target_fps: float = 10.0

    def __init__(
        self,
        width: int,
        height: int,
        config: Dict[str, Any],
        project_root: Path,
        telemetry: SystemTelemetry,
    ) -> None:
        self.width = width
        self.height = height
        self.config = config
        self.project_root = project_root
        self.telemetry = telemetry

    def on_enter(self) -> None:
        """Called when the scene becomes active or after display reconnect."""

    def on_exit(self) -> None:
        """Called when switching away from this scene."""

    @abstractmethod
    def draw_static_base(self, canvas: Image.Image) -> None:
        """Draw the static base layer into `canvas` (called once on connect / switch)."""

    @abstractmethod
    def update(
        self,
        canvas: Image.Image,
        renderer: DirtyRectRenderer,
        now: float,
    ) -> None:
        """Update only dynamic zones/widgets on each render tick."""


class SceneManager:
    """Discovers, instantiates, and switches between BaseScene plugins."""

    def __init__(
        self,
        width: int,
        height: int,
        scenes_config: Dict[str, Any],
        project_root: Path,
        telemetry: SystemTelemetry,
        *,
        max_fps: float = 24.0,
    ) -> None:
        self.width = width
        self.height = height
        self.scenes_config = scenes_config
        self.project_root = project_root
        self.telemetry = telemetry
        self.max_fps = max_fps

        self._scenes: Dict[str, BaseScene] = {}
        self._order: List[str] = []
        self._active_id: Optional[str] = None

        self._discover_and_load()

    def _discover_and_load(self) -> None:
        scenes_pkg = importlib.import_module("scenes")
        pkg_paths = getattr(scenes_pkg, "__path__", [])
        discovered: Dict[str, Type[BaseScene]] = {}

        for mod_info in pkgutil.iter_modules(pkg_paths):
            if mod_info.name.startswith("_") or mod_info.name in {"base", "telemetry"}:
                continue
            mod = importlib.import_module(f"scenes.{mod_info.name}")
            for _, obj in inspect.getmembers(mod, inspect.isclass):
                if (
                    issubclass(obj, BaseScene)
                    and obj is not BaseScene
                    and bool(getattr(obj, "scene_id", ""))
                ):
                    discovered[obj.scene_id] = obj

        # Stable preferred ordering: lid, hud, then any user-dropped custom plugins alphabetically
        preferred = ["lid", "hud"]
        ordered_ids = [sid for sid in preferred if sid in discovered] + sorted(
            sid for sid in discovered if sid not in preferred
        )

        for sid in ordered_ids:
            cls = discovered[sid]
            cfg = dict(self.scenes_config.get(sid, {}) or {})
            cfg.setdefault("max_fps", self.max_fps)
            instance = cls(
                width=self.width,
                height=self.height,
                config=cfg,
                project_root=self.project_root,
                telemetry=self.telemetry,
            )
            self._scenes[sid] = instance
            self._order.append(sid)
            logger.info("Loaded scene plugin: '%s' (%s)", sid, instance.display_name)

        default_id = str(self.scenes_config.get("default", "lid")).lower()
        if default_id in self._scenes:
            self._active_id = default_id
        elif self._order:
            self._active_id = self._order[0]

    @property
    def scene_ids(self) -> List[str]:
        return list(self._order)

    @property
    def active_id(self) -> str:
        if self._active_id is None:
            raise RuntimeError("No scenes registered")
        return self._active_id

    @property
    def active_scene(self) -> BaseScene:
        return self._scenes[self.active_id]

    def get_scene(self, scene_id: str) -> BaseScene:
        return self._scenes[scene_id]

    def switch_to(self, scene_id: str) -> BaseScene:
        if scene_id not in self._scenes:
            raise KeyError(f"Unknown scene_id: {scene_id}")
        if self._active_id is not None and self._active_id != scene_id:
            self._scenes[self._active_id].on_exit()
        self._active_id = scene_id
        scene = self._scenes[scene_id]
        scene.on_enter()
        logger.info("Switched active scene -> %s (%s)", scene_id, scene.display_name)
        return scene

    def cycle_next(self) -> BaseScene:
        if not self._order:
            raise RuntimeError("No scenes available")
        idx = self._order.index(self.active_id)
        next_id = self._order[(idx + 1) % len(self._order)]
        return self.switch_to(next_id)
