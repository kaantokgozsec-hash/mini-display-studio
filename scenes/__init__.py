"""Modular scene plugin system with built-in Lid Mode and HUD Mode."""

from .base import BaseScene, SceneManager, load_mono_font
from .hud_mode import HudModeScene
from .lid_mode import LidModeScene
from .telemetry import SystemStats, SystemTelemetry

__all__ = [
    "BaseScene",
    "HudModeScene",
    "LidModeScene",
    "SceneManager",
    "SystemStats",
    "SystemTelemetry",
    "load_mono_font",
]
