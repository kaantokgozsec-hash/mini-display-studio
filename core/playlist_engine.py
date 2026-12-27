"""Real-time playlist streaming engine with auto-reconnect, dirty-rect updates, tray, and hotkeys."""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from driver.connection import DetectedDevice, DisplayConnection
from driver.protocols import BaseDisplayProtocol
from driver.rgb565 import logical_dimensions, normalize_rotation
from renderer.dirty_rect import DirtyRect, DirtyRectRenderer
from scenes.antigravity_hud import CLAUDE_THEME, AntigravityHudRenderer
from scenes.base import load_mono_font
from scenes.checklist_screen import ChecklistRenderer
from scenes.claude_sessions import ClaudeSessionsRenderer
from scenes.cinema import CinemaPlayer, story_for_day
from scenes.mode_wheel import BG as WHEEL_BG, ModeWheelRenderer
from scenes.planner_screen import PlannerRenderer, resolve_theme
from scenes.token_screen import BG as TOKENS_BG, TokenScreenRenderer
from scenes.token_war import BG as WAR_BG, FPS as WAR_FPS, TokenWarRenderer, war_stats
from scenes.stories import STORY_BY_ID
from scenes.telemetry import SystemTelemetry
from scenes.templates import (
    HardwareNeonVisualizer,
    render_template_base,
    render_template_dynamic,
)
from scenes.warthunder_mfd import (
    EwBezelAnimator,
    KillHypeRenderer,
    WarThunderMapRenderer,
    WarThunderMfdRenderer,
)

from .antigravity_watcher import AgySnapshot, AgyState, AntigravityWatcher
from .checklist import Checklist
from .claude_watcher import ClaudeCodeWatcher, ClaudeMultiWatcher, SessionCard
from .hotkeys import InputService
from .mode_menu import BY_KEY as MODE_BY_KEY, ModeMenu, normalize_mode
from .token_usage import AntigravityLedger, CodexLedger, TokenLedger
from .notifier import Notifier
from .planner import PlannerStore, fmt_hhmm
from .media_cache import BakedClip, MediaMemoryManager, load_backdrop_image
from .warthunder_client import (
    EwWarningState,
    RadarScopeIsolator,
    RwrWarningDetector,
    WarThunderHudMsgClient,
    WarThunderMapClient,
    WarThunderTelemetryClient,
    WtKillEvent,
    WtTelemetry,
    render_sim_rectangular_radar,
)
from .storage import PlaylistItem, StudioStorage, TemplatePreset, resolve_zone_size

logger = logging.getLogger("mini_display.engine")


@dataclass(frozen=True)
class EngineSnapshot:
    connected: bool
    port: str
    protocol: str
    rotation: int
    brightness: int
    paused: bool
    active_item_id: Optional[str]
    active_item_name: str
    progress_label: str
    progress_ratio: float
    measured_fps: float
    tx_kbps: float
    ram_used_mb: float
    ram_max_mb: int
    status_message: str
    agy_state: str = "offline"
    agy_takeover_active: bool = False
    agy_focus: str = ""
    claude_state: str = "offline"
    agent_source: str = "agy"
    wt_status: str = "offline"
    wt_takeover_active: bool = False
    wt_vehicle: str = ""
    wt_active_view: str = "radar"
    wt_army: str = "air"
    wt_alert_kind: str = "clear"
    wt_alert_label: str = ""


def make_tray_icon_image(connected: bool) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (10, 4, 54, 60),
        radius=8,
        fill=(22, 22, 26, 255),
        outline=(68, 68, 78, 255),
        width=3,
    )
    screen_outline = (232, 108, 44, 255) if connected else (210, 145, 45, 255)
    draw.rounded_rectangle(
        (16, 11, 48, 49),
        radius=4,
        fill=(10, 10, 12, 255),
        outline=screen_outline,
        width=2,
    )
    bar_col = (236, 236, 240, 255) if connected else (224, 164, 59, 255)
    draw.rectangle((22, 30, 27, 43), fill=bar_col)
    draw.rectangle((30, 22, 35, 43), fill=bar_col)
    draw.rectangle((38, 17, 43, 43), fill=(232, 108, 44, 255) if connected else bar_col)
    led_col = (52, 204, 128, 255) if connected else (218, 86, 96, 255)
    draw.ellipse((29, 52, 35, 58), fill=led_col)
    return img


class PlaylistEngine:
    """Runs the playlist timeline, dirty-rect USB streaming, System Tray, and global hotkeys."""

    def __init__(
        self,
        storage: StudioStorage,
        *,
        on_open_ui: Optional[Callable[[], None]] = None,
        on_exit_app: Optional[Callable[[], None]] = None,
    ) -> None:
        self.storage = storage
        self._on_open_ui = on_open_ui
        self._on_exit_app = on_exit_app

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        s = storage.settings
        self.telemetry = SystemTelemetry(min_interval_s=0.5)
        self.memory = MediaMemoryManager(
            max_ram_mb=s.max_ram_cache_mb,
            max_video_frames=s.max_video_frames,
        )

        self.connection = DisplayConnection(
            width=320,
            height=480,
            protocol_name=s.protocol,
            baudrate=s.baudrate,
            port_override=s.port,
            brightness=s.brightness,
            rotation=s.rotation,
            reconnect_interval_s=s.reconnect_interval_s,
            on_connected=self._on_connected,
            on_disconnected=self._on_disconnected,
        )
        self.renderer = DirtyRectRenderer(self.connection, merge_ratio=1.30, padding=0)

        # Playback state
        self._paused: bool = False
        self._active_item_id: Optional[str] = None
        self._item_started_ts: float = time.monotonic()
        self._needs_base_draw: bool = True
        self._active_clip: Optional[BakedClip] = None
        self._active_clip_pos: Tuple[int, int] = (0, 0)
        self._clip_frame_idx: int = 0
        self._clip_next_ts: float = 0.0
        self._clip_loops_done: int = 0
        self._last_template_key: Optional[Tuple[Any, ...]] = None
        self._last_template_ts: float = 0.0
        self._last_status_bar_text: str = ""
        self._last_status_bar_ts: float = 0.0
        self._font_status = load_mono_font(13, bold=False)
        self._visualizer = HardwareNeonVisualizer()
        self._active_backdrop_key: Optional[Tuple[Any, ...]] = None
        self._active_backdrop_img: Optional[Image.Image] = None

        # Antigravity live auto-monitor & HUD
        self.antigravity = AntigravityWatcher(done_hold_s=s.antigravity_done_hold_s)
        self._agy_hud = AntigravityHudRenderer()
        self._agy_snap: AgySnapshot = AgySnapshot(state=AgyState.OFFLINE, process_running=False)
        self._agy_takeover_active: bool = False
        self._agy_last_poll_ts: float = 0.0
        self._agy_last_done_seq: int = 0
        self._agy_last_content_key: Optional[Tuple[Any, ...]] = None
        self._agy_last_scan_ts: float = 0.0

        # Claude Code live auto-monitor (zero-token transcript tail). Shares the agent takeover slot
        # with Antigravity; `_agent_source` says which agent's HUD owns the screen.
        self.claude = ClaudeCodeWatcher(done_hold_s=s.antigravity_done_hold_s)
        self._claude_hud = AntigravityHudRenderer(CLAUDE_THEME)
        self._claude_snap: AgySnapshot = AgySnapshot(state=AgyState.OFFLINE, process_running=False)
        self._claude_last_done_seq: int = 0
        self._agent_source: str = "agy"
        # Several Claude sessions at once: up to 6 slots on one screen when 2+ are live
        self.claude_multi = ClaudeMultiWatcher(done_hold_s=s.antigravity_done_hold_s)
        self._claude_cards: Tuple[SessionCard, ...] = ()
        self._claude_card_done: Dict[str, int] = {}
        self._claude_multi_ts: float = 0.0
        self._sessions_renderer = ClaudeSessionsRenderer()
        self._agent_drawn_source: Optional[str] = None

        # Daily planner (data/planner.json) + Ember Dial screen + task-start alerts
        self.planner = PlannerStore(storage.data_dir)
        self._planner_renderer = PlannerRenderer()
        self._planner_last_key: Optional[Tuple[Any, ...]] = None
        self._planner_face: str = "memento"
        self._planner_streak: Tuple[str, int] = ("", 0)
        self._planner_alert_until: float = 0.0
        self._planner_alert_title: str = ""
        self._planner_alerted: set = set()
        self._planner_alert_shown: bool = False
        self._planner_last_alert_check: float = 0.0
        self._planner_events_day: str = ""

        # Mini movies (stories) + toast notifications
        self._cinema = CinemaPlayer()
        self._story_key: Optional[Tuple[Any, ...]] = None
        self._story_shown: bool = False
        self._story_offset: int = 0
        self._stories_played: set = set()
        self._notified: set = set()
        self.notifier = Notifier(on_action=self._on_toast_action)
        self.notifier.enabled = self.planner.config.notifications
        self._last_media_ts: float = time.monotonic()

        # On-screen checklist (Up+Down opens it) and Windows hotkeys (RegisterHotKey + arrow hook)
        self._checklist = Checklist(self.planner)
        self._checklist_renderer = ChecklistRenderer()
        self._checklist_shown: bool = False
        self._checklist_key: Optional[Tuple[Any, ...]] = None
        self._checklist_habit: Tuple[Any, int] = (None, 0)
        self.input = InputService(on_hotkey=self._on_hotkey, on_nav=self._on_nav)

        # Up+Down selector (screen-mode lock) + daily token tracker
        self._menu = ModeMenu()
        self._wheel = ModeWheelRenderer()
        self._menu_key: Optional[Tuple[Any, ...]] = None
        self.tokens = TokenLedger()
        self.token_ledgers = {"tokens": self.tokens, "tokens_agy": AntigravityLedger(), "tokens_gpt": CodexLedger()}
        self._token_renderers = {k: TokenScreenRenderer(k) for k in self.token_ledgers}
        self._war_renderer = TokenWarRenderer()
        self._token_key: Optional[Tuple[Any, ...]] = None
        self._scene: str = ""

        # War Thunder official 8111 telemetry + /hudmsg damage feed + radar / tactical map MFD + EW strobes
        self.wt_client = WarThunderTelemetryClient()
        self.wt_map_client = WarThunderMapClient()
        self.wt_hudmsg = WarThunderHudMsgClient()
        self.wt_radar = RadarScopeIsolator()
        self.wt_rwr = RwrWarningDetector(self.wt_radar)
        self._wt_mfd = WarThunderMfdRenderer()
        self._wt_map_renderer = WarThunderMapRenderer()
        self._wt_bezel = EwBezelAnimator()
        self._wt_kill_hype = KillHypeRenderer()
        self._wt_tel: WtTelemetry = WtTelemetry()
        self._wt_alert: EwWarningState = EwWarningState()
        self._wt_active_kill: Optional[WtKillEvent] = None
        self._wt_kill_until: float = 0.0
        self._wt_kill_duration_s: float = 2.6
        self._wt_kill_needs_base: bool = False
        self._wt_kill_temp_preview: bool = False
        self._wt_test_kill_streak: int = 0
        self._wt_test_alert: Optional[EwWarningState] = None
        self._wt_test_until: float = 0.0
        self._wt_test_temp_preview: bool = False
        self._wt_pulse_bright_active: bool = False
        self._wt_last_pulse_bright: int = -1
        self._wt_takeover_active: bool = False
        self._wt_preview_view: Optional[str] = None  # None | "radar" | "map"
        self._wt_manual_override: Optional[str] = None  # None | "radar" | "map"
        self._wt_active_view: str = "radar"  # "radar" | "map"
        self._wt_rendered_view: Optional[str] = None
        self._wt_rendered_army: Optional[str] = None
        self._wt_last_army: str = ""
        self._wt_last_tel_key: Optional[Tuple[Any, ...]] = None
        self._wt_last_scope_ts: float = 0.0
        self._wt_last_map_ts: float = 0.0

        # Live preview + metrics
        self._preview_lock = threading.Lock()
        self._canvas: Image.Image = Image.new(
            "RGB",
            logical_dimensions(320, 480, s.rotation),
            (0, 0, 0),
        )
        self._preview_version: int = 0
        self._frame_times: List[float] = []
        self._measured_fps: float = 0.0
        self._status_message: str = "Starting..."

        self._render_thread: Optional[threading.Thread] = None
        self._tray_icon: Any = None
        self._tray_thread: Optional[threading.Thread] = None

    # ---- Connection hooks ----

    def _on_connected(self, device: DetectedDevice, protocol: BaseDisplayProtocol) -> None:
        with self._lock:
            self._status_message = f"Connected: {device.port} ({protocol.name})"
            self._needs_base_draw = True
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def _on_disconnected(self, reason: str) -> None:
        with self._lock:
            self._status_message = "Searching for USB display..."
            self._needs_base_draw = True
            self.renderer.invalidate()
        self._update_tray()

    # ---- Thread-safe UI & tray controls ----

    def start(self, *, enable_tray: bool = True) -> None:
        if self._render_thread is not None and self._render_thread.is_alive():
            return
        self._stop_event.clear()
        self._start_hotkeys()
        for led in self.token_ledgers.values():
            led.start()
        self._render_thread = threading.Thread(
            target=self._render_loop,
            name="studio-display-engine",
            daemon=True,
        )
        self._render_thread.start()
        if enable_tray:
            self._start_tray_thread()

    def is_alive(self) -> bool:
        return self._stop_event.is_set() or (self._render_thread is not None and self._render_thread.is_alive())

    def restart_render_loop(self) -> None:
        """Watchdog hook: bring the render thread back if it ever died."""
        if self._stop_event.is_set():
            return
        self._render_thread = threading.Thread(target=self._render_loop, name="studio-display-engine", daemon=True)
        self._render_thread.start()

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        self._wake_event.set()
        self._stop_hotkeys()
        for led in self.token_ledgers.values():
            led.stop()
        if self._render_thread is not None and self._render_thread.is_alive():
            self._render_thread.join(timeout=3.0)
        self._restore_user_brightness_locked()
        self.connection.disconnect(
            turn_off=self.storage.settings.turn_off_on_exit,
            reason="shutdown",
        )
        self.wt_radar.close_all()
        self.telemetry.shutdown()
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:  # noqa: BLE001
                pass
            self._tray_icon = None

    def set_rotation(self, rotation: int) -> None:
        rot = normalize_rotation(rotation)
        with self._lock:
            self.storage.settings.rotation = rot
            self.storage.save()
            self._needs_base_draw = True
            self._active_clip = None
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def flip_180(self) -> None:
        cur = self.storage.settings.rotation
        self.set_rotation((cur + 180) % 360)

    def toggle_vertical_horizontal(self) -> None:
        cur = self.storage.settings.rotation
        self.set_rotation(90 if cur in (0, 180) else 0)

    def set_brightness(self, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        self.storage.settings.brightness = pct
        self.storage.save()
        self.connection.set_brightness(pct)
        self._update_tray()

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)
            if not self._paused:
                self._item_started_ts = time.monotonic()
                self._clip_next_ts = 0.0
        self._wake_event.set()
        self._update_tray()

    def toggle_pause(self) -> None:
        self.set_paused(not self._paused)

    def force_redraw(self) -> None:
        with self._lock:
            self._needs_base_draw = True
            self.renderer.invalidate()
        self._wake_event.set()

    def notify_playlist_changed(self) -> None:
        with self._lock:
            self._active_clip = None
            self._needs_base_draw = True
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def play_item_by_id(self, item_id: str) -> None:
        with self._lock:
            self._select_item_locked(item_id)
        self._wake_event.set()
        self._update_tray()

    def next_item(self) -> None:
        with self._lock:
            enabled = self._enabled_items_locked()
            if not enabled:
                return
            ids = [it.id for it in enabled]
            if self._active_item_id in ids:
                idx = (ids.index(self._active_item_id) + 1) % len(ids)
            else:
                idx = 0
            self._select_item_locked(ids[idx])
        self._wake_event.set()
        self._update_tray()

    def prev_item(self) -> None:
        with self._lock:
            enabled = self._enabled_items_locked()
            if not enabled:
                return
            ids = [it.id for it in enabled]
            if self._active_item_id in ids:
                idx = (ids.index(self._active_item_id) - 1) % len(ids)
            else:
                idx = 0
            self._select_item_locked(ids[idx])
        self._wake_event.set()
        self._update_tray()

    def apply_settings(self) -> None:
        s = self.storage.settings
        self.input.configure(self._hotkey_specs(), nav=self.planner.config.checklist_keys)
        self.memory.set_limits(s.max_ram_cache_mb, s.max_video_frames)
        self.antigravity.set_done_hold_s(s.antigravity_done_hold_s)
        self.claude.set_done_hold_s(s.antigravity_done_hold_s)
        self.connection.set_protocol_name(s.protocol)
        self.connection.port_override = s.port
        self.connection.reconnect_interval_s = s.reconnect_interval_s
        self._agy_last_content_key = None
        self.force_redraw()

    def set_antigravity_auto_takeover(self, enabled: bool) -> None:
        with self._lock:
            self.storage.settings.antigravity_auto_takeover = bool(enabled)
            self.storage.save()
            if not enabled and self._agy_takeover_active:
                self._agy_takeover_active = False
                self._needs_base_draw = True
                self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def set_claude_auto_takeover(self, enabled: bool) -> None:
        with self._lock:
            self.storage.settings.claude_auto_takeover = bool(enabled)
            self.storage.save()
            if not enabled and self._agy_takeover_active and self._agent_source == "claude":
                self._agy_takeover_active = False
                self._needs_base_draw = True
                self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    # ---- Agent (Antigravity / Claude Code) helpers ----

    def _agent_snap(self, source: str) -> AgySnapshot:
        return self._claude_snap if source == "claude" else self._agy_snap

    def _agent_hud(self, source: str) -> AntigravityHudRenderer:
        return self._claude_hud if source == "claude" else self._agy_hud

    def _pick_agent_source_locked(self) -> Optional[str]:
        """Choose which agent HUD should take over: WORKING beats DONE, newest activity wins, no flapping."""
        s = self.storage.settings
        live = (AgyState.WORKING, AgyState.DONE)
        cands = {}
        if s.antigravity_auto_takeover and self._agy_snap.state in live:
            cands["agy"] = self._agy_snap
        if s.claude_auto_takeover:
            live_cards = [c.snap for c in self._claude_cards if c.snap.state in live]
            if self._claude_snap.state in live:
                cands["claude"] = self._claude_snap
            elif live_cards:
                cands["claude"] = max(live_cards, key=lambda sn: (sn.state == AgyState.WORKING, sn.last_event_ts))
        if not cands:
            return None
        cur = self._agent_source if self._agy_takeover_active else None
        if cur in cands:
            others_working = any(
                src != cur and sn.state == AgyState.WORKING for src, sn in cands.items()
            )
            if cands[cur].state == AgyState.WORKING or not others_working:
                return cur
        return max(
            cands.items(),
            key=lambda kv: (kv[1].state == AgyState.WORKING, kv[1].last_event_ts),
        )[0]

    def set_wt_auto_takeover(self, enabled: bool) -> None:
        with self._lock:
            self.storage.settings.wt_auto_takeover = bool(enabled)
            self.storage.save()
            if not enabled and self._wt_takeover_active and self._wt_preview_view is None:
                self._wt_takeover_active = False
                self._needs_base_draw = True
                self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def set_wt_preview_mode(self, enabled: bool) -> None:
        """Backward-compatible helper to toggle FCR Radar SIM preview."""
        self.set_wt_preview_view("radar" if enabled else None)

    def set_wt_preview_view(self, view: Optional[str]) -> None:
        """Temporarily show War Thunder MFD preview ('radar', 'map', or None to stop)."""
        norm = view if view in ("radar", "map") else None
        with self._lock:
            self._wt_preview_view = norm
            self._wt_manual_override = None
            self._needs_base_draw = True
            self._wt_last_tel_key = None
            self._wt_rendered_view = None
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def set_wt_view_mode(self, mode: str) -> None:
        """Set War Thunder view policy: 'auto' (Air=Radar / Tank=Map), 'radar', or 'map'."""
        if mode not in ("auto", "radar", "map"):
            return
        with self._lock:
            self.storage.settings.wt_view_mode = mode
            self.storage.save()
            self._wt_manual_override = None
            self._needs_base_draw = True
            self._wt_last_tel_key = None
            self._wt_rendered_view = None
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def set_wt_map_options(
        self,
        *,
        zoom_mode: Optional[str] = None,
        show_grid: Optional[bool] = None,
    ) -> None:
        with self._lock:
            if zoom_mode in ("zone", "full"):
                self.storage.settings.wt_map_zoom = zoom_mode
            if show_grid is not None:
                self.storage.settings.wt_map_show_grid = bool(show_grid)
            self.storage.save()
            self._wt_map_renderer.reset_cache()
            self._needs_base_draw = True
            self._wt_last_tel_key = None
            self.renderer.invalidate()
        self._wake_event.set()
        self._update_tray()

    def toggle_wt_view(self) -> None:
        """Global hotkey (Ctrl+Alt+M) & UI toggle: flip instantly between Radar FCR and Tactical Map."""
        with self._lock:
            current = self._resolve_wt_view_locked(self._wt_tel)
            new_view = "map" if current == "radar" else "radar"
            self._wt_manual_override = new_view
            self._wt_active_view = new_view
            if self._wt_preview_view is not None:
                self._wt_preview_view = new_view
            self._needs_base_draw = True
            self._wt_last_tel_key = None
            self._wt_rendered_view = None
            self.renderer.invalidate()
            logger.info("War Thunder MFD view toggled -> %s", new_view.upper())
        self._wake_event.set()
        self._update_tray()

    @staticmethod
    def _play_kill_chime(streak: int = 1) -> None:
        """Crisp ascending victory triad (pitch escalates on Double/Triple/Multi kills)."""
        def _beep() -> None:
            try:
                import winsound

                shift = min(3, max(0, streak - 1)) * 110
                winsound.Beep(660 + shift, 55)
                winsound.Beep(880 + shift, 60)
                winsound.Beep(1320 + shift, 110)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_beep, name="wt-kill-chime", daemon=True).start()

    def _activate_kill_hype_locked(self, kill: WtKillEvent, now: float, *, temp_preview: bool = False) -> None:
        is_new_kill = self._wt_active_kill is None or self._wt_active_kill.seq != kill.seq
        self._wt_active_kill = kill
        self._wt_kill_duration_s = 5.0 if kill.streak >= 2 else 4.5
        self._wt_kill_until = now + self._wt_kill_duration_s
        self._wt_kill_needs_base = True
        self._wt_kill_hype.reset()
        if temp_preview and not self._wt_tel.in_match and self._wt_preview_view is None:
            self._wt_preview_view = "map"
            self._wt_kill_temp_preview = True
        if is_new_kill and self.storage.settings.wt_kill_hype_sound:
            self._play_kill_chime(kill.streak)

    def trigger_wt_kill_hype_test(self) -> None:
        """Fire a live escalating TARGET DESTROYED celebration on the 3.5" screen (x1 -> x2 -> x3 -> x4!)."""
        demo_targets = [
            ("M1A2 SEP", "AcesHigh_99", False, "FIRST STRIKE!"),
            ("LEOPARD 2A7V", "PanzerAss", False, "DOUBLE STRIKE!"),
            ("SU-27SM", "FlankerZero", True, "TRIPLE STRIKE!"),
            ("STRV 122B+", "NordicWolf", False, "GOD MODE!"),
        ]
        now = time.monotonic()
        with self._lock:
            self._wt_test_kill_streak = (self._wt_test_kill_streak % 4) + 1
            st = self._wt_test_kill_streak
            vveh, vname, is_air, award = demo_targets[st - 1]
            kill = WtKillEvent(
                seq=int(now * 1000),
                is_air_kill=is_air,
                victim_vehicle=vveh,
                victim_name=vname,
                killer_vehicle="T-72B3 ARENA" if not is_air else "F-16C BLK50",
                streak=st,
                award=award,
                timestamp=now,
                is_test=True,
            )
            self._activate_kill_hype_locked(kill, now, temp_preview=True)
        self._wake_event.set()

    def trigger_wt_ew_test(self, kind: str, duration_s: float = 4.5) -> None:
        """Fire a live 4.5s hardware bezel strobe & alert banner test directly on the 3.5" screen."""
        presets = {
            "launch": EwWarningState("launch", 3, "MISSILE LAUNCH", "MISSILE LAUNCH · DEPLOY CMDS", is_test=True),
            "lws": EwWarningState("lws", 3, "LASER · SMOKE", "LASER WARNING · POP SMOKE", is_test=True),
            "fire": EwWarningState("fire", 3, "ENGINE FIRE", "ENGINE ON FIRE · USE FPE", is_test=True),
            "crew_ko": EwWarningState("gunner_ko", 2, "GUNNER KO", "GUNNER KNOCKED OUT · REPLACING", is_test=True),
            "lock": EwWarningState("lock", 2, "RWR LOCK", "", is_test=True),
            "over_g": EwWarningState("over_g", 2, "OVER-G +9.2G", "", is_test=True),
            "bingo": EwWarningState("bingo", 1, "BINGO 10%", "BINGO FUEL · 10% REMAINING", is_test=True),
        }
        alert = presets.get(kind, presets["launch"])
        with self._lock:
            self._wt_test_alert = alert
            self._wt_test_until = time.monotonic() + max(1.5, float(duration_s))
            if not self._wt_tel.in_match and self._wt_preview_view is None:
                self._wt_preview_view = "map" if kind in ("lws", "crew_ko") else "radar"
                self._wt_test_temp_preview = True
                self._needs_base_draw = True
                self._wt_last_tel_key = None
                self._wt_rendered_view = None
                self.renderer.invalidate()
        self._wake_event.set()

    def _restore_user_brightness_locked(self) -> None:
        if self._wt_pulse_bright_active:
            self._wt_pulse_bright_active = False
            self._wt_last_pulse_bright = -1
            if self.connection.is_connected:
                self.connection.set_brightness(self.storage.settings.brightness)

    def _resolve_wt_view_locked(self, tel: WtTelemetry) -> str:
        if self._wt_manual_override in ("radar", "map"):
            return self._wt_manual_override
        if self._wt_preview_view in ("radar", "map"):
            return self._wt_preview_view
        mode = self.storage.settings.wt_view_mode
        if mode in ("radar", "map"):
            return mode
        # Auto mode: Ground vehicles -> Tactical Map, Aircraft -> FCR Radar
        return "map" if tel.army == "tank" else "radar"

    @staticmethod
    def _play_done_chime() -> None:
        def _beep() -> None:
            try:
                import winsound

                winsound.Beep(880, 90)
                winsound.Beep(1318, 130)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_beep, name="agy-done-chime", daemon=True).start()

    def get_preview_copy(self) -> Tuple[int, Image.Image]:
        with self._preview_lock:
            return self._preview_version, self._canvas.copy()

    def get_snapshot(self) -> EngineSnapshot:
        with self._lock:
            item = self._resolve_active_item_locked()
            now = time.monotonic()
            prog_label = "Idle"
            prog_ratio = 0.0
            if item is not None:
                if item.advance_mode == "forever":
                    prog_label = "Pinned (Forever)"
                    prog_ratio = 1.0
                elif item.advance_mode == "loops" and item.kind == "media":
                    cur_loop = min(item.loop_count, self._clip_loops_done + 1)
                    prog_label = f"Loop {cur_loop} / {item.loop_count}"
                    prog_ratio = min(1.0, self._clip_loops_done / max(1, item.loop_count))
                else:
                    elapsed = max(0.0, now - self._item_started_ts)
                    prog_label = f"{min(elapsed, item.duration_s):.1f}s / {item.duration_s:.0f}s"
                    prog_ratio = min(1.0, elapsed / max(0.5, item.duration_s))

            mem = self.memory.get_memory_report()
            port = self.connection.device.port if self.connection.device else "-"
            proto = self.connection.protocol.name if self.connection.protocol else self.storage.settings.protocol

            wt_status = (
                "in_match"
                if self._wt_tel.in_match
                else ("hangar" if self._wt_tel.server_online else "offline")
            )

            if self._wt_takeover_active:
                if self._wt_active_kill is not None and now < self._wt_kill_until:
                    k = self._wt_active_kill
                    hdr = "AIRCRAFT DESTROYED" if k.is_air_kill else "TARGET DESTROYED"
                    active_name = f"★ {hdr} ({k.victim_vehicle})"
                    prog_label = f"KILL x{k.streak}" + (f" • {k.award}" if k.award else "")
                    rem = max(0.0, self._wt_kill_until - now)
                    prog_ratio = min(1.0, rem / max(0.5, self._wt_kill_duration_s))
                else:
                    view_tag = "MAP" if self._wt_active_view == "map" else "FCR"
                    sim_veh = "LEOPARD SIM" if self._wt_active_view == "map" else "F-16C SIM"
                    veh = self._wt_tel.vehicle_name if self._wt_tel.in_match else sim_veh
                    active_name = f"WT {view_tag} ({veh})"
                    if self._wt_tel.in_match:
                        prog_label = "LIVE 8111 + TAC MAP" if self._wt_active_view == "map" else "LIVE 8111 + RADAR"
                    else:
                        prog_label = "SIM MAP PREVIEW" if self._wt_active_view == "map" else "SIM RADAR PREVIEW"
                    prog_ratio = 1.0
            elif self._scene == "menu":
                active_name = f"Mode selector · {self._menu.item.label}"
                prog_label = f"Keeps {MODE_BY_KEY[self.screen_mode].label} if idle"
                prog_ratio = self._menu.idle_left(now) / self._menu.IDLE_S
            elif self._checklist_shown:
                active_name = "Checklist on screen"
                prog_label = f"{self._checklist.waiting_count()} to answer"
                prog_ratio = 1.0
            elif self._scene in ("calendar", "claude", "tokens", "tokens_agy", "tokens_gpt", "tokens_war"):
                active_name = {"calendar": "Calendar (locked)", "claude": "Claude only (locked)",
                               "tokens": "Claude tokens (locked)", "tokens_agy": "Antigravity tokens (locked)",
                               "tokens_gpt": "Codex tokens (locked)", "tokens_war": "Token Wars (locked)"}[self._scene]
                led = self.token_ledgers.get(self._scene)
                prog_label = f"Today ${led.summary().usage.cost:.2f}" if led else "Screen mode"
                prog_ratio = 1.0
            elif self._agy_takeover_active:
                asnap = self._agent_snap(self._agent_source)
                agent_name = "Claude Code" if self._agent_source == "claude" else "Antigravity"
                active_name = f"{agent_name} ({asnap.state.value.upper()})"
                if asnap.state == AgyState.DONE:
                    prog_label = f"Done • {int(round(asnap.done_remaining_s))}s left"
                    prog_ratio = 1.0
                else:
                    prog_label = f"Live • {asnap.active_tool_label}"
                    total_st = len(asnap.steps)
                    done_st = sum(1 for st in asnap.steps if st.status == "done")
                    prog_ratio = (done_st / total_st) if total_st > 0 else 0.5
            elif self._story_shown and self._cinema.story is not None:
                active_name = f"Story · {self._cinema.story.title}"
                prog_label = "Mini movie"
                prog_ratio = 1.0
            elif self._planner_alert_shown:
                active_name = f"Planner · Starting: {self._planner_alert_title}"
                prog_label = "Task alert"
                prog_ratio = 1.0
            else:
                active_name = item.name if item else "(Playlist Empty)"

            return EngineSnapshot(
                connected=self.connection.is_connected,
                port=port,
                protocol=proto,
                rotation=self.connection.rotation,
                brightness=self.connection.brightness,
                paused=self._paused,
                active_item_id=item.id if item else None,
                active_item_name=active_name,
                progress_label=prog_label,
                progress_ratio=prog_ratio,
                measured_fps=round(self._measured_fps, 1),
                tx_kbps=round(self.connection.last_tx_kbps, 1) if self.connection.is_connected else 0.0,
                ram_used_mb=mem["used_mb"],
                ram_max_mb=mem["max_mb"],
                status_message=self._status_message,
                agy_state=self._agy_snap.state.value,
                agy_takeover_active=self._agy_takeover_active,
                agy_focus=self._agy_snap.focus_text,
                claude_state=self._claude_snap.state.value,
                agent_source=self._agent_source,
                wt_status=wt_status,
                wt_takeover_active=self._wt_takeover_active,
                wt_vehicle=self._wt_tel.vehicle_name,
                wt_active_view=self._wt_active_view,
                wt_army=self._wt_tel.army,
                wt_alert_kind=self._wt_alert.kind,
                wt_alert_label=self._wt_alert.label,
            )

    # ---- Internal playlist helpers ----

    def _enabled_items_locked(self) -> List[PlaylistItem]:
        return [it for it in self.storage.playlist if it.enabled]

    def _select_item_locked(self, item_id: str) -> None:
        self._active_item_id = item_id
        self._item_started_ts = time.monotonic()
        self._needs_base_draw = True
        self._active_clip = None
        self._clip_frame_idx = 0
        self._clip_next_ts = 0.0
        self._clip_loops_done = 0
        self._last_template_key = None
        self._last_template_ts = 0.0
        self._last_status_bar_text = ""
        self._last_status_bar_ts = 0.0
        self._visualizer.reset()
        self._agent_drawn_source = None
        self.renderer.invalidate()

    def _resolve_active_item_locked(self) -> Optional[PlaylistItem]:
        enabled = self._enabled_items_locked()
        if not enabled:
            self._active_item_id = None
            return None
        for it in enabled:
            if it.id == self._active_item_id:
                return it
        self._select_item_locked(enabled[0].id)
        return enabled[0]

    def _effective_rotation_locked(self, item: Optional[PlaylistItem]) -> int:
        if item is not None and item.orientation != "global":
            try:
                return normalize_rotation(int(item.orientation))
            except ValueError:
                pass
        return normalize_rotation(self.storage.settings.rotation)

    def _ensure_canvas_size(self, log_w: int, log_h: int) -> None:
        with self._preview_lock:
            if self._canvas.size != (log_w, log_h):
                self._canvas = Image.new("RGB", (log_w, log_h), (0, 0, 0))
                self._preview_version += 1

    def _record_frame_fps(self, now: float) -> None:
        self._frame_times.append(now)
        cutoff = now - 2.0
        self._frame_times = [t for t in self._frame_times if t >= cutoff]
        if len(self._frame_times) >= 2:
            span = self._frame_times[-1] - self._frame_times[0]
            self._measured_fps = (len(self._frame_times) - 1) / span if span > 0 else 0.0
        else:
            self._measured_fps = 0.0

    def _format_status_bar(self) -> str:
        st = self.telemetry.read()
        clk = time.strftime("%H:%M")
        if st.gpu_available:
            return f"{clk}  |  CPU {int(round(st.cpu_percent)):2d}%  |  RTX {st.gpu_temp_c:2d}°C"
        return f"{clk}  |  CPU {int(round(st.cpu_percent)):2d}%  |  RAM {int(round(st.ram_percent)):2d}%"

    def _draw_media_status_bar(self, canvas: Image.Image, text: str) -> DirtyRect:
        w, h = canvas.size
        rect = DirtyRect(0, h - 30, w, 30)
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((rect.x, rect.y, rect.x2, rect.y2), fill=(0, 0, 0))
        draw.text(
            (w // 2, rect.y + rect.h // 2),
            text,
            fill=(155, 175, 195),
            font=self._font_status,
            anchor="mm",
        )
        self._last_status_bar_text = text
        return rect

    # ---- Main render loop ----

    def _render_loop(self) -> None:
        logger.info("Playlist engine loop started")
        while not self._stop_event.is_set():
            self._wake_event.clear()

            # Try connecting if unplugged (still renders live UI preview even when unplugged!)
            if not self.connection.is_connected:
                self.connection.ensure_connected()

            now = time.monotonic()
            sleep_s = 0.25

            try:
                with self._lock:
                    # Poll War Thunder official localhost:8111 (2.5s idle, 4.5Hz in match)
                    prev_wt_match = self._wt_tel.in_match
                    self._wt_tel = self.wt_client.poll()
                    if self._wt_tel.in_match != prev_wt_match:
                        self._wt_last_tel_key = None
                        self._wt_manual_override = None
                        if not self._wt_tel.in_match:
                            self.wt_map_client.reset()
                            self.wt_hudmsg.reset()
                            self._wt_map_renderer.reset_cache()
                        self._update_tray()

                    # Clear manual Radar/Map override when respawning between Tank <-> Aircraft in Auto mode
                    if self._wt_tel.in_match:
                        if self._wt_last_army and self._wt_tel.army != self._wt_last_army:
                            if self.storage.settings.wt_view_mode == "auto":
                                self._wt_manual_override = None
                                self._needs_base_draw = True
                                self._wt_last_tel_key = None
                                self._wt_rendered_view = None
                                self.renderer.invalidate()
                        self._wt_last_army = self._wt_tel.army
                    else:
                        self._wt_last_army = ""

                    # Clear temporary kill-hype or EW test preview once timers expire
                    if self._wt_active_kill is not None and now >= self._wt_kill_until:
                        self._wt_active_kill = None
                        self._wt_kill_needs_base = False
                        self._wt_kill_hype.reset()
                        self._restore_user_brightness_locked()
                        if self._wt_kill_temp_preview:
                            self._wt_kill_temp_preview = False
                            self._wt_preview_view = None
                        self._needs_base_draw = True
                        self._wt_last_tel_key = None
                        self.renderer.invalidate()

                    if self._wt_test_alert is not None and now >= self._wt_test_until:
                        self._wt_test_alert = None
                        if self._wt_test_temp_preview:
                            self._wt_test_temp_preview = False
                            self._wt_preview_view = None
                            self._needs_base_draw = True
                            self.renderer.invalidate()

                    mode = self.screen_mode
                    want_wt = (
                        (self._wt_preview_view is not None)
                        or (self._wt_active_kill is not None)
                        or (self.storage.settings.wt_auto_takeover and self._wt_tel.in_match and mode == "auto")
                    )
                    if want_wt != self._wt_takeover_active:
                        self._wt_takeover_active = want_wt
                        self._needs_base_draw = True
                        self._wt_last_tel_key = None
                        self._wt_rendered_view = None
                        self._wt_bezel.reset()
                        if not want_wt:
                            self._wt_alert = EwWarningState()
                            self.wt_rwr.reset()
                            self._restore_user_brightness_locked()
                        self.renderer.invalidate()
                        self._update_tray()

                    # Poll Antigravity watcher every ~0.45s (ultra-low CPU)
                    if (now - self._agy_last_poll_ts) >= 0.45:
                        self._agy_last_poll_ts = now
                        prev_agy_state = self._agy_snap.state
                        self._agy_snap = self.antigravity.poll()
                        if (
                            self._agy_snap.done_seq > self._agy_last_done_seq
                            and self._agy_snap.state == AgyState.DONE
                        ):
                            self._agy_last_done_seq = self._agy_snap.done_seq
                            if self.storage.settings.antigravity_done_sound:
                                self._play_done_chime()
                        if self._agy_snap.state != prev_agy_state:
                            self._agy_last_content_key = None
                            self._update_tray()

                        # Claude Code watcher (same cadence; pure local file tail, zero tokens)
                        prev_claude_state = self._claude_snap.state
                        self._claude_snap = self.claude.poll()
                        if (
                            self._claude_snap.done_seq > self._claude_last_done_seq
                            and self._claude_snap.state == AgyState.DONE
                        ):
                            self._claude_last_done_seq = self._claude_snap.done_seq
                            if self.storage.settings.antigravity_done_sound:
                                self._play_done_chime()
                        if self._claude_snap.state != prev_claude_state:
                            self._agy_last_content_key = None
                            self._update_tray()
                        multi_on = self.storage.settings.claude_auto_takeover or mode == "claude"
                        if multi_on and now - self._claude_multi_ts >= 1.5:
                            self._claude_multi_ts = now
                            self._claude_cards = self.claude_multi.poll()
                            for c in self._claude_cards:
                                seen = self._claude_card_done.get(c.key)
                                if seen is not None and c.snap.done_seq > seen and c.snap.state == AgyState.DONE                                         and c.key != str(self.claude._active_file) and self.storage.settings.antigravity_done_sound:
                                    self._play_done_chime()
                                self._claude_card_done[c.key] = c.snap.done_seq
                        elif not multi_on:
                            self._claude_cards = ()

                    self._planner_events_locked(now)
                    self._trim_memory_locked(now)
                    menu_on = self._menu_active_locked(now)
                    checklist_on = self._checklist_active_locked(now)
                    source = None if (self._wt_takeover_active or mode != "auto") else self._pick_agent_source_locked()
                    want_takeover = source is not None

                    if want_takeover != self._agy_takeover_active or (
                        want_takeover and source != self._agent_source
                    ):
                        self._agy_takeover_active = want_takeover
                        if source is not None:
                            self._agent_source = source
                        self._needs_base_draw = True
                        self._agy_last_content_key = None
                        self._agent_hud(self._agent_source).reset()
                        self.renderer.invalidate()
                        self._update_tray()

                    if self._wt_takeover_active:
                        eff_rot = normalize_rotation(self.storage.settings.rotation)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self._wt_last_tel_key = None
                            self.renderer.invalidate()
                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)
                        self._enter_scene_locked("wt")
                        sleep_s = self._tick_warthunder_locked(now)
                    elif menu_on:
                        self._enter_scene_locked("menu")
                        self._prepare_canvas_locked()
                        sleep_s = self._tick_menu_locked(now)
                    elif checklist_on:
                        eff_rot = normalize_rotation(self.storage.settings.rotation)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self.renderer.invalidate()
                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)
                        self._enter_scene_locked("checklist")
                        sleep_s = self._tick_checklist_locked(now)
                    elif self._story_active_locked():
                        eff_rot = normalize_rotation(self.storage.settings.rotation)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self.renderer.invalidate()
                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)
                        self._enter_scene_locked("story")
                        sleep_s = self._tick_story_locked(now)
                    elif mode == "calendar":
                        self._enter_scene_locked("calendar")
                        self._prepare_canvas_locked()
                        sleep_s = self._tick_planner_locked(now)
                    elif mode == "claude":
                        self._enter_scene_locked("claude")
                        self._prepare_canvas_locked()
                        sleep_s = self._tick_agent_locked(now, "claude")
                    elif mode == "tokens_war":
                        self._enter_scene_locked(mode)
                        self._prepare_canvas_locked()
                        sleep_s = self._tick_war_locked(now)
                    elif mode in self.token_ledgers:
                        self._enter_scene_locked(mode)
                        self._prepare_canvas_locked()
                        sleep_s = self._tick_tokens_locked(now, mode)
                    elif self._agy_takeover_active:
                        eff_rot = normalize_rotation(self.storage.settings.rotation)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self._agy_last_content_key = None
                            self._agent_hud(self._agent_source).reset()
                            self.renderer.invalidate()
                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)
                        self._enter_scene_locked("agent")
                        sleep_s = self._tick_agent_locked(now, self._agent_source)
                    elif mode == "auto" and self._planner_alert_state_locked(now):
                        eff_rot = normalize_rotation(self.storage.settings.rotation)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self.renderer.invalidate()
                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)
                        self._enter_scene_locked("alert")
                        sleep_s = self._tick_planner_locked(now)
                    else:
                        self._enter_scene_locked("playlist")
                        item = self._resolve_active_item_locked()
                        eff_rot = self._effective_rotation_locked(item)
                        if self.connection.rotation != eff_rot:
                            self.connection.rotation = eff_rot
                            self._needs_base_draw = True
                            self._active_clip = None
                            self.renderer.invalidate()

                        log_w, log_h = logical_dimensions(320, 480, eff_rot)
                        self._ensure_canvas_size(log_w, log_h)

                        if item is None:
                            if self._needs_base_draw:
                                self._render_empty_state(log_w, log_h)
                                self._needs_base_draw = False
                            sleep_s = 0.5
                        elif item.kind == "template":
                            sleep_s = self._tick_template_locked(item, now)
                        else:
                            sleep_s = self._tick_media_locked(item, eff_rot, log_w, log_h, now)

                        # Auto-advance check (only when playing & >1 enabled item)
                        if (
                            not self._paused
                            and item is not None
                            and len(self._enabled_items_locked()) > 1
                            and item.advance_mode != "forever"
                        ):
                            should_advance = False
                            if item.advance_mode == "loops" and item.kind == "media":
                                if self._clip_loops_done >= item.loop_count:
                                    should_advance = True
                            else:
                                if (now - self._item_started_ts) >= item.duration_s:
                                    should_advance = True

                            if should_advance:
                                enabled = self._enabled_items_locked()
                                ids = [it.id for it in enabled]
                                next_idx = (ids.index(item.id) + 1) % len(ids)
                                self._select_item_locked(ids[next_idx])
                                sleep_s = 0.01
            except Exception as exc:  # noqa: BLE001
                logger.exception("Render loop error: %s", exc)
                sleep_s = 0.5

            if sleep_s > 0.001:
                self._wake_event.wait(timeout=sleep_s)

        logger.info("Playlist engine loop exited")

    # ---- Daily planner ----

    def _planner_events_locked(self, now: float) -> None:
        """Once a second: start alerts, story breaks, and toast notifications (prompts & reminders)."""
        if now - self._planner_last_alert_check < 1.0:
            return
        self._planner_last_alert_check = now
        try:
            snap = self.planner.snapshot()
        except Exception:  # noqa: BLE001
            logger.exception("Planner snapshot failed")
            return
        cfg = self.planner.config
        day = snap.now.date().isoformat()
        if day != self._planner_events_day:
            self._planner_events_day = day
            self._notified = {k for k in self._notified if k.startswith(day)}
            self._stories_played = {k for k in self._stories_played if k.startswith(day)}
        minute = snap.minute_of_day

        # 1) Big-moment alert (planner shown for 12 s + chime)
        js = snap.just_started
        if cfg.alerts_enabled and js is not None:
            key = f"{day}:{js.id}"
            if key not in self._planner_alerted:
                self._planner_alerted.add(key)
                self._planner_alert_until = now + 12.0
                self._planner_alert_title = js.title
                logger.info("Planner task starting: %s", js.title)
                if cfg.alert_chime and js.kind != "story":
                    self._play_task_chime()

        # 2) Story break -> play today's mini movie once
        cur = snap.current
        if cfg.stories_on_breaks and cur is not None and cur.kind == "story" and self.screen_mode in ("auto", "calendar"):
            key = f"{day}:story:{cur.id}"
            if key not in self._stories_played and (minute - cur.start_min) <= 3:
                self._stories_played.add(key)
                story = self._start_story_locked()
                self._notify_once(f"{day}:storytoast:{cur.id}", "Break · a story is playing on your mini screen",
                                  f"{story.title}. Watch it, then stand up, drink water, look far away.",
                                  [("Another story", "story|next")])

        if not cfg.notifications:
            return
        # 3) "Did you do it?" for important items, 1 minute after they end
        for v in snap.tasks:
            if v.prompt and v.check and v.status == "past" and not v.settled and 1 <= minute - v.end_min <= 20:
                self._notify_once(f"{day}:ask:{v.id}", f"Did you do it? {v.title}",
                                  f"{fmt_hhmm(v.start_min)}–{fmt_hhmm(v.end_min)}" + (f" · {v.note}" if v.note else ""),
                                  [("Done", f"done|{v.id}|{day}"), ("Skipped", f"skip|{v.id}|{day}")])
        # 4) Reminders
        for v in snap.tasks:
            if v.id == "r:commute_out" and 0 <= v.start_min - minute <= 10:
                first = next((c for c in snap.tasks if c.kind == "class"), None)
                body = f"{first.title} at {fmt_hhmm(first.start_min)} · {first.note}" if first else "Pack your bag."
                self._notify_once(f"{day}:leave", "Leave for uni in 10 minutes", body)
            if v.kind == "prayer" and v.check and v.status == "current" and minute - v.start_min <= 2:
                self._notify_once(f"{day}:pray:{v.id}", v.title, v.note or "Wudu, then pray. The rest can wait.",
                                  [("Prayed", f"done|{v.id}|{day}")])
            if v.id == "r:wake" and v.status == "current":
                classes = [c for c in snap.tasks if c.kind == "class"]
                cls = f"{len(classes)} class{'es' if len(classes) != 1 else ''}" if classes else "no classes"
                self._notify_once(f"{day}:morning", f"Good morning. {snap.now.strftime('%A')}.",
                                  f"{cls} · {snap.total_count} things to check off. Make your bed first.")
            if v.id == "r:plan_pm" and v.status == "current":
                self._notify_once(f"{day}:evening", "Close the day",
                                  f"{snap.done_count}/{snap.total_count} done today. Plan tomorrow, then rest.")

    def _notify_once(self, key: str, title: str, body: str, buttons=()) -> None:
        if key in self._notified:
            return
        self._notified.add(key)
        self.notifier.notify(title, body, buttons, tag=key[-60:])

    def _on_toast_action(self, action: str) -> None:
        parts = action.split("|")
        try:
            if parts[0] in ("done", "skip") and len(parts) >= 3:
                from datetime import date as _date

                self.planner.set_state(parts[1], "done" if parts[0] == "done" else "skipped", _date.fromisoformat(parts[2]))
                logger.info("Toast action: %s %s", parts[0], parts[1])
                self.planner_changed()
            elif parts[0] == "story":
                self.start_story()
        except Exception:  # noqa: BLE001
            logger.exception("Toast action failed: %r", action)

    def _planner_alert_state_locked(self, now: float) -> bool:
        active = now < self._planner_alert_until
        if active != self._planner_alert_shown:
            self._planner_alert_shown = active
            self._needs_base_draw = True
            self._active_clip = None
            self._planner_last_key = None
            self.renderer.invalidate()
            self._update_tray()
        return active

    @staticmethod
    def _play_task_chime() -> None:
        """Low, calm two-tone bell: a call to begin, not an alarm."""
        def _beep() -> None:
            try:
                import winsound

                winsound.Beep(523, 120)
                winsound.Beep(784, 220)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_beep, name="planner-chime", daemon=True).start()

    def _tick_planner_locked(self, now: float) -> float:
        """Render the Ember Dial planner. Full redraw only on entry; then dirty-rect diffs at 2 Hz."""
        snap = self.planner.snapshot()
        day = snap.now.date().isoformat()
        if self._planner_streak[0] != day + snap.now.strftime("%H"):
            self._planner_streak = (day + snap.now.strftime("%H"), self.planner.streak_days(snap.now.date()))
        streak = self._planner_streak[1]
        key = (self.planner.version, self._canvas.size, self._planner_renderer.content_key(snap, streak))
        face = self._planner_renderer.face_now(snap)
        if face != self._planner_face:
            self._planner_face = face  # a new face repaints everything: clear with one fill, then diff
            self._needs_base_draw = True
        if self._needs_base_draw or key != self._planner_last_key:
            self._planner_renderer.list_keys = self.planner.config.checklist_keys
            with self._preview_lock:
                self._planner_renderer.draw_frame(self._canvas, snap, streak=streak)
                self._preview_version += 1
                if self.connection.is_connected:
                    self._present_scene_locked(resolve_theme(snap.theme, snap.now.date()).bg)
            self._planner_last_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        # Wake right after the next half-second boundary (ember pulse / second hand)
        us = snap.now.microsecond
        to_next = (500_000 - us if us < 500_000 else 1_000_000 - us) / 1_000_000.0
        return max(0.02, to_next + 0.01)

    def planner_changed(self) -> None:
        """Called by the UI after editing tasks/config so the screen refreshes immediately."""
        cfg = self.planner.config
        with self._lock:
            self._planner_last_key = None
            self._checklist_key = None
            self._planner_renderer.reset()
            self.notifier.enabled = cfg.notifications
            self._checklist.double_press = cfg.checklist_double_press
            self._checklist.show_all = cfg.checklist_show_all
            if not cfg.checklist_keys and self._checklist.is_open:
                self._close_checklist_locked()
        self.input.configure(self._hotkey_specs(), nav=cfg.checklist_keys)
        self._wake_event.set()

    # ---- Fast scene presents (12-byte hardware fills + diff) ----

    def _present_scene_locked(self, bg: Tuple[int, int, int], hints=None) -> Any:
        """Send the canvas. On a scene change, clear the panel with one hardware fill and diff against it
        (only non-background pixels travel); otherwise diff, pre-clearing changed solid regions in `hints`."""
        hw_ok = self.connection.supports_hw_fill_rect()
        if self._needs_base_draw or not self.renderer.has_shadow:
            w, h = self._canvas.size
            if hw_ok and self.renderer.hw.fill_rect(0, 0, w, h, bg):
                self.renderer.reset_shadow_to_color(bg)
            else:
                return self.renderer.present(self._canvas, force_full=True)
        return self.renderer.present(self._canvas, prefill=hints if hw_ok else None)

    # ---- On-screen checklist (arrow keys) ----

    def _open_checklist_locked(self, t: float) -> None:
        cfg = self.planner.config
        cl = self._checklist
        cl.double_press = cfg.checklist_double_press
        cl.show_all = cfg.checklist_show_all
        cl.open(t)
        self._cinema.pause(time.time())
        logger.info("Checklist opened (%d waiting for an answer)", cl.waiting_count())

    def _close_checklist_locked(self) -> None:
        if self._checklist.is_open:
            self._checklist.close()
            logger.info("Checklist closed")
        self.input.set_capture(False)
        self._cinema.resume(time.time())

    def toggle_checklist(self) -> None:
        """Tray / Studio: show or hide the checklist (arrows are captured while it is open)."""
        with self._lock:
            if self._checklist.is_open:
                self._close_checklist_locked()
            elif not self._wt_takeover_active:
                self._open_checklist_locked(time.monotonic())
                self.input.set_capture(True)
        self._wake_event.set()
        self._update_tray()

    @property
    def checklist_open(self) -> bool:
        return self._checklist.is_open

    def _on_nav(self, name: str, repeat: bool, t: float) -> None:
        """Arrow keys from core.hotkeys (worker thread). Up+Down opens the round mode selector."""
        with self._lock:
            if name == "open":
                if self._wt_takeover_active:
                    self.input.set_capture(False)
                    return
                self._menu.double_press = self.planner.config.checklist_double_press
                self._menu.open(t, self.screen_mode)
                self._cinema.pause(time.time())
                logger.info("Mode selector opened (now %s)", self.screen_mode)
            elif name == "close":
                self._close_menu_locked()
                self._close_checklist_locked()
            elif self._menu.is_open:
                res, key = self._menu.handle(name, repeat, t)
                if res == "pick" and key:
                    self._apply_menu_pick_locked(key, t)
                elif res == "back":
                    self._close_menu_locked()
            elif self._checklist.is_open:
                if self._checklist.handle(name, repeat, t) == "changed":
                    self._planner_last_key = None
            else:
                self.input.set_capture(False)
        self._wake_event.set()

    # ---- Screen modes (Up+Down selector) + token tracker ----

    @property
    def screen_mode(self) -> str:
        return normalize_mode(self.planner.config.screen_mode)

    def set_screen_mode(self, mode: str) -> None:
        """Tray / Studio / selector: lock the screen to one mode ('auto' = everything takes turns)."""
        mode = normalize_mode(mode)
        if mode != self.planner.config.screen_mode:
            self.planner.set_screen_mode(mode)
            logger.info("Screen mode: %s", mode)
        self._wake_event.set()
        self._update_tray()

    def _apply_menu_pick_locked(self, key: str, t: float) -> None:
        self._menu.close()
        item = MODE_BY_KEY.get(key)
        if item is None:
            self._close_menu_locked()
            return
        if key == "checklist":
            self._cinema.resume(time.time())
            self._open_checklist_locked(t)  # the arrows stay captured for the list
            return
        self._close_menu_locked()
        if key == "story":
            self._start_story_locked()
            return
        self.set_screen_mode(key)

    def _close_menu_locked(self) -> None:
        if self._menu.is_open:
            self._menu.close()
        if not self._checklist.is_open:
            self.input.set_capture(False)
            self._cinema.resume(time.time())

    def _menu_active_locked(self, now: float) -> bool:
        if self._menu.is_open and self._wt_takeover_active:
            self._close_menu_locked()
        if self._menu.tick(now) == "timeout":
            logger.info("Mode selector timed out; keeping %s", self.screen_mode)
            self._close_menu_locked()
        return self._menu.is_open

    def _enter_scene_locked(self, scene: str) -> None:
        """A new top-level scene repaints from scratch (one hardware clear, then a diff)."""
        if scene == self._scene:
            return
        self._scene = scene
        self._needs_base_draw = True
        self._menu_key = None
        self._token_key = None
        self._planner_last_key = None
        self._agy_last_content_key = None
        self._agent_drawn_source = None
        self._checklist_key = None
        self._story_key = None
        self._wt_last_tel_key = None
        self._wt_rendered_view = None
        self._active_clip = None
        self.renderer.invalidate()

    def _prepare_canvas_locked(self) -> None:
        eff_rot = normalize_rotation(self.storage.settings.rotation)
        if self.connection.rotation != eff_rot:
            self.connection.rotation = eff_rot
            self._needs_base_draw = True
            self.renderer.invalidate()
        log_w, log_h = logical_dimensions(320, 480, eff_rot)
        self._ensure_canvas_size(log_w, log_h)

    def _tick_menu_locked(self, now: float) -> float:
        m = self._menu
        key = ("menu", self._wheel.content_key(m, now, self._canvas.size))
        if self._needs_base_draw or key != self._menu_key:
            entering = self._needs_base_draw
            with self._preview_lock:
                hints = self._wheel.draw(self._canvas, m, now)
                self._preview_version += 1
                if self.connection.is_connected:
                    t0 = time.perf_counter()
                    stats = self._present_scene_locked(WHEEL_BG, hints)
                    if entering and stats is not None:
                        logger.info("Mode selector drawn in %.0f ms (%.0f KB)", (time.perf_counter() - t0) * 1000,
                                    stats.bytes_sent / 1024)
            self._menu_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        if m.confirm is not None:
            return 0.08
        return max(0.03, min(0.25, m.idle_left(now) % 1.0 + 0.01))

    def _tick_war_locked(self, now: float) -> float:
        """TOKEN WARS: the week's burn for all three apps, with the fighters brawling at 3 frames a second."""
        from datetime import datetime as _dt

        stats = war_stats(self.token_ledgers)
        wall = _dt.now()
        t = time.time()
        key = ("tokens_war", self._war_renderer.content_key(stats, wall, t, self._canvas.size))
        if self._needs_base_draw or key != self._token_key:
            with self._preview_lock:
                hints = self._war_renderer.draw(self._canvas, stats, wall, t)
                self._preview_version += 1
                if self.connection.is_connected:
                    self._present_scene_locked(WAR_BG, hints)
            self._token_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        step = 1.0 / WAR_FPS
        return max(0.02, step - (t % step) + 0.005)

    def _tick_tokens_locked(self, now: float, which: str = "tokens") -> float:
        from datetime import datetime as _dt

        s = self.token_ledgers[which].summary()
        renderer = self._token_renderers[which]
        wall = _dt.now()
        t = time.time()
        key = (which, renderer.content_key(s, wall, t, self._canvas.size))
        if self._needs_base_draw or key != self._token_key:
            with self._preview_lock:
                hints = renderer.draw(self._canvas, s, wall, t)
                self._preview_version += 1
                if self.connection.is_connected:
                    self._present_scene_locked(TOKENS_BG, hints)
            self._token_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        return max(0.05, 1.0 - (t % 1.0) + 0.01)

    def _checklist_active_locked(self, now: float) -> bool:
        cl = self._checklist
        if cl.is_open and (self._wt_takeover_active or now - cl.last_input > self.planner.config.checklist_close_s):
            self._close_checklist_locked()
        active = cl.is_open
        if active != self._checklist_shown:
            self._checklist_shown = active
            self._needs_base_draw = True
            self._checklist_key = None
            self._planner_last_key = None
            self._story_key = None
            self._agy_last_content_key = None
            self._active_clip = None
            self.renderer.invalidate()
            self._update_tray()
        return active

    def _checklist_habit_locked(self) -> int:
        row = self._checklist.current_row()
        if row is None or row.view is None or row.section == "tomorrow" or not row.view.check:
            return 0
        key = (row.key, self.planner.version)
        if self._checklist_habit[0] != key:
            try:
                streak = self.planner.habit_streak(row.view.id, row.day)
            except Exception:  # noqa: BLE001
                streak = 0
            self._checklist_habit = (key, streak)
        return self._checklist_habit[1]

    def _tick_checklist_locked(self, now: float) -> float:
        cl = self._checklist
        cl.tick(now)
        snap = self.planner.snapshot()
        w, h = self._canvas.size
        cl.set_capacity(self._checklist_renderer.layout(w, h).capacity)
        cl.refresh(snap.now)
        day = snap.now.date().isoformat()
        if self._planner_streak[0] != day + snap.now.strftime("%H"):
            self._planner_streak = (day + snap.now.strftime("%H"), self.planner.streak_days(snap.now.date()))
        streak = self._planner_streak[1]
        habit = self._checklist_habit_locked()
        remaining = self.planner.config.checklist_close_s - (now - cl.last_input)
        closes_in = max(1, int(math.ceil(remaining))) if remaining <= 5 else None
        key = (self.planner.version, (w, h), habit,
               self._checklist_renderer.content_key(cl, snap, now, streak, closes_in))
        if self._needs_base_draw or key != self._checklist_key:
            bg = resolve_theme(snap.theme, snap.now.date()).bg
            entering = self._needs_base_draw
            with self._preview_lock:
                hints = self._checklist_renderer.draw(self._canvas, cl, snap, now, streak=streak, habit=habit,
                                                      closes_in=closes_in)
                self._preview_version += 1
                if self.connection.is_connected:
                    t0 = time.perf_counter()
                    stats = self._present_scene_locked(bg, hints)
                    if entering and stats is not None:
                        logger.info("Checklist drawn in %.0f ms (%d bitmaps, %.0f KB)", (time.perf_counter() - t0) * 1000,
                                    stats.rects_sent, stats.bytes_sent / 1024)
            self._checklist_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        if cl.confirm is not None or cl.flash is not None or closes_in is not None:
            return 0.08
        return 0.5

    def planner_toggle_current_done(self) -> None:
        title = self.planner.toggle_current_done()
        if title:
            logger.info("Planner: toggled done for '%s'", title)
        self.planner_changed()

    def planner_skip_current(self) -> None:
        title = self.planner.skip_current()
        if title:
            logger.info("Planner: toggled skipped for '%s'", title)
        self.planner_changed()

    # ---- Mini movies ----

    def _story_ctx(self) -> Dict[str, str]:
        snap = self.planner.snapshot()
        lived = snap.life_weeks_lived
        total = snap.life_weeks_total or int(round(80 * 365.25 / 7))
        return {
            "weeks_lived": f"{lived:,}" if lived is not None else "about a thousand",
            "weeks_total": f"{total:,}",
            "weeks_left": f"{max(0, total - (lived or 0)):,}",
            "days_left_year": str(snap.days_in_year - snap.day_of_year),
        }

    def _start_story_locked(self, story_id: Optional[str] = None):
        from datetime import date as _date

        if story_id and story_id in STORY_BY_ID:
            story = STORY_BY_ID[story_id]
        else:
            story = story_for_day(_date.today().toordinal(), self._story_offset)
            self._story_offset += 1
        self._cinema.start(story, time.time(), self._story_ctx())
        if self._checklist.is_open:
            self._cinema.pause(time.time())
        self._story_key = None
        logger.info("Story started: %s", story.title)
        return story

    def start_story(self, story_id: Optional[str] = None) -> None:
        with self._lock:
            self._start_story_locked(story_id)
        self._wake_event.set()
        self._update_tray()

    def stop_story(self) -> None:
        with self._lock:
            self._cinema.stop()
        self._wake_event.set()

    def toggle_story(self) -> None:
        if self._cinema.active:
            self.stop_story()
        else:
            self.start_story()

    def _story_active_locked(self) -> bool:
        t = time.time()
        if self._cinema.active and self._cinema.finished(t):
            self._cinema.stop()
        active = self._cinema.active
        if active != self._story_shown:
            self._story_shown = active
            self._needs_base_draw = True
            self._planner_last_key = None
            self._agy_last_content_key = None
            self._active_clip = None
            self.renderer.invalidate()
            self._update_tray()
        return active

    def _tick_story_locked(self, now: float) -> float:
        from datetime import date as _date

        t = time.time()
        key = self._cinema.content_key(t)
        if self._needs_base_draw or key != self._story_key:
            force_full = self._needs_base_draw or not self.renderer.has_shadow
            th = resolve_theme(self.planner.config.theme, _date.today())
            with self._preview_lock:
                self._cinema.draw(self._canvas, t, th)
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas, force_full=force_full)
            self._story_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        return 0.1

    def _trim_memory_locked(self, now: float) -> None:
        """Free pre-baked media clips after 2 idle minutes (the planner doesn't need them)."""
        if now - self._last_media_ts > 120 and self.memory.get_memory_report()["clip_count"]:
            self.memory.clear_all()
            import gc

            gc.collect()
            logger.info("Freed idle media cache")

    def _tick_antigravity_locked(self, now: float) -> float:
        return self._tick_agent_locked(now, "agy")

    def _tick_agent_locked(self, now: float, source: str) -> float:
        """Render the animated agent HUD (Antigravity or Claude Code): dirty-rect cards + CMD 0x88 scanner/mascot."""
        if source == "claude" and len(self._claude_cards) >= 2:
            return self._tick_claude_sessions_locked(now)
        stats = self.telemetry.read()
        snap = self._agent_snap(source)
        hud = self._agent_hud(source)
        if self._agent_drawn_source != source:
            self._agent_drawn_source = source
            self._needs_base_draw = True
            hud.reset()
        ckey = (source, hud.content_key(snap, stats))

        if self._needs_base_draw or ckey != self._agy_last_content_key:
            force_full = self._needs_base_draw or not self.renderer.has_shadow
            with self._preview_lock:
                hud.draw_frame(self._canvas, snap, stats)
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas, force_full=force_full)
            self._agy_last_content_key = ckey
            self._needs_base_draw = False
            self._record_frame_fps(now)

        # 20 FPS hardware-accelerated CMD 0x88 glowing scanner bar (tiny 36B/frame!)
        if snap.state in (AgyState.WORKING, AgyState.DONE):
            if (now - self._agy_last_scan_ts) >= 0.05:
                self._agy_last_scan_ts = now
                with self._preview_lock:
                    if hud.step_hw_scanner(self._canvas, self.renderer.hw, snap, now):
                        self._preview_version += 1
                        self._record_frame_fps(now)
            return 0.05

        return 0.40

    def _tick_claude_sessions_locked(self, now: float) -> float:
        """Up to six Claude sessions, one numbered slot each (hardware clear + fill hints + diff)."""
        cards = self._claude_cards
        if self._agent_drawn_source != "claude_multi":
            self._agent_drawn_source = "claude_multi"
            self._needs_base_draw = True
        key = ("claude_multi", self._sessions_renderer.content_key(cards, now, self._canvas.size))
        if self._needs_base_draw or key != self._agy_last_content_key:
            with self._preview_lock:
                hints = self._sessions_renderer.draw(self._canvas, cards, now)
                self._preview_version += 1
                if self.connection.is_connected:
                    self._present_scene_locked((12, 11, 10), hints)
            self._agy_last_content_key = key
            self._needs_base_draw = False
            self._record_frame_fps(now)
        return 0.25

    def _evaluate_wt_alert_locked(self, tel: WtTelemetry, now: float) -> EwWarningState:
        """Compute highest-priority active EW / cockpit warning + check live /hudmsg TARGET DESTROYED kills."""
        s = self.storage.settings
        hud_ev = None
        if tel.in_match:
            hud_ev, new_kill = self.wt_hudmsg.poll(
                tel=tel,
                configured_callsign=s.wt_player_name,
                now=now,
            )
            if new_kill is not None and s.wt_kill_hype_enabled:
                self._activate_kill_hype_locked(new_kill, now, temp_preview=False)

        if self._wt_test_alert is not None and now < self._wt_test_until:
            return self._wt_test_alert
        if not s.wt_ew_enabled:
            return EwWarningState()

        tel_warn = self.wt_rwr.evaluate_telemetry_warnings(tel, hud_ev=hud_ev)
        rwr_warn = EwWarningState()
        if tel.in_match and tel.army != "tank":
            rwr_warn = self.wt_rwr.sample_rwr(
                s.wt_rwr_x,
                s.wt_rwr_y,
                s.wt_rwr_w,
                s.wt_rwr_h,
                sensitivity=s.wt_rwr_sensitivity,
                now=now,
            )
        return self.wt_rwr.combine_alerts(rwr_warn, tel_warn)

    def _apply_ew_strobe_and_backlight_locked(self, alert: EwWarningState, now: float) -> None:
        """Drive 18 FPS CMD 0x88 perimeter strobe + optional critical backlight pulse."""
        s = self.storage.settings
        # renderer.hw keeps the shadow framebuffer in sync with every CMD 0x88 strobe fill
        if self._wt_bezel.step(self._canvas, self.renderer.hw, alert, now):
            self._preview_version += 1

        if s.wt_ew_backlight_pulse and alert.severity >= 3 and self.connection.is_connected:
            base = max(10, min(100, int(s.brightness)))
            hi = 100
            lo = max(25, min(65, base - 30)) if base >= 75 else max(15, base - 20)
            target_b = hi if (int(now * 5.5) % 2 == 0) else lo
            if target_b != self._wt_last_pulse_bright:
                self._wt_last_pulse_bright = target_b
                self._wt_pulse_bright_active = True
                self.connection.set_brightness(target_b)
        else:
            self._restore_user_brightness_locked()

    def _tick_warthunder_locked(self, now: float) -> float:
        """Render either War Thunder Radar FCR MFD or Ground Tactical Map MFD (switchable via Ctrl+Alt+M)."""
        s = self.storage.settings
        active_view = self._resolve_wt_view_locked(self._wt_tel)
        self._wt_active_view = active_view

        if self._wt_tel.in_match:
            tel = self._wt_tel
        elif active_view == "map":
            tel = self.wt_client.simulated_ground_telemetry(now)
        else:
            tel = self.wt_client.simulated_telemetry(now)

        alert = self._evaluate_wt_alert_locked(tel, now)
        self._wt_alert = alert

        # Combat safety: immediately cancel kill hype if a CRITICAL threat (LAUNCH / LWS / FIRE) hits!
        if self._wt_active_kill is not None:
            if alert.severity >= 3 and not self._wt_active_kill.is_test:
                self._wt_active_kill = None
                self._wt_kill_needs_base = False
                self._wt_kill_hype.reset()
                self._restore_user_brightness_locked()
                self._needs_base_draw = True
                self._wt_last_tel_key = None
                self.renderer.invalidate()
            elif now < self._wt_kill_until:
                return self._tick_kill_hype_locked(self._wt_active_kill, now)

        # Force full redraw whenever switching Radar <-> Map or Tank <-> Air dock layout
        if self._wt_rendered_view != active_view or self._wt_rendered_army != tel.army:
            self._needs_base_draw = True
            self._wt_last_tel_key = None
            self._wt_rendered_view = active_view
            self._wt_rendered_army = tel.army
            self._wt_bezel.reset()
            self.renderer.invalidate()

        if active_view == "map":
            return self._tick_warthunder_map_locked(tel, alert, now)

        # ---- RADAR FCR MFD (Zero compromise: identical full radar + flight telemetry) ----
        log_w, log_h = self._canvas.size
        sr = self._wt_mfd.scope_rect(log_w, log_h)

        scope_interval = 1.0 / max(5.0, float(s.wt_radar_fps))
        need_scope = self._needs_base_draw or (now - self._wt_last_scope_ts) >= scope_interval
        scope_img: Optional[Image.Image] = None
        if need_scope:
            self._wt_last_scope_ts = now
            if tel.in_match:
                scope_img = self.wt_radar.capture_isolated_pil(
                    s.wt_radar_x,
                    s.wt_radar_y,
                    s.wt_radar_w,
                    s.wt_radar_h,
                    sr.w,
                    sr.h,
                    color_mode=s.wt_radar_color,
                    threshold=s.wt_color_threshold,
                )
            if scope_img is None:
                scope_img = render_sim_rectangular_radar(sr.w, sr.h, now)

        tkey = (self._wt_mfd.telemetry_key(tel), alert.kind, alert.severity, alert.banner_text)
        if self._needs_base_draw:
            with self._preview_lock:
                self._wt_mfd.draw_base(self._canvas, tel)
                if alert.severity > 0:
                    self._wt_mfd.draw_telemetry(self._canvas, tel, alert=alert)
                if scope_img is not None:
                    self._wt_mfd.paste_radar_scope(self._canvas, scope_img)
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas, force_full=True)
                self._wt_bezel.reset()
                self._apply_ew_strobe_and_backlight_locked(alert, now)
            self._wt_last_tel_key = tkey
            self._needs_base_draw = False
            self._record_frame_fps(now)
            return min(scope_interval, 0.055) if alert.severity > 0 else scope_interval

        changed = False
        with self._preview_lock:
            if scope_img is not None:
                self._wt_mfd.paste_radar_scope(self._canvas, scope_img)
                changed = True
            if tkey != self._wt_last_tel_key:
                self._wt_mfd.draw_telemetry(self._canvas, tel, alert=alert)
                self._wt_last_tel_key = tkey
                changed = True
            if changed:
                self._preview_version += 1
                if self.connection.is_connected:
                    # Pure-black phosphor scope means dirty-rect sends ONLY moving green pixels (~12-20 FPS!)
                    self.renderer.present(self._canvas)
                self._record_frame_fps(now)
            self._apply_ew_strobe_and_backlight_locked(alert, now)

        target_wait = min(scope_interval, 0.055) if alert.severity > 0 else scope_interval
        return max(0.02, target_wait - (time.monotonic() - now))

    def _tick_warthunder_map_locked(
        self,
        tel: WtTelemetry,
        alert: EwWarningState,
        now: float,
    ) -> float:
        """Render the Vertical-First Ground Tactical Map + Telemetry MFD (static terrain + fast icon diffs)."""
        s = self.storage.settings
        map_interval = 0.22  # ~4.5 Hz live tactical icon refresh (tiny dirty-rect USB updates!)
        need_map = self._needs_base_draw or (now - self._wt_last_map_ts) >= map_interval

        if tel.in_match:
            msnap = self.wt_map_client.poll(force=self._needs_base_draw)
        else:
            msnap = self.wt_map_client.simulated_map(now)

        tkey = (self._wt_map_renderer.telemetry_key(tel, msnap, s.wt_map_zoom), alert.kind, alert.severity, alert.banner_text)
        if self._needs_base_draw:
            self._wt_last_map_ts = now
            with self._preview_lock:
                self._wt_map_renderer.draw_base(self._canvas, tel, msnap, s.wt_map_zoom)
                if alert.severity > 0:
                    self._wt_map_renderer.draw_telemetry(self._canvas, tel, msnap, s.wt_map_zoom, alert=alert)
                self._wt_map_renderer.draw_map_viewport(
                    self._canvas,
                    msnap,
                    zoom_mode=s.wt_map_zoom,
                    show_grid=s.wt_map_show_grid,
                    now=now,
                )
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas, force_full=True)
                self._wt_bezel.reset()
                self._apply_ew_strobe_and_backlight_locked(alert, now)
            self._wt_last_tel_key = tkey
            self._needs_base_draw = False
            self._record_frame_fps(now)
            return 0.055 if alert.severity > 0 else map_interval

        changed = False
        with self._preview_lock:
            if need_map:
                self._wt_last_map_ts = now
                self._wt_map_renderer.draw_map_viewport(
                    self._canvas,
                    msnap,
                    zoom_mode=s.wt_map_zoom,
                    show_grid=s.wt_map_show_grid,
                    now=now,
                )
                changed = True
            if tkey != self._wt_last_tel_key:
                self._wt_map_renderer.draw_telemetry(self._canvas, tel, msnap, s.wt_map_zoom, alert=alert)
                self._wt_last_tel_key = tkey
                changed = True
            if changed:
                self._preview_version += 1
                if self.connection.is_connected:
                    # Static terrain means DirtyRectRenderer sends ONLY moving unit/cap icon patches!
                    self.renderer.present(self._canvas)
                self._record_frame_fps(now)
            self._apply_ew_strobe_and_backlight_locked(alert, now)

        target_wait = 0.055 if alert.severity > 0 else map_interval
        return max(0.02, target_wait - (time.monotonic() - now))

    def _tick_kill_hype_locked(self, kill: WtKillEvent, now: float) -> float:
        """Render the instant, crystal-clear Gun-Cam TARGET DESTROYED splash + rhythmic CMD 0x88 flash FX."""
        w, h = self._canvas.size

        if self._wt_kill_needs_base or self._needs_base_draw:
            with self._preview_lock:
                self._wt_kill_hype.draw_base(self._canvas, kill)
                self._preview_version += 1
                if self.connection.is_connected:
                    # Single fast hardware black clear + ONLY tight artwork rects (~0.4s total, zero slow wipes!)
                    if self.connection.supports_hw_fill_rect():
                        if self.connection.fill_rect(0, 0, w, h, (7, 5, 6)):
                            self.renderer.reset_shadow_to_color((7, 5, 6))
                        rects = self._wt_kill_hype.base_dirty_rects(w, h)
                        self.renderer.present(self._canvas, explicit_rects=rects)
                    else:
                        self.renderer.present(self._canvas, force_full=True)
                # Start the full 4.5-5.0s readability timer AFTER the target screen is actually visible!
                post_t = time.monotonic()
                if self._wt_kill_needs_base:
                    self._wt_kill_until = post_t + self._wt_kill_duration_s
                rem_ratio = max(0.0, min(1.0, (self._wt_kill_until - post_t) / max(0.5, self._wt_kill_duration_s)))
                self._wt_kill_hype.step_fx(self._canvas, self.renderer.hw, kill, post_t, rem_ratio)
                self._preview_version += 1
            self._wt_kill_needs_base = False
            self._needs_base_draw = False
            self._record_frame_fps(post_t)
            return 0.125

        rem_ratio = max(0.0, min(1.0, (self._wt_kill_until - now) / max(0.5, self._wt_kill_duration_s)))
        with self._preview_lock:
            if self._wt_kill_hype.step_fx(self._canvas, self.renderer.hw, kill, now, rem_ratio):
                self._preview_version += 1
                self._record_frame_fps(now)
            # Clean rhythmic 3 Hz backlight flash so the whole kill screen pops without blurring text!
            if self.connection.is_connected and self.storage.settings.wt_ew_backlight_pulse:
                base = max(15, min(100, int(self.storage.settings.brightness)))
                lo = max(35, min(68, base - 25)) if base >= 70 else max(25, base - 15)
                target_b = 100 if (int(now * 6.0) % 2 == 0) else lo
                if target_b != self._wt_last_pulse_bright:
                    self._wt_last_pulse_bright = target_b
                    self._wt_pulse_bright_active = True
                    self.connection.set_brightness(target_b)
        return 0.125

    def _render_empty_state(self, log_w: int, log_h: int) -> None:
        with self._preview_lock:
            draw = ImageDraw.Draw(self._canvas)
            draw.rectangle((0, 0, log_w, log_h), fill=(8, 11, 16))
            draw.text(
                (log_w // 2, log_h // 2),
                "MINI DISPLAY STUDIO\nAdd items to Playlist",
                fill=(130, 150, 175),
                font=load_mono_font(15, bold=True),
                anchor="mm",
                align="center",
            )
            self._preview_version += 1
            if self.connection.is_connected:
                self.renderer.present(self._canvas, force_full=True)

    def _tick_template_locked(self, item: PlaylistItem, now: float) -> float:
        preset = self.storage.templates.get(item.ref_id)
        if preset is None:
            preset = next(iter(self.storage.templates.values()), TemplatePreset(id="fallback", name="HUD", template_type="hud"))

        if preset.template_type == "warthunder":
            return self._tick_warthunder_locked(now)

        if preset.template_type == "antigravity":
            return self._tick_agent_locked(now, "agy")

        if preset.template_type == "claude":
            return self._tick_agent_locked(now, "claude")

        if preset.template_type == "planner":
            return self._tick_planner_locked(now)

        if preset.template_type == "visualizer":
            interval = 1.0 / 28.0
            if self._needs_base_draw:
                self._visualizer.reset()
                stats = self.telemetry.read(force=True)
                with self._preview_lock:
                    render_template_base(self._canvas, preset, stats)
                    # Draw initial footer telemetry
                    self._draw_media_status_bar(self._canvas, self._format_status_bar())
                    self._preview_version += 1
                    if self.connection.is_connected:
                        # Fast hardware clear + render header/footer only!
                        if self.connection.supports_hw_fill_rect():
                            w, h = self._canvas.size
                            if self.connection.fill_rect(0, 0, w, h, (10, 10, 12)):
                                self.renderer.reset_shadow_to_color((10, 10, 12))
                            self.renderer.present(
                                self._canvas,
                                explicit_rects=[DirtyRect(0, 0, w, 40), DirtyRect(0, h - 36, w, 36)],
                            )
                        else:
                            self.renderer.present(self._canvas, force_full=True)
                self._last_template_ts = now
                self._last_status_bar_ts = now
                self._needs_base_draw = False
                self._record_frame_fps(now)
                return interval

            if self._paused:
                return 0.15

            stats = self.telemetry.read()
            with self._preview_lock:
                ops = self._visualizer.step(self._canvas, self.renderer.hw, preset, stats, now)
                if ops > 0:
                    self._preview_version += 1
                    self._record_frame_fps(now)
                if (now - self._last_status_bar_ts) >= 1.0:
                    self._last_status_bar_ts = now
                    txt = self._format_status_bar()
                    if txt != self._last_status_bar_text:
                        rect = self._draw_media_status_bar(self._canvas, txt)
                        self._preview_version += 1
                        if self.connection.is_connected:
                            self.renderer.present(self._canvas, explicit_rects=[rect])
            return interval

        interval = max(0.25, float(preset.update_interval_s))
        if self._needs_base_draw:
            stats = self.telemetry.read(force=True)
            with self._preview_lock:
                render_template_base(self._canvas, preset, stats)
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas, force_full=True)
            self._last_template_ts = now
            self._last_template_key = None
            self._needs_base_draw = False
            self._record_frame_fps(now)
            return interval

        if self._paused or (now - self._last_template_ts) < interval:
            return min(0.15, max(0.05, interval - (now - self._last_template_ts)))

        self._last_template_ts = now
        stats = self.telemetry.read()
        with self._preview_lock:
            key = render_template_dynamic(self._canvas, preset, stats)
            if key != self._last_template_key:
                self._last_template_key = key
                self._preview_version += 1
                if self.connection.is_connected:
                    self.renderer.present(self._canvas)
                self._record_frame_fps(now)
        return interval

    def _tick_media_locked(
        self,
        item: PlaylistItem,
        eff_rot: int,
        log_w: int,
        log_h: int,
        now: float,
    ) -> float:
        self._last_media_ts = now
        asset = self.storage.assets.get(item.ref_id)
        if asset is None or not self.storage.asset_path(asset).exists():
            self._render_empty_state(log_w, log_h)
            return 0.5

        zone_w, zone_h = resolve_zone_size(item.zone_preset, log_w, log_h)
        is_full = zone_w == log_w and zone_h == log_h
        show_bar = item.show_status_bar and not is_full
        usable_h = log_h - 34 if show_bar else log_h
        zx = (log_w - zone_w) // 2
        zy = max(0, (usable_h - zone_h) // 2)

        # Optional Full-Screen Backdrop Wallpaper (20-30 FPS edge-to-edge overlay!)
        backdrop_id = None if is_full else item.backdrop_asset_id
        backdrop_full: Optional[Image.Image] = None
        backdrop_crop: Optional[Image.Image] = None
        if backdrop_id and backdrop_id in self.storage.assets:
            b_asset = self.storage.assets[backdrop_id]
            b_path = self.storage.asset_path(b_asset)
            if b_path.exists():
                bkey = (backdrop_id, log_w, log_h)
                if self._active_backdrop_key != bkey or self._active_backdrop_img is None:
                    self._active_backdrop_img = load_backdrop_image(b_path, log_w, log_h)
                    self._active_backdrop_key = bkey
                backdrop_full = self._active_backdrop_img
                backdrop_crop = backdrop_full.crop((zx, zy, zx + zone_w, zy + zone_h))

        # Ensure clip is pre-baked in LRU RAM cache
        eff_render_mode = item.render_mode
        if eff_render_mode == "auto":
            eff_render_mode = "smart_turbo" if (zone_w * zone_h) >= 40000 else "exact"

        if (
            self._active_clip is None
            or self._active_clip.asset_id != asset.id
            or self._active_clip.zone_w != zone_w
            or self._active_clip.zone_h != zone_h
            or self._active_clip.rotation != eff_rot
            or self._active_clip.cache_key[7] != eff_render_mode
            or self._active_clip.cache_key[8] != (backdrop_id or "")
        ):
            self._status_message = f"Optimizing '{asset.name}' ({zone_w}x{zone_h})..."
            little_endian = (
                self.connection.protocol.little_endian_rgb565
                if self.connection.protocol is not None
                else True
            )
            self._active_clip = self.memory.get_or_bake(
                asset_id=asset.id,
                asset_name=asset.name,
                file_path=self.storage.asset_path(asset),
                zone_w=zone_w,
                zone_h=zone_h,
                rotation=eff_rot,
                fit_mode=item.fit_mode,
                fps_cap=item.fps_cap,
                little_endian=little_endian,
                render_mode=eff_render_mode,
                backdrop_id=backdrop_id,
                backdrop_crop=backdrop_crop,
            )
            self._active_clip_pos = (zx, zy)
            self._clip_frame_idx = 0
            self._clip_next_ts = now
            self._clip_loops_done = 0
            self._needs_base_draw = True
            if self.connection.is_connected and self.connection.device:
                proto = self.connection.protocol.name if self.connection.protocol else ""
                self._status_message = f"Connected: {self.connection.device.port} ({proto})"

        clip = self._active_clip
        assert clip is not None

        # Draw static base once on item entry / reconnect / orientation switch
        if self._needs_base_draw:
            frame0 = clip.frames[0]
            with self._preview_lock:
                if backdrop_full is not None:
                    self._canvas.paste(backdrop_full, (0, 0))
                else:
                    draw = ImageDraw.Draw(self._canvas)
                    draw.rectangle((0, 0, log_w, log_h), fill=(0, 0, 0))
                if show_bar:
                    draw = ImageDraw.Draw(self._canvas)
                    draw.line((18, log_h - 34, log_w - 18, log_h - 34), fill=(26, 32, 42), width=1)
                    self._draw_media_status_bar(self._canvas, self._format_status_bar())
                self._canvas.paste(Image.fromarray(frame0.preview_rgb, mode="RGB"), (zx, zy))
                self._preview_version += 1

                if self.connection.is_connected:
                    if backdrop_full is None and not is_full and self.connection.supports_hw_fill_rect():
                        # INSTANT 5ms hardware black clear + send ONLY zone + status bar!
                        if self.connection.fill_rect(0, 0, log_w, log_h, (0, 0, 0)):
                            self.renderer.reset_shadow_to_color((0, 0, 0))
                        if frame0.rgb565_full is not None:
                            self.renderer.present_prebaked_rgb565(
                                zx, zy, clip.zone_w, clip.zone_h, frame0.rgb565_full, already_rotated=True
                            )
                        if show_bar:
                            self.renderer.present(
                                self._canvas,
                                explicit_rects=[DirtyRect(0, log_h - 36, log_w, 36)],
                            )
                    else:
                        self.renderer.present(self._canvas, force_full=True)
            self._clip_frame_idx = 0
            self._clip_next_ts = now + frame0.duration_s
            self._last_status_bar_ts = now
            self._needs_base_draw = False
            self._record_frame_fps(now)
            return min(0.04, frame0.duration_s)

        # Advance animation frame when due
        if not self._paused and clip.frame_count > 1 and now >= self._clip_next_ts:
            next_idx = (self._clip_frame_idx + 1) % clip.frame_count
            if next_idx == 0:
                self._clip_loops_done += 1
            self._clip_frame_idx = next_idx
            bf = clip.frames[next_idx]
            self._clip_next_ts = now + bf.duration_s

            # Fast-path pre-baked multi-rect RGB565 partial transfer!
            if self.connection.is_connected:
                if next_idx == 0 and bf.rgb565_full is not None:
                    self.renderer.present_prebaked_rgb565(
                        zx, zy, clip.zone_w, clip.zone_h, bf.rgb565_full, already_rotated=True
                    )
                else:
                    for patch in bf.patches:
                        if patch.dw > 0 and patch.dh > 0 and patch.rgb565:
                            self.renderer.present_prebaked_rgb565(
                                zx + patch.dx,
                                zy + patch.dy,
                                patch.dw,
                                patch.dh,
                                patch.rgb565,
                                already_rotated=True,
                            )

            with self._preview_lock:
                self._canvas.paste(Image.fromarray(bf.preview_rgb, mode="RGB"), (zx, zy))
                self._preview_version += 1
            self._record_frame_fps(now)

        # Update minimal bottom status bar once per second
        if show_bar and (now - self._last_status_bar_ts) >= 1.0:
            self._last_status_bar_ts = now
            txt = self._format_status_bar()
            if txt != self._last_status_bar_text:
                with self._preview_lock:
                    rect = self._draw_media_status_bar(self._canvas, txt)
                    self._preview_version += 1
                    if self.connection.is_connected:
                        self.renderer.present(self._canvas, explicit_rects=[rect])

        if clip.frame_count <= 1 or self._paused:
            return 0.25
        return max(0.005, min(0.1, self._clip_next_ts - time.monotonic()))

    # ---- Global hotkeys ----

    def _hotkey_specs(self) -> Dict[str, str]:
        s = self.storage.settings
        return {
            "next": s.hotkey_next,
            "wt_toggle": s.hotkey_wt_toggle,
            "task_done": s.hotkey_task_done,
            "task_skip": s.hotkey_task_skip,
            "story": s.hotkey_story,
        }

    def _start_hotkeys(self) -> None:
        # Orientation flip/rotate hotkeys (Ctrl+Alt+R / Ctrl+Alt+H) intentionally not bound
        # so in-game War Thunder keybinds never rotate the display unexpectedly.
        self.input.start(self._hotkey_specs(), nav=self.planner.config.checklist_keys)

    def _stop_hotkeys(self) -> None:
        self.input.stop()

    def _on_hotkey(self, name: str) -> None:
        """RegisterHotKey events (worker thread, never the keyboard hook)."""
        logger.info("Hotkey: %s", name)
        if name == "next":
            if not self._wt_takeover_active:
                self.next_item()
        elif name == "wt_toggle":
            self.toggle_wt_view()
        elif name == "task_done":
            self.planner_toggle_current_done()
        elif name == "task_skip":
            self.planner_skip_current()
        elif name == "story":
            self.toggle_story()

    # ---- Windows System Tray (fixed 2-arg pystray callbacks!) ----

    def _build_tray_menu(self):
        from pystray import Menu, MenuItem

        def _status_label(_item) -> str:
            if self.connection.is_connected and self.connection.device:
                proto = self.connection.protocol.name if self.connection.protocol else ""
                return f"Connected: {self.connection.device.port} ({proto})"
            return "Searching for USB display..."

        def _open_ui(_icon, _item) -> None:
            if self._on_open_ui:
                self._on_open_ui()

        def _next_item(_icon, _item) -> None:
            self.next_item()

        def _toggle_pause(_icon, _item) -> None:
            self.toggle_pause()

        def _force_redraw(_icon, _item) -> None:
            self.force_redraw()

        def _toggle_agy(_icon, _item) -> None:
            self.set_antigravity_auto_takeover(not self.storage.settings.antigravity_auto_takeover)

        def _is_agy_enabled(_item) -> bool:
            return self.storage.settings.antigravity_auto_takeover

        def _agy_status_label(_item) -> str:
            return f"Antigravity: {self._agy_snap.state.value.upper()}"

        def _toggle_claude(_icon, _item) -> None:
            self.set_claude_auto_takeover(not self.storage.settings.claude_auto_takeover)

        def _is_claude_enabled(_item) -> bool:
            return self.storage.settings.claude_auto_takeover

        def _claude_status_label(_item) -> str:
            return f"Claude Code: {self._claude_snap.state.value.upper()}"

        def _toggle_wt(_icon, _item) -> None:
            self.set_wt_auto_takeover(not self.storage.settings.wt_auto_takeover)

        def _is_wt_enabled(_item) -> bool:
            return self.storage.settings.wt_auto_takeover

        def _switch_wt_view(_icon, _item) -> None:
            self.toggle_wt_view()

        def _wt_view_label(_item) -> str:
            cur = "MAP" if self._wt_active_view == "map" else "RADAR"
            return f"WT Switch Radar / Map ({cur} • Ctrl+Alt+M)"

        def _exit(_icon, _item) -> None:
            if self._on_exit_app:
                self._on_exit_app()
            else:
                self.stop()

        def _make_rot_item(label: str, deg: int) -> MenuItem:
            def _on_rot(_icon, _item) -> None:
                self.set_rotation(deg)

            def _is_rot(_item) -> bool:
                return self.storage.settings.rotation == deg

            return MenuItem(label, _on_rot, checked=_is_rot, radio=True)

        def _make_bright_item(pct: int) -> MenuItem:
            def _on_b(_icon, _item) -> None:
                self.set_brightness(pct)

            def _is_b(_item) -> bool:
                return self.connection.brightness == pct

            return MenuItem("Off (0%)" if pct == 0 else f"{pct}%", _on_b, checked=_is_b, radio=True)

        orient_menu = Menu(
            _make_rot_item("0° Vertical", 0),
            _make_rot_item("180° Vertical Flipped", 180),
            _make_rot_item("90° Horizontal", 90),
            _make_rot_item("270° Horizontal Flipped", 270),
        )
        bright_menu = Menu(*[_make_bright_item(b) for b in (100, 80, 60, 40, 20, 10, 0)])

        def _make_mode_item(key: str, label: str) -> MenuItem:
            return MenuItem(label, lambda _i, _it: self.set_screen_mode(key),
                            checked=lambda _it: self.screen_mode == key, radio=True)

        mode_menu = Menu(
            _make_mode_item("auto", "Auto (everything takes turns)"),
            _make_mode_item("calendar", "Calendar only"),
            _make_mode_item("claude", "Claude only"),
            _make_mode_item("tokens", "Claude tokens only"),
            _make_mode_item("tokens_agy", "Antigravity tokens only"),
            _make_mode_item("tokens_gpt", "ChatGPT Codex tokens only"),
            _make_mode_item("tokens_war", "Token Wars (weekly burn)"),
            _make_mode_item("media", "Playlist only"),
        )

        return Menu(
            MenuItem("Open Mini Display Studio", _open_ui, default=True),
            MenuItem(_status_label, None, enabled=False),
            MenuItem(_agy_status_label, None, enabled=False),
            MenuItem(_claude_status_label, None, enabled=False),
            Menu.SEPARATOR,
            MenuItem("Antigravity Auto-Monitor", _toggle_agy, checked=_is_agy_enabled),
            MenuItem("Claude Code Auto-Monitor", _toggle_claude, checked=_is_claude_enabled),
            MenuItem("War Thunder Auto-MFD (8111)", _toggle_wt, checked=_is_wt_enabled),
            MenuItem(_wt_view_label, _switch_wt_view),
            MenuItem("Next Playlist Item (Ctrl+Alt+S)", _next_item),
            MenuItem("Screen Mode (Up+Down)", mode_menu),
            MenuItem(lambda _it: "Close Checklist" if self._checklist.is_open else "Checklist on Screen",
                     lambda _i, _it: self.toggle_checklist()),
            MenuItem("Planner: Mark Done (Ctrl+Alt+D)", lambda _i, _it: self.planner_toggle_current_done()),
            MenuItem("Planner: Skip (Ctrl+Alt+X)", lambda _i, _it: self.planner_skip_current()),
            MenuItem(lambda _it: "Stop Story" if self._cinema.active else "Play a Story (Ctrl+Alt+P)",
                     lambda _i, _it: self.toggle_story()),
            MenuItem(
                lambda _item: "Resume Playback" if self._paused else "Pause Playback",
                _toggle_pause,
            ),
            MenuItem("Orientation", orient_menu),
            MenuItem("Brightness", bright_menu),
            MenuItem("Force Redraw", _force_redraw),
            Menu.SEPARATOR,
            MenuItem("Exit", _exit),
        )

    def _start_tray_thread(self) -> None:
        try:
            import pystray
        except ImportError:
            logger.warning("pystray not installed; tray icon disabled")
            return

        def _run_tray() -> None:
            # Retry if Windows boot launches before Explorer's System Tray is ready
            for attempt in range(6):
                if self._stop_event.is_set():
                    return
                try:
                    self._tray_icon = pystray.Icon(
                        "mini_display_studio",
                        icon=make_tray_icon_image(self.connection.is_connected),
                        title="Mini Display Studio",
                        menu=self._build_tray_menu(),
                    )
                    self._tray_icon.run()
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.warning("System tray attempt %d failed: %s", attempt + 1, exc)
                    self._tray_icon = None
                    self._stop_event.wait(timeout=3.0)

        self._tray_thread = threading.Thread(target=_run_tray, name="studio-tray", daemon=True)
        self._tray_thread.start()

    def _update_tray(self) -> None:
        icon = self._tray_icon
        if icon is None:
            return
        try:
            icon.icon = make_tray_icon_image(self.connection.is_connected)
            snap = self.get_snapshot()
            icon.title = f"Mini Display Studio — {snap.port} | {snap.active_item_name}"
            icon.update_menu()
        except Exception:  # noqa: BLE001
            pass
