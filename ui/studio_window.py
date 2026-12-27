"""Mini Display Studio — Custom dark desktop UI with live preview, playlist queue, library, templates & RAM manager."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import uuid
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

import customtkinter as ctk
import numpy as np
from PIL import Image, ImageTk

from core.autostart import is_autostart_enabled, set_autostart
from core.planner import CATEGORIES, REPEAT_LABELS, WEEK_LABELS, fmt_hhmm, parse_birth, parse_hhmm
from core.routine import SUBJECT_LABELS, TRAINING_ITEMS, WEEKDAYS
from core.playlist_engine import EngineSnapshot, PlaylistEngine
from core.storage import (
    SUPPORTED_MEDIA_EXTS,
    ZONE_PRESETS,
    PlaylistItem,
    StudioStorage,
    TemplatePreset,
)

logger = logging.getLogger("mini_display.ui")

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

# Matte Graphite Hardware Controller Palette (neutral obsidian + restrained Signal Orange)
BG_APP = "#0C0C0E"
BG_PANEL = "#121215"
BG_CARD = "#18181C"
BG_CARD_ACTIVE = "#1F1F24"
BG_INPUT = "#111114"
BG_BTN = "#232329"
BG_BTN_HOVER = "#2E2E36"
BG_BTN_PRIMARY = "#ECECF0"
BG_BTN_PRIMARY_HOVER = "#FFFFFF"
TEXT_ON_PRIMARY = "#0E0E10"
BG_BTN_DANGER = "#24191B"
BG_BTN_DANGER_HOVER = "#352125"
BORDER_DANGER = "#3D2529"

BORDER_SUBTLE = "#26262C"
BORDER_STRONG = "#383842"
BORDER_ACCENT = "#E56B2E"

TEXT_PRIMARY = "#F2F2F5"
TEXT_SECONDARY = "#B8B8C2"
TEXT_MUTED = "#7A7A86"

ACCENT = "#E56B2E"
ACCENT_HOVER = "#F07A3E"
STATUS_OK = "#34C77B"
STATUS_WARN = "#E0A43B"
STATUS_ERR = "#E06C75"
STATUS_INFO = "#E56B2E"

# Shared widget kwargs for crisp hardware consistency
OPT_MENU_STYLE = dict(
    fg_color=BG_INPUT,
    button_color=BG_BTN,
    button_hover_color=BG_BTN_HOVER,
    dropdown_fg_color=BG_CARD,
    dropdown_hover_color=BG_BTN_HOVER,
    text_color=TEXT_PRIMARY,
)
ENTRY_STYLE = dict(
    fg_color=BG_INPUT,
    border_color=BORDER_SUBTLE,
    border_width=1,
    text_color=TEXT_PRIMARY,
)
SWITCH_STYLE = dict(
    progress_color=ACCENT,
    fg_color="#2A2A32",
    button_color="#E4E4E8",
    button_hover_color="#FFFFFF",
)
CHECKBOX_STYLE = dict(
    fg_color=ACCENT,
    hover_color=ACCENT_HOVER,
    border_color=BORDER_STRONG,
    checkmark_color=TEXT_ON_PRIMARY,
)
SLIDER_STYLE = dict(
    fg_color="#24242B",
    progress_color=ACCENT,
    button_color="#F2F2F5",
    button_hover_color="#FFFFFF",
)

ORIENT_OPTIONS = {
    "0° V": 0,
    "180° V": 180,
    "90° H": 90,
    "270° H": 270,
}
ORIENT_REV = {v: k for k, v in ORIENT_OPTIONS.items()}

ITEM_ORIENT_LABELS = ["Global", "0° V", "90° H", "180° V", "270° H"]
ITEM_ORIENT_TO_VAL = {
    "Global": "global",
    "0° V": "0",
    "90° H": "90",
    "180° V": "180",
    "270° H": "270",
}
ITEM_ORIENT_FROM_VAL = {v: k for k, v in ITEM_ORIENT_TO_VAL.items()}

ZONE_LABEL_TO_KEY = {v["label"]: k for k, v in ZONE_PRESETS.items()}
ZONE_KEY_TO_LABEL = {k: v["label"] for k, v in ZONE_PRESETS.items()}

RENDER_MODE_TO_VAL = {
    "Auto (Turbo Full-Screen)": "auto",
    "Smart Turbo (Tiles)": "smart_turbo",
    "Exact (Lossless)": "exact",
}
RENDER_MODE_FROM_VAL = {v: k for k, v in RENDER_MODE_TO_VAL.items()}


class MiniDisplayStudioApp(ctk.CTk):
    """Main desktop Studio window (closing hides to Windows System Tray)."""

    def __init__(
        self,
        storage: StudioStorage,
        app_script_path: Path,
        *,
        start_minimized: bool = False,
        engine: Optional[PlaylistEngine] = None,
        show_event: Optional[threading.Event] = None,
        exit_event: Optional[threading.Event] = None,
    ) -> None:
        super().__init__()
        self.storage = storage
        self.app_script_path = app_script_path

        self.title("Mini Display Studio — 3.5\" IPS Controller")
        self.geometry("1220x740")
        self.minsize(980, 660)
        self.configure(fg_color=BG_APP)
        self._apply_window_icon()
        # Re-apply after CTk's delayed default icon hook (~200ms) so taskbar/titlebar stays custom
        self.after(250, self._apply_window_icon)
        self.after(260, self._apply_dark_titlebar)

        self._is_visible = not start_minimized
        self._pending_show = show_event or threading.Event()
        self._pending_exit = exit_event or threading.Event()
        self._last_preview_ver = -1
        self._last_active_item_id: Optional[str] = None
        self._thumb_refs: Dict[str, ctk.CTkImage] = {}
        self._preview_ctk_img: Optional[ctk.CTkImage] = None
        self._playlist_cards: Dict[str, ctk.CTkFrame] = {}
        self._selected_tpl_id: Optional[str] = next(iter(storage.templates.keys()), None)

        self._owns_engine = engine is None
        self.engine = engine or PlaylistEngine(
            storage,
            on_open_ui=self._request_show_from_tray,
            on_exit_app=self._request_exit_from_tray,
        )

        self._build_layout()
        self._apply_dark_titlebar()
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        # Start engine + tray icon (only when this window created the engine itself)
        if self._owns_engine:
            self.engine.start(enable_tray=True)

        if start_minimized:
            self.withdraw()
        else:
            self.after(50, self.show_window)

        # Schedule lightweight UI refresh loops (fast signal poll works even when minimized!)
        self.after(120, self._poll_ui_signals)
        self.after(120, self._poll_preview_and_status)
        self.after(1500, self._poll_memory_tab)

    def report_callback_exception(self, exc, val, tb) -> None:
        """Log every Tk UI callback exception to data/studio.log instead of dropping it silently."""
        logger.error("Unhandled Tkinter UI callback error", exc_info=(exc, val, tb))

    # =========================================================================
    # WINDOW / TRAY LIFECYCLE
    # =========================================================================

    def _apply_window_icon(self) -> None:
        ico_path = self.app_script_path.parent / "assets" / "mini_display_studio.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(default=str(ico_path))
                self.wm_iconbitmap(str(ico_path))
            except Exception:  # noqa: BLE001
                pass

    def _get_top_hwnd(self) -> int:
        self.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        hwnd = user32.GetParent(self.winfo_id())
        return int(hwnd or self.winfo_id())

    def _apply_dark_titlebar(self) -> None:
        """Match Windows 11 native title bar & window border seamlessly to matte obsidian #0C0C0E."""
        if sys.platform != "win32":
            return
        try:
            hwnd = self._get_top_hwnd()
            dwmapi = ctypes.windll.dwmapi
            dwmapi.DwmSetWindowAttribute.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            # DWMWA_USE_IMMERSIVE_DARK_MODE (20) = 1
            dark = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            # DWMWA_CAPTION_COLOR (35) = COLORREF 0x00BBGGRR (#0C0C0E -> 0x000E0C0C)
            caption_col = ctypes.c_int(0x000E0C0C)
            dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_col), ctypes.sizeof(caption_col))
            # DWMWA_BORDER_COLOR (34) = #26262C -> 0x002C2626
            border_col = ctypes.c_int(0x002C2626)
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col))
        except Exception:  # noqa: BLE001
            pass

    def _request_show_from_tray(self) -> None:
        """Thread-safe wake request (called from pystray or single-instance wake thread)."""
        self._pending_show.set()

    def _request_exit_from_tray(self) -> None:
        """Thread-safe exit request (called from pystray thread)."""
        self._pending_exit.set()

    def _poll_ui_signals(self) -> None:
        """Main-thread Tk poller for thread-safe show/exit requests from tray & single-instance."""
        if self._pending_exit.is_set():
            self._pending_exit.clear()
            self.quit_completely()
            return
        if self._pending_show.is_set():
            self._pending_show.clear()
            self.show_window()
        self.after(150, self._poll_ui_signals)

    def show_window(self) -> None:
        self._is_visible = True
        try:
            self.state("normal")
        except Exception:  # noqa: BLE001
            pass
        self.deiconify()
        if sys.platform == "win32":
            try:
                hwnd = self._get_top_hwnd()
                user32 = ctypes.windll.user32
                user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
                user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass
        self._apply_dark_titlebar()
        self.lift()
        self.attributes("-topmost", True)
        self.focus_force()
        self.after(250, lambda: self.attributes("-topmost", False))
        self._refresh_memory_panel()

    def hide_to_tray(self) -> None:
        self._is_visible = False
        self.withdraw()

    def quit_completely(self) -> None:
        self._is_visible = False
        try:
            self.engine.stop()
        finally:
            self.destroy()

    # =========================================================================
    # LAYOUT BUILDER
    # =========================================================================

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=0, minsize=324)
        self.grid_columnconfigure(1, weight=0, minsize=1)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ---- LEFT SIDEBAR: Hardware Preview & Device Controls ----
        left = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=0, width=324)
        left.grid(row=0, column=0, sticky="nsew")
        left.grid_propagate(False)

        # Subtle 1px vertical architectural divider
        ctk.CTkFrame(self, fg_color=BORDER_SUBTLE, corner_radius=0, width=1).grid(row=0, column=1, sticky="nsew")

        # Header
        hdr = ctk.CTkFrame(left, fg_color="transparent")
        hdr.pack(fill="x", padx=18, pady=(16, 10))
        title_row = ctk.CTkFrame(hdr, fg_color="transparent")
        title_row.pack(fill="x")
        ctk.CTkLabel(
            title_row,
            text="MINI DISPLAY",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkLabel(
            title_row,
            text="STUDIO",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=ACCENT,
        ).pack(side="left", padx=(6, 0), pady=(2, 0))
        # Compact window actions in the header (closing the window also hides to tray)
        ctk.CTkButton(
            title_row,
            text="Exit",
            width=46,
            height=24,
            corner_radius=6,
            fg_color=BG_BTN_DANGER,
            hover_color=BG_BTN_DANGER_HOVER,
            border_width=1,
            border_color=BORDER_DANGER,
            text_color=STATUS_ERR,
            font=ctk.CTkFont(size=11),
            command=self.quit_completely,
        ).pack(side="right")
        ctk.CTkButton(
            title_row,
            text="Hide",
            width=46,
            height=24,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=11),
            command=self.hide_to_tray,
        ).pack(side="right", padx=(0, 6))

        self.lbl_conn = ctk.CTkLabel(
            hdr,
            text="● Searching for USB display...",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=STATUS_WARN,
        )
        self.lbl_conn.pack(anchor="w", pady=(3, 0))

        # Machined Hardware Preview Bezel
        bezel_shell = ctk.CTkFrame(
            left,
            fg_color="#16161A",
            corner_radius=10,
            border_width=1,
            border_color=BORDER_STRONG,
            width=288,
            height=284,
        )
        bezel_shell.pack(padx=18, pady=(2, 10))
        bezel_shell.pack_propagate(False)

        bezel = ctk.CTkFrame(
            bezel_shell,
            fg_color="#050506",
            corner_radius=6,
            border_width=1,
            border_color="#232329",
            width=274,
            height=270,
        )
        bezel.place(relx=0.5, rely=0.5, anchor="center")
        bezel.pack_propagate(False)

        self.lbl_preview = ctk.CTkLabel(bezel, text="NO SIGNAL", font=ctk.CTkFont(family="Consolas", size=11), text_color=TEXT_MUTED)
        self.lbl_preview.place(relx=0.5, rely=0.5, anchor="center")

        # Now Playing + Progress + Live Telemetry
        np_box = ctk.CTkFrame(left, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        np_box.pack(fill="x", padx=18, pady=(0, 8))

        self.lbl_now_playing = ctk.CTkLabel(
            np_box,
            text="Now Playing: -",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_now_playing.pack(fill="x", padx=12, pady=(8, 4))

        self.progress_bar = ctk.CTkProgressBar(np_box, height=4, progress_color=ACCENT, fg_color="#27272F", corner_radius=2)
        self.progress_bar.pack(fill="x", padx=12, pady=(0, 6))
        self.progress_bar.set(0.0)

        meta_row = ctk.CTkFrame(np_box, fg_color="transparent")
        meta_row.pack(fill="x", padx=12, pady=(0, 8))
        self.lbl_progress = ctk.CTkLabel(meta_row, text="Idle", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED)
        self.lbl_progress.pack(side="left")
        self.lbl_perf = ctk.CTkLabel(meta_row, text="0.0 FPS · 0 KB/s", font=ctk.CTkFont(family="Consolas", size=11), text_color=TEXT_SECONDARY)
        self.lbl_perf.pack(side="right")

        # Transport Controls (Tactile Graphite Keycaps)
        tr = ctk.CTkFrame(left, fg_color="transparent")
        tr.pack(fill="x", padx=18, pady=(0, 10))
        tr.grid_columnconfigure((0, 1, 2, 3), weight=1)

        ctk.CTkButton(tr, text="◀ Prev", height=30, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_PRIMARY, border_width=1, border_color=BORDER_SUBTLE, command=self.engine.prev_item).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        self.btn_pause = ctk.CTkButton(tr, text="⏸ Pause", height=30, corner_radius=6, fg_color=BG_BTN_PRIMARY, hover_color=BG_BTN_PRIMARY_HOVER, text_color=TEXT_ON_PRIMARY, font=ctk.CTkFont(size=12, weight="bold"), command=self.engine.toggle_pause)
        self.btn_pause.grid(row=0, column=1, padx=2, sticky="ew")
        ctk.CTkButton(tr, text="Next ▶", height=30, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_PRIMARY, border_width=1, border_color=BORDER_SUBTLE, command=self.engine.next_item).grid(row=0, column=2, padx=2, sticky="ew")
        ctk.CTkButton(tr, text="↻", width=34, height=30, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, border_width=1, border_color=BORDER_SUBTLE, command=self.engine.force_redraw).grid(row=0, column=3, padx=(4, 0), sticky="ew")

        # Global Orientation Selector (Vertical / Horizontal)
        ctk.CTkLabel(left, text="ORIENTATION", font=ctk.CTkFont(family="Consolas", size=10, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=18, pady=(2, 4))
        self.seg_orient = ctk.CTkSegmentedButton(
            left,
            values=list(ORIENT_OPTIONS.keys()),
            command=self._on_global_orient_change,
            fg_color=BG_INPUT,
            selected_color=BG_BTN_HOVER,
            selected_hover_color=BORDER_STRONG,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_CARD,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
            height=28,
        )
        self.seg_orient.set(ORIENT_REV.get(self.storage.settings.rotation, "0° V"))
        self.seg_orient.pack(fill="x", padx=18, pady=(0, 10))

        # Brightness Slider
        br_row = ctk.CTkFrame(left, fg_color="transparent")
        br_row.pack(fill="x", padx=18, pady=(0, 2))
        ctk.CTkLabel(br_row, text="BRIGHTNESS", font=ctk.CTkFont(family="Consolas", size=10, weight="bold"), text_color=TEXT_MUTED).pack(side="left")
        self.lbl_bright = ctk.CTkLabel(br_row, text=f"{self.storage.settings.brightness}%", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_bright.pack(side="right")

        self.slider_bright = ctk.CTkSlider(
            left,
            from_=0,
            to=100,
            number_of_steps=20,
            command=self._on_brightness_slide,
            **SLIDER_STYLE,
        )
        self.slider_bright.set(self.storage.settings.brightness)
        self.slider_bright.pack(fill="x", padx=18, pady=(0, 10))

        # Bottom quick actions: Antigravity Auto-Monitor + Auto-Launch + Hide to Tray
        foot = ctk.CTkFrame(left, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        foot.pack(fill="x", side="bottom", padx=18, pady=12)

        agy_row = ctk.CTkFrame(foot, fg_color="transparent")
        agy_row.pack(fill="x", padx=12, pady=(10, 4))
        self.var_agy_auto = ctk.BooleanVar(value=self.storage.settings.antigravity_auto_takeover)
        ctk.CTkSwitch(
            agy_row,
            text="Antigravity Auto-HUD",
            variable=self.var_agy_auto,
            command=self._on_toggle_agy_auto,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            **SWITCH_STYLE,
        ).pack(side="left")
        self.lbl_agy_badge = ctk.CTkLabel(
            agy_row,
            text="OFFLINE",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=TEXT_MUTED,
        )
        self.lbl_agy_badge.pack(side="right")

        claude_row = ctk.CTkFrame(foot, fg_color="transparent")
        claude_row.pack(fill="x", padx=12, pady=(2, 10))
        self.var_claude_auto = ctk.BooleanVar(value=self.storage.settings.claude_auto_takeover)
        ctk.CTkSwitch(
            claude_row,
            text="Claude Code Auto-HUD",
            variable=self.var_claude_auto,
            command=self._on_toggle_claude_auto,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_PRIMARY,
            **SWITCH_STYLE,
        ).pack(side="left")
        self.lbl_claude_badge = ctk.CTkLabel(
            claude_row,
            text="OFFLINE",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=TEXT_MUTED,
        )
        self.lbl_claude_badge.pack(side="right")

        # ---- RIGHT WORKSPACE: Multi-Tab Studio ----
        right = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        right.grid(row=0, column=2, sticky="nsew", padx=14, pady=12)
        right.grid_rowconfigure(0, weight=1)
        right.grid_columnconfigure(0, weight=1)

        self.tabs = ctk.CTkTabview(
            right,
            fg_color=BG_PANEL,
            border_width=1,
            border_color=BORDER_SUBTLE,
            segmented_button_fg_color=BG_INPUT,
            segmented_button_selected_color=BG_BTN_HOVER,
            segmented_button_selected_hover_color=BORDER_STRONG,
            segmented_button_unselected_color=BG_INPUT,
            segmented_button_unselected_hover_color=BG_CARD,
            text_color=TEXT_PRIMARY,
            corner_radius=10,
            command=self._on_tab_change,
        )
        self.tabs.grid(row=0, column=0, sticky="nsew")

        self.tab_planner = self.tabs.add("Planner")
        self.tab_playlist = self.tabs.add("Playlist")
        self.tab_library = self.tabs.add("Library")
        self.tab_templates = self.tabs.add("Templates")
        self.tab_wt = self.tabs.add("War Thunder")
        self.tab_memory = self.tabs.add("Settings")

        self._wt_raw_ctk: Optional[ctk.CTkImage] = None
        self._wt_iso_ctk: Optional[ctk.CTkImage] = None
        self._wt_last_raw_snap: Optional[np.ndarray] = None
        self._rwr_last_raw_snap: Optional[np.ndarray] = None
        self._wt_snap_kind: str = "radar"

        # Tabs are built the first time they are opened (fast start, low memory)
        self._tab_builders = {
            "Planner": self._build_planner_tab,
            "Playlist": self._build_playlist_tab,
            "Library": self._build_library_tab,
            "Templates": self._build_templates_tab,
            "War Thunder": self._build_warthunder_tab,
            "Settings": self._build_memory_tab,
        }
        self._tabs_built: set = set()
        self._ensure_tab("Planner")
        self.tabs.set("Planner")

    def _on_tab_change(self) -> None:
        self._ensure_tab(self.tabs.get())

    def _ensure_tab(self, name: str) -> None:
        if name in self._tabs_built:
            return
        self._tabs_built.add(name)
        try:
            self._tab_builders[name]()
        except Exception:  # noqa: BLE001
            logger.exception("Building tab %s failed", name)

    def _goto_tab(self, name: str) -> None:
        self._ensure_tab(name)
        self.tabs.set(name)

    # =========================================================================
    # TAB 1: PLAYLIST QUEUE
    # =========================================================================

    def _build_playlist_tab(self) -> None:
        bar = ctk.CTkFrame(self.tab_playlist, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=(6, 8))

        ctk.CTkButton(
            bar,
            text="+ Upload Video / GIF & Queue",
            height=34,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._upload_media_dialog(auto_queue=True),
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            bar,
            text="+ Queue Template",
            height=34,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            text_color=TEXT_PRIMARY,
            border_width=1,
            border_color=BORDER_SUBTLE,
            command=self._quick_queue_template_dialog,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            bar,
            text="Items cycle in order by Seconds or Loop Count — auto-saved across restarts.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
        ).pack(side="right")

        self.playlist_scroll = ctk.CTkScrollableFrame(self.tab_playlist, fg_color="transparent")
        self.playlist_scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self._rebuild_playlist_cards()

    def _rebuild_playlist_cards(self) -> None:
        if not hasattr(self, "playlist_scroll"):
            return
        for child in self.playlist_scroll.winfo_children():
            child.destroy()
        self._playlist_cards.clear()

        if not self.storage.playlist:
            ctk.CTkLabel(
                self.playlist_scroll,
                text="Playlist is empty.\nClick '+ Upload Video / GIF & Queue' or add items from Media Library / Templates.",
                text_color=TEXT_MUTED,
                font=ctk.CTkFont(size=13),
                justify="center",
            ).pack(pady=48)
            return

        snap = self.engine.get_snapshot()
        for idx, item in enumerate(self.storage.playlist):
            is_active = item.id == snap.active_item_id
            card = ctk.CTkFrame(
                self.playlist_scroll,
                fg_color=BG_CARD_ACTIVE if is_active else BG_CARD,
                corner_radius=8,
                border_width=1,
                border_color=BORDER_ACCENT if is_active else BORDER_SUBTLE,
            )
            card.pack(fill="x", padx=4, pady=5)
            self._playlist_cards[item.id] = card

            # Row 1: Order, Enable, Title, Kind badge, Play/Move/Remove buttons
            r1 = ctk.CTkFrame(card, fg_color="transparent")
            r1.pack(fill="x", padx=10, pady=(8, 4))

            ctk.CTkLabel(
                r1,
                text=f"{idx + 1:02d}",
                width=28,
                font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
                text_color=ACCENT if is_active else TEXT_MUTED,
            ).pack(side="left")

            var_en = ctk.BooleanVar(value=item.enabled)
            ctk.CTkCheckBox(
                r1,
                text="",
                width=24,
                variable=var_en,
                command=lambda it=item, v=var_en: self._update_playlist_item(it, enabled=v.get()),
                **CHECKBOX_STYLE,
            ).pack(side="left", padx=(2, 4))

            badge_txt = "TEMPLATE"
            if item.kind == "media":
                asset = self.storage.assets.get(item.ref_id)
                badge_txt = asset.media_type.upper() if asset else "MEDIA"

            ctk.CTkLabel(
                r1,
                text=badge_txt,
                fg_color=BG_BTN,
                corner_radius=4,
                padx=7,
                pady=2,
                font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
                text_color=TEXT_SECONDARY,
            ).pack(side="left", padx=(0, 8))

            ctk.CTkLabel(
                r1,
                text=item.name,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=TEXT_PRIMARY,
            ).pack(side="left")

            # Right action buttons
            ctk.CTkButton(
                r1,
                text="✕",
                width=28,
                height=26,
                corner_radius=6,
                fg_color=BG_BTN_DANGER,
                hover_color=BG_BTN_DANGER_HOVER,
                border_width=1,
                border_color=BORDER_DANGER,
                text_color=STATUS_ERR,
                command=lambda iid=item.id: self._remove_playlist_item(iid),
            ).pack(side="right", padx=(4, 0))
            ctk.CTkButton(
                r1,
                text="▼",
                width=28,
                height=26,
                corner_radius=6,
                fg_color=BG_BTN,
                hover_color=BG_BTN_HOVER,
                text_color=TEXT_SECONDARY,
                command=lambda i=idx: self._move_playlist_item(i, +1),
            ).pack(side="right", padx=2)
            ctk.CTkButton(
                r1,
                text="▲",
                width=28,
                height=26,
                corner_radius=6,
                fg_color=BG_BTN,
                hover_color=BG_BTN_HOVER,
                text_color=TEXT_SECONDARY,
                command=lambda i=idx: self._move_playlist_item(i, -1),
            ).pack(side="right", padx=2)
            ctk.CTkButton(
                r1,
                text="▶ Play",
                width=62,
                height=26,
                corner_radius=6,
                fg_color=BG_BTN_PRIMARY if is_active else BG_BTN,
                hover_color=BG_BTN_PRIMARY_HOVER if is_active else BG_BTN_HOVER,
                text_color=TEXT_ON_PRIMARY if is_active else TEXT_PRIMARY,
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda iid=item.id: self.engine.play_item_by_id(iid),
            ).pack(side="right", padx=(0, 4))

            # Row 2: Advance Mode (Seconds / Loops / Forever), Count/Sec, Orientation, Zone Size
            r2 = ctk.CTkFrame(card, fg_color="transparent")
            r2.pack(fill="x", padx=12, pady=(2, 10))

            ctk.CTkLabel(r2, text="Cycle:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
            mode_choices = ["seconds", "loops", "forever"] if item.kind == "media" else ["seconds", "forever"]
            cur_mode = item.advance_mode if item.advance_mode in mode_choices else "seconds"
            cmb_mode = ctk.CTkOptionMenu(
                r2,
                values=mode_choices,
                width=92,
                height=26,
                command=lambda val, it=item: self._update_playlist_item(it, advance_mode=val, rebuild=True),
                **OPT_MENU_STYLE,
            )
            cmb_mode.set(cur_mode)
            cmb_mode.pack(side="left", padx=(0, 6))

            if cur_mode == "loops":
                ctk.CTkLabel(r2, text="Times:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 3))
                ent = ctk.CTkEntry(r2, width=48, height=26, **ENTRY_STYLE)
                ent.insert(0, str(item.loop_count))
                ent.pack(side="left", padx=(0, 8))
                ent.bind("<FocusOut>", lambda _e, it=item, w=ent: self._parse_int_field(it, "loop_count", w.get(), 1, 999))
                ent.bind("<Return>", lambda _e, it=item, w=ent: self._parse_int_field(it, "loop_count", w.get(), 1, 999))
            elif cur_mode == "seconds":
                ctk.CTkLabel(r2, text="Sec:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 3))
                ent = ctk.CTkEntry(r2, width=52, height=26, **ENTRY_STYLE)
                ent.insert(0, str(int(item.duration_s)))
                ent.pack(side="left", padx=(0, 8))
                ent.bind("<FocusOut>", lambda _e, it=item, w=ent: self._parse_float_field(it, "duration_s", w.get(), 2.0, 3600.0))
                ent.bind("<Return>", lambda _e, it=item, w=ent: self._parse_float_field(it, "duration_s", w.get(), 2.0, 3600.0))

            ctk.CTkLabel(r2, text="Orient:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(4, 4))
            cmb_or = ctk.CTkOptionMenu(
                r2,
                values=ITEM_ORIENT_LABELS,
                width=84,
                height=26,
                command=lambda val, it=item: self._update_playlist_item(it, orientation=ITEM_ORIENT_TO_VAL[val]),
                **OPT_MENU_STYLE,
            )
            cmb_or.set(ITEM_ORIENT_FROM_VAL.get(item.orientation, "Global"))
            cmb_or.pack(side="left", padx=(0, 8))

            if item.kind == "media":
                cmb_zone = ctk.CTkOptionMenu(
                    r2,
                    values=list(ZONE_LABEL_TO_KEY.keys()),
                    width=190,
                    height=26,
                    command=lambda val, it=item: self._update_playlist_item(it, zone_preset=ZONE_LABEL_TO_KEY[val]),
                    **OPT_MENU_STYLE,
                )
                cmb_zone.set(ZONE_KEY_TO_LABEL.get(item.zone_preset, ZONE_PRESETS["balanced_160"]["label"]))
                cmb_zone.pack(side="left", padx=(0, 8))

                var_bar = ctk.BooleanVar(value=item.show_status_bar)
                ctk.CTkCheckBox(
                    r2,
                    text="Status Bar",
                    variable=var_bar,
                    width=88,
                    font=ctk.CTkFont(size=11),
                    text_color=TEXT_SECONDARY,
                    command=lambda it=item, v=var_bar: self._update_playlist_item(it, show_status_bar=v.get()),
                    **CHECKBOX_STYLE,
                ).pack(side="left")

                # Row 3: Smart Turbo Mode + Full-Screen Backdrop Wallpaper + FPS Cap
                r3 = ctk.CTkFrame(card, fg_color="transparent")
                r3.pack(fill="x", padx=12, pady=(0, 8))

                ctk.CTkLabel(r3, text="Mode:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
                cmb_rm = ctk.CTkOptionMenu(
                    r3,
                    values=list(RENDER_MODE_TO_VAL.keys()),
                    width=176,
                    height=24,
                    command=lambda val, it=item: self._update_playlist_item(it, render_mode=RENDER_MODE_TO_VAL[val]),
                    **OPT_MENU_STYLE,
                )
                cmb_rm.set(RENDER_MODE_FROM_VAL.get(item.render_mode, "Auto (Turbo Full-Screen)"))
                cmb_rm.pack(side="left", padx=(0, 10))

                # Backdrop Wallpaper selector (images in Media Library)
                bg_map: Dict[str, Optional[str]] = {"Backdrop: Pure Black": None}
                bg_rev: Dict[Optional[str], str] = {None: "Backdrop: Pure Black"}
                for a in self.storage.assets.values():
                    if a.media_type == "image":
                        lbl = f"Wallpaper: {a.name[:16]}"
                        bg_map[lbl] = a.id
                        bg_rev[a.id] = lbl

                cmb_bg = ctk.CTkOptionMenu(
                    r3,
                    values=list(bg_map.keys()),
                    width=164,
                    height=24,
                    command=lambda val, it=item, m=bg_map: self._update_playlist_item(it, backdrop_asset_id=m.get(val)),
                    **OPT_MENU_STYLE,
                )
                cmb_bg.set(bg_rev.get(item.backdrop_asset_id, "Backdrop: Pure Black"))
                cmb_bg.pack(side="left", padx=(0, 10))

                ctk.CTkLabel(r3, text="Max FPS:", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left", padx=(0, 4))
                cmb_fps = ctk.CTkOptionMenu(
                    r3,
                    values=["10", "15", "20", "24", "30"],
                    width=62,
                    height=24,
                    command=lambda val, it=item: self._update_playlist_item(it, fps_cap=int(val)),
                    **OPT_MENU_STYLE,
                )
                cmb_fps.set(str(item.fps_cap) if str(item.fps_cap) in ("10", "15", "20", "24", "30") else "24")
                cmb_fps.pack(side="left")

    def _update_playlist_item(self, item: PlaylistItem, *, rebuild: bool = False, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(item, k, v)
        self.storage.save()
        self.engine.notify_playlist_changed()
        if rebuild:
            self._rebuild_playlist_cards()

    def _parse_int_field(self, item: PlaylistItem, attr: str, raw: str, lo: int, hi: int) -> None:
        try:
            val = max(lo, min(hi, int(raw.strip())))
            setattr(item, attr, val)
            self.storage.save()
        except ValueError:
            pass

    def _parse_float_field(self, item: PlaylistItem, attr: str, raw: str, lo: float, hi: float) -> None:
        try:
            val = max(lo, min(hi, float(raw.strip())))
            setattr(item, attr, val)
            self.storage.save()
        except ValueError:
            pass

    def _move_playlist_item(self, index: int, delta: int) -> None:
        new_idx = index + delta
        if 0 <= new_idx < len(self.storage.playlist):
            pl = self.storage.playlist
            pl[index], pl[new_idx] = pl[new_idx], pl[index]
            self.storage.save()
            self._rebuild_playlist_cards()

    def _remove_playlist_item(self, item_id: str) -> None:
        self.storage.playlist = [it for it in self.storage.playlist if it.id != item_id]
        self.storage.save()
        self.engine.notify_playlist_changed()
        self._rebuild_playlist_cards()

    def _quick_queue_template_dialog(self) -> None:
        if not self.storage.templates:
            return
        # Queue next template or open Templates tab if multiple
        tpls = list(self.storage.templates.values())
        if len(tpls) == 1:
            self.storage.add_playlist_template(tpls[0].id)
            self.engine.notify_playlist_changed()
            self._rebuild_playlist_cards()
            return

        dlg = ctk.CTkToplevel(self)
        dlg.title("Add Template to Playlist")
        dlg.geometry("340x240")
        dlg.configure(fg_color=BG_PANEL)
        dlg.grab_set()
        ctk.CTkLabel(dlg, text="Choose a saved template:", font=ctk.CTkFont(size=13, weight="bold")).pack(pady=(16, 8))
        for tpl in tpls:
            def _pick(tid=tpl.id):
                self.storage.add_playlist_template(tid)
                self.engine.notify_playlist_changed()
                self._rebuild_playlist_cards()
                dlg.destroy()

            ctk.CTkButton(
                dlg,
                text=f"+ {tpl.name} ({tpl.template_type.upper()})",
                height=34,
                corner_radius=6,
                fg_color=BG_BTN,
                hover_color=BG_BTN_HOVER,
                text_color=TEXT_PRIMARY,
                command=_pick,
            ).pack(fill="x", padx=20, pady=4)

    # =========================================================================
    # TAB 2: MEDIA LIBRARY (UPLOADS)
    # =========================================================================

    def _build_library_tab(self) -> None:
        bar = ctk.CTkFrame(self.tab_library, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=(6, 8))

        ctk.CTkButton(
            bar,
            text="+ Upload Videos / GIFs / Images",
            height=34,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._upload_media_dialog(auto_queue=False),
        ).pack(side="left")

        self.lbl_disk_usage = ctk.CTkLabel(bar, text="Library Disk: 0.0 MB", font=ctk.CTkFont(size=12), text_color=TEXT_MUTED)
        self.lbl_disk_usage.pack(side="right")

        self.library_scroll = ctk.CTkScrollableFrame(self.tab_library, fg_color="transparent")
        self.library_scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self._rebuild_library_cards()

    def _upload_media_dialog(self, *, auto_queue: bool = False) -> None:
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_MEDIA_EXTS))
        paths = filedialog.askopenfilenames(
            title="Select Videos, GIFs, or Images",
            filetypes=[("Media Files", exts), ("All Files", "*.*")],
        )
        if not paths:
            return

        added = 0
        errors: List[str] = []
        for p_str in paths:
            try:
                asset = self.storage.import_media(Path(p_str))
                if auto_queue:
                    self.storage.add_playlist_media(asset.id)
                added += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{Path(p_str).name}: {exc}")

        if added:
            self._rebuild_library_cards()
            self._rebuild_playlist_cards()
            self.engine.notify_playlist_changed()
        if errors:
            messagebox.showwarning("Import Warnings", "\n".join(errors))

    def _rebuild_library_cards(self) -> None:
        if not hasattr(self, "library_scroll"):
            return
        for child in self.library_scroll.winfo_children():
            child.destroy()
        self._thumb_refs.clear()

        disk_mb = self.storage.disk_usage_bytes() / (1024 * 1024)
        self.lbl_disk_usage.configure(text=f"Saved Media Library: {disk_mb:.2f} MB ({len(self.storage.assets)} files)")

        if not self.storage.assets:
            ctk.CTkLabel(
                self.library_scroll,
                text="No media uploaded yet.\nUpload MP4, WebM, MOV, GIF, or PNG files — they are copied into your saved library.",
                text_color=TEXT_MUTED,
                font=ctk.CTkFont(size=13),
                justify="center",
            ).pack(pady=48)
            return

        for asset in self.storage.assets.values():
            card = ctk.CTkFrame(self.library_scroll, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER_SUBTLE)
            card.pack(fill="x", padx=4, pady=5)

            # Thumbnail
            tp = self.storage.thumbnail_path(asset.id)
            if tp.exists():
                try:
                    pil_t = Image.open(tp).convert("RGB")
                    ctk_t = ctk.CTkImage(light_image=pil_t, dark_image=pil_t, size=(112, 70))
                    self._thumb_refs[asset.id] = ctk_t
                    ctk.CTkLabel(card, image=ctk_t, text="").pack(side="left", padx=10, pady=8)
                except Exception:  # noqa: BLE001
                    pass

            info = ctk.CTkFrame(card, fg_color="transparent")
            info.pack(side="left", fill="both", expand=True, pady=8)
            ctk.CTkLabel(
                info,
                text=asset.name,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=TEXT_PRIMARY,
                anchor="w",
            ).pack(fill="x")

            size_kb = asset.file_size_bytes / 1024.0
            size_str = f"{size_kb / 1024.0:.2f} MB" if size_kb >= 1024 else f"{size_kb:.0f} KB"
            dur_str = f" | {asset.duration_s:.1f}s" if asset.duration_s > 0 else ""
            ctk.CTkLabel(
                info,
                text=f"{asset.media_type.upper()} | {asset.width}x{asset.height} | {asset.frame_count} frames{dur_str} | {size_str}",
                font=ctk.CTkFont(size=11),
                text_color=TEXT_MUTED,
                anchor="w",
            ).pack(fill="x", pady=(2, 0))

            btns = ctk.CTkFrame(card, fg_color="transparent")
            btns.pack(side="right", padx=10, pady=8)
            ctk.CTkButton(
                btns,
                text="+ Add to Queue",
                width=116,
                height=30,
                corner_radius=6,
                fg_color=BG_BTN,
                hover_color=BG_BTN_HOVER,
                text_color=TEXT_PRIMARY,
                border_width=1,
                border_color=BORDER_SUBTLE,
                command=lambda aid=asset.id: self._queue_from_library(aid),
            ).pack(side="top", pady=(0, 4))
            ctk.CTkButton(
                btns,
                text="Delete",
                width=116,
                height=26,
                corner_radius=6,
                fg_color=BG_BTN_DANGER,
                hover_color=BG_BTN_DANGER_HOVER,
                border_width=1,
                border_color=BORDER_DANGER,
                text_color=STATUS_ERR,
                command=lambda aid=asset.id: self._delete_library_asset(aid),
            ).pack(side="top")

    def _queue_from_library(self, asset_id: str) -> None:
        self.storage.add_playlist_media(asset_id)
        self.engine.notify_playlist_changed()
        self._rebuild_playlist_cards()
        self._goto_tab("Playlist")

    def _delete_library_asset(self, asset_id: str) -> None:
        self.engine.memory.evict_asset(asset_id)
        self.storage.delete_media(asset_id)
        self.engine.notify_playlist_changed()
        self._rebuild_library_cards()
        self._rebuild_playlist_cards()
        self._refresh_memory_panel()

    # =========================================================================
    # TAB: DAILY PLANNER (Ember Dial)
    # =========================================================================

    PLANNER_TPL_ID = "tpl_planner_default"

    def _build_planner_tab(self) -> None:
        planner = self.engine.planner
        cfg = planner.config
        scroll = ctk.CTkScrollableFrame(self.tab_planner, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=6, pady=6)
        self._planner_scroll = scroll

        def card(title: str):
            f = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
            f.pack(fill="x", padx=4, pady=(0, 10))
            hdr = ctk.CTkFrame(f, fg_color="transparent")
            hdr.pack(fill="x", padx=14, pady=(12, 4))
            ctk.CTkLabel(hdr, text=title, font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(side="left")
            return f, hdr

        # ---- TODAY: full checklist ----
        today, hdr = card("TODAY · YOUR CHECKLIST")
        self.lbl_planner_summary = ctk.CTkLabel(hdr, text="", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=ACCENT)
        self.lbl_planner_summary.pack(side="right")

        bar = ctk.CTkFrame(today, fg_color="transparent")
        bar.pack(fill="x", padx=14, pady=(4, 6))
        btn = dict(height=30, corner_radius=6, font=ctk.CTkFont(size=12, weight="bold"))
        ctk.CTkButton(bar, text="✓ Done", width=84, fg_color=BG_BTN_PRIMARY, hover_color=BG_BTN_PRIMARY_HOVER,
                      text_color=TEXT_ON_PRIMARY, command=lambda: self._today_set("done"), **btn).pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="✗ Skip", width=76, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_PRIMARY,
                      command=lambda: self._today_set("skipped"), **btn).pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="↺ Undo", width=76, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY,
                      command=lambda: self._today_set("pending"), **btn).pack(side="left", padx=(0, 14))
        ctk.CTkButton(bar, text="▶ Play a story", width=118, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=ACCENT,
                      border_width=1, border_color=BORDER_ACCENT, command=self.engine.toggle_story, **btn).pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="Show planner", width=110, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_PRIMARY,
                      command=self._planner_show_on_display, **btn).pack(side="left", padx=(0, 10))
        self.var_planner_pin = ctk.BooleanVar(value=self._planner_item_pinned())
        ctk.CTkSwitch(bar, text="Pin", variable=self.var_planner_pin, command=self._planner_toggle_pin,
                      font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY, **SWITCH_STYLE).pack(side="left")

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Planner.Treeview", background=BG_INPUT, fieldbackground=BG_INPUT, foreground=TEXT_PRIMARY,
                        rowheight=26, borderwidth=0, font=("Segoe UI", 10))
        style.configure("Planner.Treeview.Heading", background=BG_CARD, foreground=TEXT_MUTED, relief="flat",
                        font=("Consolas", 9, "bold"))
        style.map("Planner.Treeview", background=[("selected", "#3A2A1E")], foreground=[("selected", TEXT_PRIMARY)])
        style.configure("Planner.Vertical.TScrollbar", background=BG_BTN, troughcolor=BG_INPUT, bordercolor=BG_INPUT,
                        arrowcolor=TEXT_MUTED)
        tree_wrap = ctk.CTkFrame(today, fg_color=BG_INPUT, corner_radius=6)
        tree_wrap.pack(fill="x", padx=14, pady=(0, 6))
        tree = ttk.Treeview(tree_wrap, columns=("time", "item", "note", "state"), show="headings", height=15,
                            style="Planner.Treeview", selectmode="extended")
        for col, label, width, anchor in (("time", "TIME", 96, "w"), ("item", "ITEM", 330, "w"),
                                          ("note", "NOTE", 170, "w"), ("state", "STATE", 96, "center")):
            tree.heading(col, text=label, anchor=anchor)
            tree.column(col, width=width, anchor=anchor, stretch=col == "item")
        tree.tag_configure("done", foreground=STATUS_OK)
        tree.tag_configure("skipped", foreground=TEXT_MUTED)
        tree.tag_configure("pending", foreground=STATUS_WARN)
        tree.tag_configure("now", background="#2A1C12", foreground="#FFFFFF")
        tree.tag_configure("info", foreground=TEXT_MUTED)
        sb = ttk.Scrollbar(tree_wrap, orient="vertical", command=tree.yview, style="Planner.Vertical.TScrollbar")
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="x", expand=True, padx=(4, 0), pady=4)
        sb.pack(side="right", fill="y", pady=4)
        tree.bind("<Double-1>", lambda _e: self._today_toggle())
        self._today_tree = tree
        self._today_sig = None
        ctk.CTkLabel(today, text="On the mini screen: press ↑ and ↓ together for the mode wheel, ↓ then → → opens the checklist.  ↑ ↓ move · → → done · "
                                 "← ← skip, or undo a ticked item · Home = now · Esc closes.  "
                                 "Anywhere: Ctrl+Alt+D done · Ctrl+Alt+X skip · Ctrl+Alt+P story.  Here: double-click a row to tick it.",
                     font=ctk.CTkFont(size=11), text_color=TEXT_MUTED, wraplength=600, justify="left",
                     anchor="w").pack(fill="x", padx=14, pady=(0, 6))
        cl_row = ctk.CTkFrame(today, fg_color="transparent")
        cl_row.pack(fill="x", padx=14, pady=(0, 4))
        self.var_cl_keys = ctk.BooleanVar(value=cfg.checklist_keys)
        self.var_cl_double = ctk.BooleanVar(value=cfg.checklist_double_press)
        self.var_cl_all = ctk.BooleanVar(value=cfg.checklist_show_all)
        for var, text in ((self.var_cl_keys, "Arrow-key checklist"), (self.var_cl_double, "Press twice to confirm"),
                          (self.var_cl_all, "Include breaks & commute")):
            ctk.CTkSwitch(cl_row, text=text, variable=var, command=self._planner_save_config, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, **SWITCH_STYLE).pack(side="left", padx=(0, 16))
        cl_row2 = ctk.CTkFrame(today, fg_color="transparent")
        cl_row2.pack(fill="x", padx=14, pady=(2, 12))
        ctk.CTkLabel(cl_row2, text="Close the list after", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 6))
        self._cl_close_vals = {"15 s": 15, "30 s": 30, "1 min": 60, "2 min": 120}
        self.cmb_cl_close = ctk.CTkOptionMenu(cl_row2, values=list(self._cl_close_vals), width=84,
                                              command=lambda _v: self._planner_save_config(), **OPT_MENU_STYLE)
        self.cmb_cl_close.set(next((k for k, v in self._cl_close_vals.items() if v == cfg.checklist_close_s), "30 s"))
        self.cmb_cl_close.pack(side="left", padx=(0, 6))
        ctk.CTkLabel(cl_row2, text="without a key press", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 18))
        ctk.CTkButton(cl_row2, text="Show checklist on screen", width=180, height=28, corner_radius=6, fg_color=BG_BTN,
                      hover_color=BG_BTN_HOVER, text_color=ACCENT, border_width=1, border_color=BORDER_ACCENT,
                      font=ctk.CTkFont(size=12, weight="bold"), command=self.engine.toggle_checklist).pack(side="left")
        self._refresh_today()

        # ---- ROUTINE ----
        rc, _ = card("ROUTINE · SLEEP, WAKE, COMMUTE, PRAYERS")
        r1 = ctk.CTkFrame(rc, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=4)
        lab = dict(font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY)
        ctk.CTkLabel(r1, text="Bedtime", **lab).pack(side="left", padx=(0, 6))
        self.ent_bedtime = ctk.CTkEntry(r1, width=64, **ENTRY_STYLE)
        self.ent_bedtime.insert(0, fmt_hhmm(cfg.bedtime_min if cfg.bedtime_min is not None else 23 * 60))
        self.ent_bedtime.pack(side="left", padx=(0, 16))
        ctk.CTkLabel(r1, text="Wake", **lab).pack(side="left", padx=(0, 6))
        self.seg_wake = ctk.CTkSegmentedButton(r1, values=["Auto · before sunrise", "Fixed"], command=lambda _v: self._planner_save_config(),
                                               fg_color=BG_INPUT, selected_color=BG_BTN_HOVER, selected_hover_color=BORDER_STRONG,
                                               unselected_color=BG_INPUT, unselected_hover_color=BG_CARD, text_color=TEXT_PRIMARY)
        self.seg_wake.set("Fixed" if cfg.wake_mode == "fixed" else "Auto · before sunrise")
        self.seg_wake.pack(side="left", padx=(0, 6))
        self.ent_wake = ctk.CTkEntry(r1, width=64, **ENTRY_STYLE)
        self.ent_wake.insert(0, fmt_hhmm(cfg.wake_min))
        self.ent_wake.pack(side="left", padx=(0, 16))
        ctk.CTkLabel(r1, text="Commute (min)", **lab).pack(side="left", padx=(0, 6))
        self.ent_commute = ctk.CTkEntry(r1, width=50, **ENTRY_STYLE)
        self.ent_commute.insert(0, str(cfg.commute_min))
        self.ent_commute.pack(side="left")
        for e in (self.ent_bedtime, self.ent_wake, self.ent_commute):
            e.bind("<FocusOut>", lambda _e: self._planner_save_config())
            e.bind("<Return>", lambda _e: self._planner_save_config())
        ctk.CTkLabel(rc, text="Auto wake = 06:30 (five 90-min sleep cycles), moved earlier when sunrise comes early so Fajr stays on time; a short nap is added if the night gets under 7 h.",
                     font=ctk.CTkFont(size=11), text_color=TEXT_MUTED, wraplength=620, justify="left").pack(anchor="w", padx=14, pady=(0, 4))

        r2 = ctk.CTkFrame(rc, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=4)
        self.var_combine = ctk.BooleanVar(value=cfg.combine_prayers)
        self.var_notify = ctk.BooleanVar(value=cfg.notifications)
        self.var_stories = ctk.BooleanVar(value=cfg.stories_on_breaks)
        self.var_planner_alerts = ctk.BooleanVar(value=cfg.alerts_enabled)
        self.var_planner_chime = ctk.BooleanVar(value=cfg.alert_chime)
        for var, text in ((self.var_combine, "Combine prayers when away"), (self.var_notify, "Notifications"),
                          (self.var_stories, "Story on break")):
            ctk.CTkSwitch(r2, text=text, variable=var, command=self._planner_save_config, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, **SWITCH_STYLE).pack(side="left", padx=(0, 18))
        r3 = ctk.CTkFrame(rc, fg_color="transparent")
        r3.pack(fill="x", padx=14, pady=4)
        for var, text in ((self.var_planner_alerts, "Show planner when a big block starts"), (self.var_planner_chime, "Chime")):
            ctk.CTkSwitch(r3, text=text, variable=var, command=self._planner_save_config, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, **SWITCH_STYLE).pack(side="left", padx=(0, 18))
        r4 = ctk.CTkFrame(rc, fg_color="transparent")
        r4.pack(fill="x", padx=14, pady=(4, 4))
        self._theme_to_val = {"Auto · new each day": "auto", "Ember": "ember", "Marble": "marble", "Night Sea": "night",
                              "Forest": "forest", "Dawn": "dawn", "Mono": "mono"}
        ctk.CTkLabel(r4, text="Screen theme", **lab).pack(side="left", padx=(0, 6))
        self.cmb_theme = ctk.CTkOptionMenu(r4, values=list(self._theme_to_val), width=170, command=lambda _v: self._planner_save_config(), **OPT_MENU_STYLE)
        self.cmb_theme.set(next((k for k, v in self._theme_to_val.items() if v == cfg.theme), "Auto · new each day"))
        self.cmb_theme.pack(side="left", padx=(0, 18))
        ctk.CTkLabel(r4, text="New quote every", **lab).pack(side="left", padx=(0, 6))
        self.cmb_quote_secs = ctk.CTkOptionMenu(r4, values=["5 s", "8 s", "12 s", "20 s", "60 s"], width=90,
                                                command=lambda _v: self._planner_save_config(), **OPT_MENU_STYLE)
        self.cmb_quote_secs.set(f"{cfg.quote_seconds} s" if cfg.quote_seconds in (5, 8, 12, 20, 60) else "5 s")
        self.cmb_quote_secs.pack(side="left")
        from scenes.planner_faces import FACE_LABELS, FACE_ORDER

        r5 = ctk.CTkFrame(rc, fg_color="transparent")
        r5.pack(fill="x", padx=14, pady=(6, 2))
        ctk.CTkLabel(r5, text="Screen faces in the cycle", **lab).pack(side="left", padx=(0, 10))
        self.var_faces = {}
        for key in FACE_ORDER:
            var = ctk.BooleanVar(value=key in cfg.faces)
            self.var_faces[key] = var
            ctk.CTkCheckBox(r5, text=FACE_LABELS[key], variable=var, command=self._planner_save_config, width=20,
                            checkbox_width=18, checkbox_height=18, font=ctk.CTkFont(size=12), text_color=TEXT_PRIMARY,
                            fg_color=ACCENT, hover_color=ACCENT, border_color=BORDER_STRONG, checkmark_color="#141414"
                            ).pack(side="left", padx=(0, 12))
        r6 = ctk.CTkFrame(rc, fg_color="transparent")
        r6.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkLabel(r6, text="Change face every", **lab).pack(side="left", padx=(0, 6))
        self._face_secs_vals = {"30 s": 30, "1 min": 60, "2 min": 120, "5 min": 300, "15 min": 900}
        self.cmb_face_secs = ctk.CTkOptionMenu(r6, values=list(self._face_secs_vals), width=90,
                                               command=lambda _v: self._planner_save_config(), **OPT_MENU_STYLE)
        self.cmb_face_secs.set(next((k for k, v in self._face_secs_vals.items() if v == cfg.face_seconds), "1 min"))
        self.cmb_face_secs.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(r6, text="Every face shows NOW, NEXT and the DONE? prompt.",
                     font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(side="left")

        # ---- STUDY PLAN & TRAINING ----
        sc, _ = card("STUDY PLAN & TRAINING · DEEP WORK BLOCKS FILL YOUR FREE TIME")
        self._subj_to_key = {"—": "", **{label: key for key, label in SUBJECT_LABELS.items()}}
        for key in sorted({k for blocks in cfg.study_plan.values() for k in blocks} - set(SUBJECT_LABELS)):
            self._subj_to_key[key] = key  # a saved subject without a label still shows (and survives a save)
        self._train_to_key = {"—": "", "Strength": "strength", "Run": "run", "Long walk": "walk"}
        grid = ctk.CTkFrame(sc, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=(2, 12))
        for c, txt in enumerate(("", "BLOCK 1 (MORNING)", "BLOCK 2", "BLOCK 3", "TRAINING")):
            ctk.CTkLabel(grid, text=txt, font=ctk.CTkFont(family="Consolas", size=10, weight="bold"), text_color=TEXT_MUTED).grid(row=0, column=c, sticky="w", padx=4)
        self._study_menus = {}
        for r, wd in enumerate(WEEKDAYS, start=1):
            ctk.CTkLabel(grid, text=wd.capitalize(), width=40, anchor="w", **lab).grid(row=r, column=0, sticky="w", padx=4, pady=2)
            plan = cfg.study_plan.get(wd, [])
            menus = []
            for c in range(3):
                m = ctk.CTkOptionMenu(grid, values=list(self._subj_to_key), width=136, height=26,
                                      command=lambda _v: self._planner_save_study(), **OPT_MENU_STYLE)
                key = plan[c] if c < len(plan) else ""
                m.set(next((k for k, v in self._subj_to_key.items() if v == key), "—"))
                m.grid(row=r, column=c + 1, padx=4, pady=2, sticky="w")
                menus.append(m)
            tm = ctk.CTkOptionMenu(grid, values=list(self._train_to_key), width=112, height=26,
                                   command=lambda _v: self._planner_save_study(), **OPT_MENU_STYLE)
            tm.set(next((k for k, v in self._train_to_key.items() if v == cfg.training.get(wd, "")), "—"))
            tm.grid(row=r, column=4, padx=4, pady=2, sticky="w")
            self._study_menus[wd] = (menus, tm)

        # ---- CLASSES & YOUR TASKS ----
        prog, hdr = card("CLASSES & YOUR OWN TASKS · FIXED ANCHORS THE DAY IS BUILT AROUND")
        ctk.CTkButton(hdr, text="+ Add Task", width=100, height=28, corner_radius=6, fg_color=BG_BTN_PRIMARY,
                      hover_color=BG_BTN_PRIMARY_HOVER, text_color=TEXT_ON_PRIMARY, font=ctk.CTkFont(size=12, weight="bold"),
                      command=self._planner_add_task).pack(side="right")
        self._planner_rows = ctk.CTkFrame(prog, fg_color="transparent")
        self._planner_rows.pack(fill="x", padx=10, pady=(2, 12))
        self._rebuild_planner_rows()

        # ---- MISSION & MEMENTO ----
        mc, _ = card("MISSION & MEMENTO MORI")
        m1 = ctk.CTkFrame(mc, fg_color="transparent")
        m1.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(m1, text="Mission / creed", width=110, anchor="w", **lab).pack(side="left")
        self.ent_mission = ctk.CTkEntry(m1, **ENTRY_STYLE)
        self.ent_mission.insert(0, cfg.mission)
        self.ent_mission.pack(side="left", fill="x", expand=True)
        m2 = ctk.CTkFrame(mc, fg_color="transparent")
        m2.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(m2, text="Born", width=110, anchor="w", **lab).pack(side="left")
        self.ent_birth = ctk.CTkEntry(m2, width=110, placeholder_text="YYYY-MM-DD", **ENTRY_STYLE)
        if cfg.birth_date:
            self.ent_birth.insert(0, cfg.birth_date)
        self.ent_birth.pack(side="left")
        ctk.CTkLabel(m2, text="Lifespan (years)", **lab).pack(side="left", padx=(16, 6))
        self.ent_life = ctk.CTkEntry(m2, width=50, **ENTRY_STYLE)
        self.ent_life.insert(0, str(cfg.life_years))
        self.ent_life.pack(side="left")
        ctk.CTkLabel(m2, text="This week is", **lab).pack(side="left", padx=(16, 6))
        self.seg_week = ctk.CTkSegmentedButton(m2, values=["Upper week", "Lower week"], command=self._planner_set_week,
                                               fg_color=BG_INPUT, selected_color=BG_BTN_HOVER, selected_hover_color=BORDER_STRONG,
                                               unselected_color=BG_INPUT, unselected_hover_color=BG_CARD, text_color=TEXT_PRIMARY)
        wk = planner.week_kind()
        if wk:
            self.seg_week.set("Upper week" if wk == "upper" else "Lower week")
        self.seg_week.pack(side="left")
        for e in (self.ent_mission, self.ent_birth, self.ent_life):
            e.bind("<FocusOut>", lambda _e: self._planner_save_config())
            e.bind("<Return>", lambda _e: self._planner_save_config())
        ctk.CTkLabel(mc, text="", height=6).pack()

        # ---- QUOTES ----
        qc, qh = card("YOUR QUOTES · SHOWN OFTEN, BETWEEN THE BUILT-IN LINES")
        ctk.CTkButton(qh, text="Save Quotes", width=110, height=28, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER,
                      text_color=TEXT_PRIMARY, border_width=1, border_color=BORDER_STRONG, command=self._planner_save_quotes).pack(side="right")
        ctk.CTkLabel(qc, text="One per line as:  quote — author", font=ctk.CTkFont(size=11), text_color=TEXT_MUTED).pack(anchor="w", padx=14, pady=(0, 6))
        self.txt_quotes = ctk.CTkTextbox(qc, height=96, fg_color=BG_INPUT, border_color=BORDER_SUBTLE, border_width=1, text_color=TEXT_PRIMARY)
        self.txt_quotes.pack(fill="x", padx=14, pady=(0, 12))
        self.txt_quotes.insert("1.0", "\n".join(f"{q} — {a}" if a else q for q, a in cfg.custom_quotes))

    def _refresh_today(self, only_if_changed: bool = False) -> None:
        if not hasattr(self, "_today_tree"):
            return
        planner = self.engine.planner
        snap = planner.snapshot()
        sig = (planner.version, int(snap.minute_of_day))
        if only_if_changed and sig == self._today_sig:
            return
        self._today_sig = sig
        tree = self._today_tree
        keep_sel = set(tree.selection())
        tree.delete(*tree.get_children())
        now_iid = None
        used = set()
        for v in snap.tasks:
            end = "24:00" if v.end_min >= 1440 else fmt_hhmm(v.end_min)
            if v.done:
                state, tag = "✓ done", "done"
            elif v.skipped:
                state, tag = "✗ skipped", "skipped"
            elif v.status == "current":
                state, tag = "● now", "now"
            elif v.check and v.status == "past":
                state, tag = "? unchecked", "pending"
            elif not v.check:
                state, tag = "", "info"
            else:
                state, tag = "", ""
            iid = v.id if v.id not in used else f"{v.id}#{len(used)}"
            used.add(iid)
            tree.insert("", "end", iid=iid, values=(f"{fmt_hhmm(v.start_min)}–{end}", v.title, v.note, state), tags=(tag,))
            if v.status == "current":
                now_iid = iid
        for iid in keep_sel:
            if tree.exists(iid):
                tree.selection_add(iid)
        if now_iid and not keep_sel:
            tree.see(now_iid)
        wk = planner.week_kind()
        wk_txt = f" · {wk} week" if wk else ""
        self.lbl_planner_summary.configure(
            text=f"{snap.done_count}/{snap.total_count} done · {snap.seconds_left_today // 60} min left{wk_txt}"
        )

    def _today_set(self, state: str) -> None:
        sel = self._today_tree.selection()
        if not sel:
            snap = self.engine.planner.snapshot()
            target = snap.pending or snap.current
            sel = (target.id,) if target is not None else ()
        for iid in sel:
            self.engine.planner.set_state(iid.split("#")[0], state)
        self.engine.planner_changed()
        self._refresh_today()

    def _today_toggle(self) -> None:
        sel = self._today_tree.selection()
        if not sel:
            return
        iid = sel[0].split("#")[0]
        done = self.engine.planner.is_done(iid)
        self.engine.planner.set_state(iid, "pending" if done else "done")
        self.engine.planner_changed()
        self._refresh_today()

    def _planner_save_study(self) -> None:
        plan, training = {}, {}
        for wd, (menus, tm) in self._study_menus.items():
            plan[wd] = [self._subj_to_key[m.get()] for m in menus if self._subj_to_key.get(m.get())]
            plan[wd] += self.engine.planner.config.study_plan.get(wd, [])[len(menus):]  # blocks beyond the menus
            tk_ = self._train_to_key.get(tm.get(), "")
            if tk_:
                training[wd] = tk_
        self.engine.planner.update_config(study_plan=plan, training=training)
        self.engine.planner_changed()
        self._refresh_today()

    def _rebuild_planner_rows(self) -> None:
        from datetime import date as _date

        planner = self.engine.planner
        for child in self._planner_rows.winfo_children():
            child.destroy()
        today = _date.today()
        day_order = {k: i for i, k in enumerate(("daily", "weekdays", "mon", "tue", "wed", "thu", "fri", "sat", "sun", "weekends", "once"))}
        tasks = sorted(planner.tasks, key=lambda t: (day_order.get(t.repeat, 99), t.start_min, t.week))
        cat_keys = list(CATEGORIES.keys())
        cat_labels = [CATEGORIES[k][0] for k in cat_keys]
        rep_keys = list(REPEAT_LABELS.keys())
        rep_labels = [REPEAT_LABELS[k] for k in rep_keys]
        wk_keys = list(WEEK_LABELS.keys())
        wk_vals = [WEEK_LABELS[k] for k in wk_keys]

        if not tasks:
            ctk.CTkLabel(self._planner_rows, text="No tasks yet. Add the first block of your day.", text_color=TEXT_MUTED).pack(pady=18)
        last_group = None
        for t in tasks:
            group = REPEAT_LABELS.get(t.repeat, "Every day")
            if group != last_group:
                last_group = group
                ctk.CTkLabel(
                    self._planner_rows, text=group.upper(), anchor="w",
                    font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=ACCENT,
                ).pack(fill="x", padx=4, pady=(8, 0))
            on_today = planner.occurs_on(t, today)
            row = ctk.CTkFrame(self._planner_rows, fg_color=BG_INPUT if on_today else BG_PANEL, corner_radius=6,
                               border_width=1, border_color=BORDER_ACCENT if on_today else BORDER_SUBTLE)
            row.pack(fill="x", pady=3)
            hexcol = "#%02X%02X%02X" % CATEGORIES.get(t.category, CATEGORIES["focus"])[1]
            ctk.CTkFrame(row, width=4, height=56, fg_color=hexcol, corner_radius=2).pack(side="left", fill="y", padx=(4, 6), pady=6)
            body = ctk.CTkFrame(row, fg_color="transparent", height=60)
            body.pack(side="left", fill="both", expand=True, pady=4)
            top = ctk.CTkFrame(body, fg_color="transparent", height=28)
            top.pack(fill="x")
            bot = ctk.CTkFrame(body, fg_color="transparent", height=28)
            bot.pack(fill="x", pady=(4, 2))

            # ---- line 1: done, start, minutes, title, delete ----
            var_done = ctk.BooleanVar(value=planner.is_done(t.id) if on_today else False)
            ctk.CTkCheckBox(
                top, text="", width=28, variable=var_done,
                state="normal" if on_today else "disabled",
                command=lambda tid=t.id, v=var_done: self._planner_set_done(tid, v.get()),
                **CHECKBOX_STYLE,
            ).pack(side="left", padx=(0, 4))
            ent_start = ctk.CTkEntry(top, width=58, height=28, **ENTRY_STYLE)
            ent_start.insert(0, fmt_hhmm(t.start_min))
            ent_start.pack(side="left", padx=(0, 6))
            ent_start.bind("<FocusOut>", lambda _e, tid=t.id, w=ent_start: self._planner_edit_start(tid, w))
            ent_start.bind("<Return>", lambda _e, tid=t.id, w=ent_start: self._planner_edit_start(tid, w))
            ent_dur = ctk.CTkEntry(top, width=48, height=28, **ENTRY_STYLE)
            ent_dur.insert(0, str(t.duration_min))
            ent_dur.pack(side="left", padx=(0, 6))
            ent_dur.bind("<FocusOut>", lambda _e, tid=t.id, w=ent_dur: self._planner_edit_duration(tid, w))
            ent_dur.bind("<Return>", lambda _e, tid=t.id, w=ent_dur: self._planner_edit_duration(tid, w))
            ctk.CTkButton(
                top, text="✕", width=28, height=28, corner_radius=6,
                fg_color=BG_BTN_DANGER, hover_color=BG_BTN_DANGER_HOVER, border_width=1, border_color=BORDER_DANGER,
                text_color=STATUS_ERR, command=lambda tid=t.id: self._planner_delete(tid),
            ).pack(side="right", padx=(0, 6))
            ent_title = ctk.CTkEntry(top, height=28, **ENTRY_STYLE)
            ent_title.insert(0, t.title)
            ent_title.pack(side="left", fill="x", expand=True, padx=(0, 6))
            ent_title.bind("<FocusOut>", lambda _e, tid=t.id, w=ent_title: self._planner_edit_title(tid, w))
            ent_title.bind("<Return>", lambda _e, tid=t.id, w=ent_title: self._planner_edit_title(tid, w))

            # ---- line 2: room, category, day, week ----
            ctk.CTkLabel(bot, text="", width=32).pack(side="left")
            ent_note = ctk.CTkEntry(bot, width=110, height=26, placeholder_text="room / note", **ENTRY_STYLE)
            if t.note:
                ent_note.insert(0, t.note)
            ent_note.pack(side="left", padx=(0, 6))
            ent_note.bind("<FocusOut>", lambda _e, tid=t.id, w=ent_note: self._planner_edit_note(tid, w))
            ent_note.bind("<Return>", lambda _e, tid=t.id, w=ent_note: self._planner_edit_note(tid, w))
            cmb_cat = ctk.CTkOptionMenu(
                bot, values=cat_labels, width=112, height=26,
                command=lambda val, tid=t.id: self._planner_update(tid, rebuild=True, category=cat_keys[cat_labels.index(val)]),
                **OPT_MENU_STYLE,
            )
            cmb_cat.set(CATEGORIES.get(t.category, CATEGORIES["focus"])[0])
            cmb_cat.pack(side="left", padx=(0, 6))
            cmb_rep = ctk.CTkOptionMenu(
                bot, values=rep_labels, width=124, height=26,
                command=lambda val, tid=t.id: self._planner_update(tid, rebuild=True, repeat=rep_keys[rep_labels.index(val)]),
                **OPT_MENU_STYLE,
            )
            cmb_rep.set(REPEAT_LABELS.get(t.repeat, "Every day"))
            cmb_rep.pack(side="left", padx=(0, 6))
            cmb_wk = ctk.CTkOptionMenu(
                bot, values=wk_vals, width=124, height=26,
                command=lambda val, tid=t.id: self._planner_update(tid, rebuild=True, week=wk_keys[wk_vals.index(val)]),
                **OPT_MENU_STYLE,
            )
            cmb_wk.set(WEEK_LABELS.get(t.week, "Every week"))
            cmb_wk.pack(side="left", padx=(0, 6))
            if on_today:
                ctk.CTkLabel(bot, text="TODAY", font=ctk.CTkFont(family="Consolas", size=10, weight="bold"), text_color=ACCENT).pack(side="right", padx=8)
        self._refresh_planner_summary()

    def _refresh_planner_summary(self) -> None:
        self._refresh_today()

    def _planner_update(self, task_id: str, *, rebuild: bool = False, **changes) -> None:
        self.engine.planner.update_task(task_id, **changes)
        self.engine.planner_changed()
        if rebuild:
            self._rebuild_planner_rows()
        else:
            self._refresh_planner_summary()

    def _planner_set_done(self, task_id: str, done: bool) -> None:
        self.engine.planner.set_done(task_id, bool(done))
        self.engine.planner_changed()
        self._refresh_planner_summary()

    def _planner_edit_start(self, task_id: str, widget) -> None:
        val = parse_hhmm(widget.get())
        task = next((t for t in self.engine.planner.tasks if t.id == task_id), None)
        if task is None:
            return
        if val is None:
            widget.delete(0, "end")
            widget.insert(0, fmt_hhmm(task.start_min))
            return
        if val != task.start_min:
            self._planner_update(task_id, rebuild=True, start_min=val)

    def _planner_edit_duration(self, task_id: str, widget) -> None:
        task = next((t for t in self.engine.planner.tasks if t.id == task_id), None)
        if task is None:
            return
        try:
            val = max(5, min(24 * 60, int(widget.get().strip())))
        except ValueError:
            widget.delete(0, "end")
            widget.insert(0, str(task.duration_min))
            return
        if val != task.duration_min:
            self._planner_update(task_id, duration_min=val)

    def _planner_edit_title(self, task_id: str, widget) -> None:
        title = widget.get().strip()[:60]
        task = next((t for t in self.engine.planner.tasks if t.id == task_id), None)
        if task is not None and title and title != task.title:
            self._planner_update(task_id, title=title)

    def _planner_edit_note(self, task_id: str, widget) -> None:
        note = widget.get().strip()[:40]
        task = next((t for t in self.engine.planner.tasks if t.id == task_id), None)
        if task is not None and note != task.note:
            self._planner_update(task_id, note=note)

    def _planner_add_task(self) -> None:
        self.engine.planner.add_task(title="New task", duration_min=60, category="focus")
        self.engine.planner_changed()
        self._rebuild_planner_rows()

    def _planner_delete(self, task_id: str) -> None:
        task = next((t for t in self.engine.planner.tasks if t.id == task_id), None)
        if task is None:
            return
        if not messagebox.askyesno("Delete task", f"Delete '{task.title}' from your program?", parent=self):
            return
        self.engine.planner.delete_task(task_id)
        self.engine.planner_changed()
        self._rebuild_planner_rows()

    def _planner_save_config(self) -> None:
        cfg = self.engine.planner.config
        bed = parse_hhmm(self.ent_bedtime.get()) if self.ent_bedtime.get().strip() else cfg.bedtime_min
        wake = parse_hhmm(self.ent_wake.get())
        try:
            commute = max(0, min(240, int(self.ent_commute.get().strip())))
        except ValueError:
            commute = cfg.commute_min
        birth = self.ent_birth.get().strip()
        if birth and parse_birth(birth) is None:
            birth = cfg.birth_date
        try:
            life = max(30, min(120, int(self.ent_life.get().strip())))
        except ValueError:
            life = cfg.life_years
        try:
            qs = int(self.cmb_quote_secs.get().split()[0])
        except ValueError:
            qs = cfg.quote_seconds
        self.engine.planner.update_config(
            bedtime_min=bed if bed is not None else cfg.bedtime_min,
            wake_mode="fixed" if self.seg_wake.get() == "Fixed" else "auto",
            wake_min=wake if wake is not None else cfg.wake_min,
            commute_min=commute,
            combine_prayers=bool(self.var_combine.get()),
            notifications=bool(self.var_notify.get()),
            stories_on_breaks=bool(self.var_stories.get()),
            alerts_enabled=bool(self.var_planner_alerts.get()),
            alert_chime=bool(self.var_planner_chime.get()),
            theme=self._theme_to_val.get(self.cmb_theme.get(), "auto"),
            quote_seconds=qs,
            mission=self.ent_mission.get().strip()[:160],
            birth_date=birth,
            life_years=life,
            checklist_keys=bool(self.var_cl_keys.get()),
            checklist_double_press=bool(self.var_cl_double.get()),
            checklist_show_all=bool(self.var_cl_all.get()),
            checklist_close_s=self._cl_close_vals.get(self.cmb_cl_close.get(), cfg.checklist_close_s),
            faces=[k for k, v in self.var_faces.items() if v.get()] or ["memento"],
            face_seconds=self._face_secs_vals.get(self.cmb_face_secs.get(), cfg.face_seconds),
        )
        self.engine.planner_changed()
        self._refresh_today()

    def _planner_set_week(self, label: str) -> None:
        self.engine.planner.set_this_week("upper" if label.startswith("Upper") else "lower")
        self.engine.planner_changed()
        self._rebuild_planner_rows()
        self._refresh_today()

    def _planner_save_quotes(self) -> None:
        quotes = []
        for line in self.txt_quotes.get("1.0", "end").splitlines():
            line = line.strip()
            if not line:
                continue
            for sep in (" — ", " -- ", " - "):
                if sep in line:
                    q, _, a = line.rpartition(sep)
                    quotes.append((q.strip().strip('"“”'), a.strip()))
                    break
            else:
                quotes.append((line.strip('"“”'), ""))
        self.engine.planner.update_config(custom_quotes=quotes)
        self.engine.planner_changed()

    def _planner_playlist_item(self):
        return next((it for it in self.storage.playlist if it.kind == "template" and it.ref_id == self.PLANNER_TPL_ID), None)

    def _planner_item_pinned(self) -> bool:
        it = self._planner_playlist_item()
        return bool(it and it.advance_mode == "forever")

    def _planner_ensure_item(self):
        it = self._planner_playlist_item()
        if it is None:
            it = self.storage.add_playlist_template(self.PLANNER_TPL_ID, duration_s=30.0)
            self.engine.notify_playlist_changed()
            self._rebuild_playlist_cards()
        if not it.enabled:
            it.enabled = True
            self.storage.save()
        return it

    def _planner_show_on_display(self) -> None:
        it = self._planner_ensure_item()
        self.engine.play_item_by_id(it.id)

    def _planner_toggle_pin(self) -> None:
        it = self._planner_ensure_item()
        it.advance_mode = "forever" if self.var_planner_pin.get() else "seconds"
        self.storage.save()
        self.engine.notify_playlist_changed()
        if self.var_planner_pin.get():
            self.engine.play_item_by_id(it.id)
        self._rebuild_playlist_cards()

    # =========================================================================
    # TAB 3: TEMPLATES
    # =========================================================================

    def _build_templates_tab(self) -> None:
        self.tab_templates.grid_columnconfigure(0, weight=0, minsize=220)
        self.tab_templates.grid_columnconfigure(1, weight=1)
        self.tab_templates.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(self.tab_templates, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        left.grid(row=0, column=0, sticky="nsew", padx=(6, 8), pady=6)

        ctk.CTkLabel(left, text="SAVED TEMPLATES", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=12, pady=(10, 6))
        self.tpl_list_frame = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.tpl_list_frame.pack(fill="both", expand=True, padx=6, pady=4)

        ctk.CTkButton(
            left,
            text="+ New Template",
            height=32,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._create_new_template,
        ).pack(fill="x", padx=10, pady=10)

        # Editor panel
        ed = ctk.CTkFrame(self.tab_templates, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        ed.grid(row=0, column=1, sticky="nsew", padx=(0, 6), pady=6)

        ctk.CTkLabel(ed, text="TEMPLATE EDITOR · AUTO-ADAPTS VERTICAL & HORIZONTAL", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=16, pady=(12, 10))

        form = ctk.CTkFrame(ed, fg_color="transparent")
        form.pack(fill="x", padx=16)

        ctk.CTkLabel(form, text="Preset Name", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).grid(row=0, column=0, sticky="w", pady=6)
        self.ent_tpl_name = ctk.CTkEntry(form, width=260, **ENTRY_STYLE)
        self.ent_tpl_name.grid(row=0, column=1, sticky="w", padx=10, pady=6)

        ctk.CTkLabel(form, text="Layout Type", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).grid(row=1, column=0, sticky="w", pady=6)
        self.cmb_tpl_type = ctk.CTkOptionMenu(form, values=["hud", "clock", "visualizer", "planner", "antigravity", "claude", "warthunder"], width=160, **OPT_MENU_STYLE)
        self.cmb_tpl_type.grid(row=1, column=1, sticky="w", padx=10, pady=6)

        ctk.CTkLabel(form, text="Header Title", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).grid(row=2, column=0, sticky="w", pady=6)
        self.ent_tpl_title = ctk.CTkEntry(form, width=260, **ENTRY_STYLE)
        self.ent_tpl_title.grid(row=2, column=1, sticky="w", padx=10, pady=6)

        ctk.CTkLabel(form, text="Accent Hex", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).grid(row=3, column=0, sticky="w", pady=6)
        col_row = ctk.CTkFrame(form, fg_color="transparent")
        col_row.grid(row=3, column=1, sticky="w", padx=10, pady=6)
        self.ent_tpl_color = ctk.CTkEntry(col_row, width=100, **ENTRY_STYLE)
        self.ent_tpl_color.pack(side="left", padx=(0, 8))
        for hex_c in ("#E56B2E", "#ECECF0", "#34C77B", "#E0A43B", "#4A9EFF"):
            ctk.CTkButton(
                col_row,
                text="",
                width=22,
                height=22,
                fg_color=hex_c,
                hover_color=hex_c,
                corner_radius=11,
                border_width=1,
                border_color=BORDER_STRONG,
                command=lambda c=hex_c: self._set_tpl_color(c),
            ).pack(side="left", padx=3)

        self.var_tpl_24h = ctk.BooleanVar(value=True)
        self.var_tpl_sec = ctk.BooleanVar(value=True)
        self.var_tpl_gpu = ctk.BooleanVar(value=True)

        toggles = ctk.CTkFrame(ed, fg_color="transparent")
        toggles.pack(fill="x", padx=16, pady=(12, 8))
        ctk.CTkCheckBox(toggles, text="24-Hour Clock", variable=self.var_tpl_24h, text_color=TEXT_SECONDARY, **CHECKBOX_STYLE).pack(side="left", padx=(0, 14))
        ctk.CTkCheckBox(toggles, text="Show Seconds", variable=self.var_tpl_sec, text_color=TEXT_SECONDARY, **CHECKBOX_STYLE).pack(side="left", padx=(0, 14))
        ctk.CTkCheckBox(toggles, text="Show RTX GPU Stats", variable=self.var_tpl_gpu, text_color=TEXT_SECONDARY, **CHECKBOX_STYLE).pack(side="left")

        act = ctk.CTkFrame(ed, fg_color="transparent")
        act.pack(fill="x", padx=16, pady=(14, 10))
        ctk.CTkButton(act, text="Save Template", height=34, corner_radius=6, fg_color=BG_BTN_PRIMARY, hover_color=BG_BTN_PRIMARY_HOVER, text_color=TEXT_ON_PRIMARY, font=ctk.CTkFont(size=12, weight="bold"), command=self._save_selected_template).pack(side="left", padx=(0, 8))
        ctk.CTkButton(act, text="+ Add to Queue", height=34, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_PRIMARY, border_width=1, border_color=BORDER_SUBTLE, command=self._queue_selected_template).pack(side="left", padx=(0, 8))
        ctk.CTkButton(act, text="Delete", height=34, corner_radius=6, fg_color=BG_BTN_DANGER, hover_color=BG_BTN_DANGER_HOVER, border_width=1, border_color=BORDER_DANGER, text_color=STATUS_ERR, command=self._delete_selected_template).pack(side="right")

        self._rebuild_template_list()
        self._load_template_into_editor(self._selected_tpl_id)

    def _set_tpl_color(self, hex_c: str) -> None:
        self.ent_tpl_color.delete(0, "end")
        self.ent_tpl_color.insert(0, hex_c)

    def _rebuild_template_list(self) -> None:
        for child in self.tpl_list_frame.winfo_children():
            child.destroy()
        for tpl in self.storage.templates.values():
            active = tpl.id == self._selected_tpl_id
            ctk.CTkButton(
                self.tpl_list_frame,
                text=f"{tpl.name}  ({tpl.template_type.upper()})",
                anchor="w",
                height=34,
                corner_radius=6,
                fg_color=BG_BTN_HOVER if active else BG_INPUT,
                hover_color=BG_BTN_HOVER,
                border_width=1,
                border_color=BORDER_ACCENT if active else BORDER_SUBTLE,
                text_color=TEXT_PRIMARY if active else TEXT_SECONDARY,
                command=lambda tid=tpl.id: self._select_template(tid),
            ).pack(fill="x", pady=3)

    def _select_template(self, tid: str) -> None:
        self._selected_tpl_id = tid
        self._rebuild_template_list()
        self._load_template_into_editor(tid)

    def _load_template_into_editor(self, tid: Optional[str]) -> None:
        if not tid or tid not in self.storage.templates:
            return
        tpl = self.storage.templates[tid]
        self.ent_tpl_name.delete(0, "end")
        self.ent_tpl_name.insert(0, tpl.name)
        self.cmb_tpl_type.set(tpl.template_type)
        self.ent_tpl_title.delete(0, "end")
        self.ent_tpl_title.insert(0, tpl.title)
        self._set_tpl_color(tpl.accent_color)
        self.var_tpl_24h.set(tpl.use_24h)
        self.var_tpl_sec.set(tpl.show_seconds)
        self.var_tpl_gpu.set(tpl.show_gpu)

    def _create_new_template(self) -> None:
        tid = f"tpl_{uuid.uuid4().hex[:8]}"
        preset = TemplatePreset(
            id=tid,
            name="Custom Template",
            template_type="hud",
            accent_color="#E56B2E",
            title="CUSTOM HUD",
        )
        self.storage.save_template(preset)
        self._select_template(tid)

    def _save_selected_template(self) -> None:
        if not self._selected_tpl_id or self._selected_tpl_id not in self.storage.templates:
            return
        tpl = self.storage.templates[self._selected_tpl_id]
        tpl.name = self.ent_tpl_name.get().strip() or "Template"
        tpl.template_type = self.cmb_tpl_type.get()
        tpl.title = self.ent_tpl_title.get().strip() or "SYSTEM HUD"
        tpl.accent_color = self.ent_tpl_color.get().strip() or "#E56B2E"
        tpl.use_24h = bool(self.var_tpl_24h.get())
        tpl.show_seconds = bool(self.var_tpl_sec.get())
        tpl.show_gpu = bool(self.var_tpl_gpu.get())
        self.storage.save_template(tpl)
        self.engine.force_redraw()
        self._rebuild_template_list()
        self._rebuild_playlist_cards()

    def _queue_selected_template(self) -> None:
        if not self._selected_tpl_id or self._selected_tpl_id not in self.storage.templates:
            return
        self._save_selected_template()
        self.storage.add_playlist_template(self._selected_tpl_id)
        self.engine.notify_playlist_changed()
        self._rebuild_playlist_cards()
        self._goto_tab("Playlist")

    def _delete_selected_template(self) -> None:
        if not self._selected_tpl_id or len(self.storage.templates) <= 1:
            return
        self.storage.delete_template(self._selected_tpl_id)
        self._selected_tpl_id = next(iter(self.storage.templates.keys()), None)
        self.engine.notify_playlist_changed()
        self._rebuild_template_list()
        self._load_template_into_editor(self._selected_tpl_id)
        self._rebuild_playlist_cards()

    # =========================================================================
    # TAB 4: WAR THUNDER FCR MFD (100% PASSIVE 8111 + COLOR-ISOLATED RADAR)
    # =========================================================================

    def _build_warthunder_tab(self) -> None:
        scroll = ctk.CTkScrollableFrame(self.tab_wt, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=6, pady=6)
        s = self.storage.settings

        # Top Status & Live Preview Card
        top = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        top.pack(fill="x", padx=4, pady=(0, 10))

        hdr = ctk.CTkFrame(top, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            hdr,
            text="WAR THUNDER MFD · RADAR & TACTICAL MAP (8111)",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        self.lbl_wt_status = ctk.CTkLabel(
            hdr,
            text="● OFFLINE",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=TEXT_MUTED,
        )
        self.lbl_wt_status.pack(side="right")

        ctk.CTkLabel(
            top,
            text="100% Anti-Cheat Safe: Official localhost:8111 JSON + passive Windows desktop crop.\nRun War Thunder in Borderless Fullscreen with 'Use rectangular radar indicator' enabled.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 10))

        act = ctk.CTkFrame(top, fg_color="transparent")
        act.pack(fill="x", padx=14, pady=(0, 12))
        self.var_wt_auto = ctk.BooleanVar(value=s.wt_auto_takeover)
        ctk.CTkSwitch(
            act,
            text="Auto-Switch to MFD When In Match",
            variable=self.var_wt_auto,
            command=self._on_wt_auto_toggle,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            **SWITCH_STYLE,
        ).pack(side="left")

        self._wt_preview_active: Optional[str] = None
        self.btn_wt_preview_map = ctk.CTkButton(
            act,
            text="▶ Preview Ground Map",
            height=30,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._on_wt_preview_toggle("map"),
        )
        self.btn_wt_preview_map.pack(side="right", padx=(6, 0))

        self.btn_wt_preview = ctk.CTkButton(
            act,
            text="▶ Preview FCR Radar",
            height=30,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._on_wt_preview_toggle("radar"),
        )
        self.btn_wt_preview.pack(side="right")

        # Tactical Map & View Switching Card (Auto Air/Ground + Ctrl+Alt+M)
        map_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        map_card.pack(fill="x", padx=4, pady=(0, 10))

        mh = ctk.CTkFrame(map_card, fg_color="transparent")
        mh.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            mh,
            text="GROUND TACTICAL MAP & VIEW SWITCHING · Ctrl+Alt+M",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=TEXT_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            mh,
            text="⇄ Switch Radar / Map",
            height=26,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_wt_switch_view_now,
        ).pack(side="right")

        ctk.CTkLabel(
            map_card,
            text="Auto mode shows Tactical Map + Tank Telemetry in Ground vehicles and FCR Radar in Aircraft.\nPress Ctrl+Alt+M anytime in-game (SPAA radar or CAS map check) to flip views immediately.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 10))

        mrow1 = ctk.CTkFrame(map_card, fg_color="transparent")
        mrow1.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(mrow1, text="View Mode:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 8))
        self._wt_mode_to_val = {
            "Auto (Air=Radar / Tank=Map)": "auto",
            "Radar FCR Only": "radar",
            "Tactical Map Only": "map",
        }
        self._wt_mode_from_val = {v: k for k, v in self._wt_mode_to_val.items()}
        self.seg_wt_mode = ctk.CTkSegmentedButton(
            mrow1,
            values=list(self._wt_mode_to_val.keys()),
            command=self._on_wt_mode_change,
            fg_color=BG_INPUT,
            selected_color=BG_BTN_HOVER,
            selected_hover_color=BORDER_STRONG,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_BTN,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
        )
        self.seg_wt_mode.set(self._wt_mode_from_val.get(s.wt_view_mode, "Auto (Air=Radar / Tank=Map)"))
        self.seg_wt_mode.pack(side="left", fill="x", expand=True)

        mrow2 = ctk.CTkFrame(map_card, fg_color="transparent")
        mrow2.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(mrow2, text="Map Framing:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 8))
        self._wt_zoom_to_val = {
            "Battle Zone (Auto-Crop)": "zone",
            "Full Map": "full",
        }
        self._wt_zoom_from_val = {v: k for k, v in self._wt_zoom_to_val.items()}
        self.seg_wt_zoom = ctk.CTkSegmentedButton(
            mrow2,
            values=list(self._wt_zoom_to_val.keys()),
            command=self._on_wt_zoom_change,
            fg_color=BG_INPUT,
            selected_color=BG_BTN_HOVER,
            selected_hover_color=BORDER_STRONG,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_BTN,
            text_color=TEXT_PRIMARY,
            corner_radius=6,
        )
        self.seg_wt_zoom.set(self._wt_zoom_from_val.get(s.wt_map_zoom, "Battle Zone (Auto-Crop)"))
        self.seg_wt_zoom.pack(side="left", padx=(0, 16))

        self.var_wt_grid = ctk.BooleanVar(value=s.wt_map_show_grid)
        ctk.CTkSwitch(
            mrow2,
            text="Tactical Grid & Scale (A1..G7)",
            variable=self.var_wt_grid,
            command=self._on_wt_grid_toggle,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(side="left")

        # Radar Crop Box & Color Filter Card
        cal = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        cal.pack(fill="x", padx=4, pady=(0, 10))

        ctk.CTkLabel(cal, text="RECTANGULAR RADAR CROP REGION & PHOSPHOR FILTER", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=14, pady=(12, 6))

        # Quick Monitor Presets + Visual Region Picker + Reset
        pre = ctk.CTkFrame(cal, fg_color="transparent")
        pre.pack(fill="x", padx=14, pady=(0, 6))
        self.btn_pick_radar = ctk.CTkButton(
            pre,
            text="⌖ Pick Radar on Screen (4s)",
            height=28,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._start_delayed_region_pick("radar"),
        )
        self.btn_pick_radar.pack(side="left", padx=(0, 8))
        ctk.CTkButton(pre, text="1080p Top-Right", height=26, width=106, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_wt_preset(1530, 24, 365, 290)).pack(side="left", padx=2)
        ctk.CTkButton(pre, text="1080p Mid-Right", height=26, width=106, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_wt_preset(1520, 220, 380, 320)).pack(side="left", padx=2)
        ctk.CTkButton(pre, text="1440p Top-Right", height=26, width=106, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_wt_preset(2050, 32, 480, 380)).pack(side="left", padx=2)
        ctk.CTkButton(
            pre,
            text="Reset Defaults",
            height=26,
            width=96,
            corner_radius=6,
            fg_color=BG_BTN_DANGER,
            hover_color=BG_BTN_DANGER_HOVER,
            border_width=1,
            border_color=BORDER_DANGER,
            text_color=STATUS_ERR,
            font=ctk.CTkFont(size=11),
            command=self._on_wt_reset_defaults,
        ).pack(side="right")

        # X / Y / W / H inputs
        coords = ctk.CTkFrame(cal, fg_color="transparent")
        coords.pack(fill="x", padx=14, pady=4)
        self._wt_entries: Dict[str, ctk.CTkEntry] = {}
        for col_i, (key, lbl, val) in enumerate(
            [
                ("wt_radar_x", "X:", s.wt_radar_x),
                ("wt_radar_y", "Y:", s.wt_radar_y),
                ("wt_radar_w", "Width:", s.wt_radar_w),
                ("wt_radar_h", "Height:", s.wt_radar_h),
            ]
        ):
            ctk.CTkLabel(coords, text=lbl, font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0 if col_i == 0 else 10, 4))
            ent = ctk.CTkEntry(coords, width=68, height=28, **ENTRY_STYLE)
            ent.insert(0, str(val))
            ent.pack(side="left")
            self._wt_entries[key] = ent

        ctk.CTkButton(
            coords,
            text="Apply Box",
            width=86,
            height=28,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            command=self._on_wt_save_box,
        ).pack(side="left", padx=(12, 0))

        # Color Filter + Threshold + FPS
        filt = ctk.CTkFrame(cal, fg_color="transparent")
        filt.pack(fill="x", padx=14, pady=(8, 6))
        ctk.CTkLabel(filt, text="HUD Color:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 6))
        self.cmb_wt_color = ctk.CTkOptionMenu(
            filt,
            values=["green", "cyan", "amber", "red", "white", "raw"],
            width=100,
            height=28,
            command=self._on_wt_filter_change,
            **OPT_MENU_STYLE,
        )
        self.cmb_wt_color.set(s.wt_radar_color)
        self.cmb_wt_color.pack(side="left", padx=(0, 14))

        ctk.CTkLabel(filt, text="Radar FPS:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 6))
        self.cmb_wt_fps = ctk.CTkOptionMenu(
            filt,
            values=["8", "12", "15", "20"],
            width=68,
            height=28,
            command=self._on_wt_filter_change,
            **OPT_MENU_STYLE,
        )
        self.cmb_wt_fps.set(str(s.wt_radar_fps) if str(s.wt_radar_fps) in ("8", "12", "15", "20") else "15")
        self.cmb_wt_fps.pack(side="left")

        thr_row = ctk.CTkFrame(cal, fg_color="transparent")
        thr_row.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkLabel(thr_row, text="Sky Rejection Threshold:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left")
        self.lbl_wt_thr = ctk.CTkLabel(thr_row, text=str(s.wt_color_threshold), width=36, font=ctk.CTkFont(family="Consolas", size=12, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_wt_thr.pack(side="left", padx=6)
        self.slider_wt_thr = ctk.CTkSlider(
            thr_row,
            from_=15,
            to=110,
            number_of_steps=19,
            command=self._on_wt_thr_slide,
            **SLIDER_STYLE,
        )
        self.slider_wt_thr.set(s.wt_color_threshold)
        self.slider_wt_thr.pack(side="left", fill="x", expand=True, padx=(4, 10))

        # Live Calibration Snap Comparison (Raw Crop vs Phosphor-Green Isolated)
        snap_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        snap_card.pack(fill="x", padx=4, pady=(0, 10))

        sh = ctk.CTkFrame(snap_card, fg_color="transparent")
        sh.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(sh, text="CALIBRATION SNAPSHOT · RAW DESKTOP CROP vs PHOSPHOR ISOLATED", font=ctk.CTkFont(family="Consolas", size=10, weight="bold"), text_color=TEXT_MUTED).pack(side="left")
        ctk.CTkButton(
            sh,
            text="Snap Test Capture",
            height=28,
            width=136,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            command=self._on_wt_snap_test,
        ).pack(side="right")

        prev_row = ctk.CTkFrame(snap_card, fg_color="transparent")
        prev_row.pack(fill="x", padx=14, pady=(0, 12))
        prev_row.grid_columnconfigure((0, 1), weight=1)

        self.lbl_wt_raw = ctk.CTkLabel(prev_row, text="Raw Crop\n(Click 'Snap Test Capture')", fg_color="#070709", corner_radius=6, height=160, text_color=TEXT_MUTED)
        self.lbl_wt_raw.grid(row=0, column=0, padx=(0, 6), sticky="nsew")
        self.lbl_wt_iso = ctk.CTkLabel(prev_row, text="Phosphor MFD Output\n(Sky Removed · High FPS)", fg_color="#050506", corner_radius=6, height=160, text_color=STATUS_OK)
        self.lbl_wt_iso.grid(row=0, column=1, padx=(6, 0), sticky="nsew")

        # EW / RWR Launch & Master Caution Hardware Strobe Card
        ew_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        ew_card.pack(fill="x", padx=4, pady=(0, 10))

        ew_hdr = ctk.CTkFrame(ew_card, fg_color="transparent")
        ew_hdr.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            ew_hdr,
            text="EW · RWR LAUNCH & MASTER CAUTION STROBES (CMD 0x88 · 18 FPS)",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        self.lbl_ew_state = ctk.CTkLabel(
            ew_hdr,
            text="● CLEAR",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color=TEXT_MUTED,
        )
        self.lbl_ew_state.pack(side="right")

        ctk.CTkLabel(
            ew_card,
            text="100% real-data alerts: passive RWR dial red/flash sensing (LOCK / LAUNCH) + native 8111 cockpit & /hudmsg\nwarnings (Tank LWS, Driver/Gunner KO, Engine Fire, Oil/Fuel Leaks, Over-G, Overheat, Bingo Fuel).",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))

        ew_toggles = ctk.CTkFrame(ew_card, fg_color="transparent")
        ew_toggles.pack(fill="x", padx=14, pady=(0, 8))
        self.var_ew_en = ctk.BooleanVar(value=s.wt_ew_enabled)
        ctk.CTkSwitch(
            ew_toggles,
            text="Enable Bezel Strobes",
            variable=self.var_ew_en,
            command=self._on_ew_options_change,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
            **SWITCH_STYLE,
        ).pack(side="left", padx=(0, 18))

        self.var_ew_bl = ctk.BooleanVar(value=s.wt_ew_backlight_pulse)
        ctk.CTkSwitch(
            ew_toggles,
            text="Pulse Backlight",
            variable=self.var_ew_bl,
            command=self._on_ew_options_change,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(side="left", padx=(0, 16))

        self.var_kill_hype = ctk.BooleanVar(value=s.wt_kill_hype_enabled)
        ctk.CTkSwitch(
            ew_toggles,
            text="Kill Hype Splash",
            variable=self.var_kill_hype,
            command=self._on_ew_options_change,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=ACCENT,
            **SWITCH_STYLE,
        ).pack(side="left", padx=(0, 14))

        self.var_kill_sound = ctk.BooleanVar(value=s.wt_kill_hype_sound)
        ctk.CTkSwitch(
            ew_toggles,
            text="Kill Chime",
            variable=self.var_kill_sound,
            command=self._on_ew_options_change,
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(side="left")

        # Live Hardware Strobe & Kill Hype Test Triggers
        test_row = ctk.CTkFrame(ew_card, fg_color="transparent")
        test_row.pack(fill="x", padx=14, pady=(2, 10))
        ctk.CTkButton(
            test_row,
            text="★ Test KILL HYPE",
            height=28,
            width=126,
            corner_radius=6,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.engine.trigger_wt_kill_hype_test,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(test_row, text="LAUNCH", height=26, width=68, corner_radius=6, fg_color=BG_BTN_DANGER, hover_color=BG_BTN_DANGER_HOVER, border_width=1, border_color=BORDER_DANGER, text_color=STATUS_ERR, font=ctk.CTkFont(size=11, weight="bold"), command=lambda: self.engine.trigger_wt_ew_test("launch")).pack(side="left", padx=2)
        ctk.CTkButton(test_row, text="FIRE", height=26, width=54, corner_radius=6, fg_color=BG_BTN_DANGER, hover_color=BG_BTN_DANGER_HOVER, border_width=1, border_color=BORDER_DANGER, text_color=STATUS_ERR, font=ctk.CTkFont(size=11, weight="bold"), command=lambda: self.engine.trigger_wt_ew_test("fire")).pack(side="left", padx=2)
        ctk.CTkButton(test_row, text="LWS", height=26, width=52, corner_radius=6, fg_color=BG_BTN_DANGER, hover_color=BG_BTN_DANGER_HOVER, border_width=1, border_color=BORDER_DANGER, text_color=STATUS_ERR, font=ctk.CTkFont(size=11, weight="bold"), command=lambda: self.engine.trigger_wt_ew_test("lws")).pack(side="left", padx=2)
        ctk.CTkButton(test_row, text="CREW KO", height=26, width=72, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, border_width=1, border_color=BORDER_STRONG, text_color=STATUS_WARN, font=ctk.CTkFont(size=11, weight="bold"), command=lambda: self.engine.trigger_wt_ew_test("crew_ko")).pack(side="left", padx=2)
        ctk.CTkButton(test_row, text="LOCK", height=26, width=56, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, border_width=1, border_color=BORDER_STRONG, text_color=STATUS_WARN, font=ctk.CTkFont(size=11, weight="bold"), command=lambda: self.engine.trigger_wt_ew_test("lock")).pack(side="left", padx=2)
        ctk.CTkButton(test_row, text="BINGO", height=26, width=58, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, border_width=1, border_color=BORDER_SUBTLE, text_color=TEXT_SECONDARY, font=ctk.CTkFont(size=11), command=lambda: self.engine.trigger_wt_ew_test("bingo")).pack(side="left", padx=2)

        # RWR Dial Crop Presets + Visual Picker
        rwr_pre = ctk.CTkFrame(ew_card, fg_color="transparent")
        rwr_pre.pack(fill="x", padx=14, pady=(0, 6))
        self.btn_pick_rwr = ctk.CTkButton(
            rwr_pre,
            text="⌖ Pick RWR on Screen (4s)",
            height=26,
            corner_radius=6,
            fg_color=BG_BTN_PRIMARY,
            hover_color=BG_BTN_PRIMARY_HOVER,
            text_color=TEXT_ON_PRIMARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._start_delayed_region_pick("rwr"),
        )
        self.btn_pick_rwr.pack(side="left", padx=(0, 8))
        ctk.CTkButton(rwr_pre, text="1080p Bot-Left", height=24, width=104, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_rwr_preset(24, 740, 250, 250)).pack(side="left", padx=2)
        ctk.CTkButton(rwr_pre, text="1080p Mid-Left", height=24, width=104, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_rwr_preset(24, 460, 240, 240)).pack(side="left", padx=2)
        ctk.CTkButton(rwr_pre, text="1440p Bot-Left", height=24, width=104, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=lambda: self._apply_rwr_preset(32, 990, 320, 320)).pack(side="left", padx=2)

        rwr_coords = ctk.CTkFrame(ew_card, fg_color="transparent")
        rwr_coords.pack(fill="x", padx=14, pady=4)
        self._rwr_entries: Dict[str, ctk.CTkEntry] = {}
        for col_i, (key, lbl, val) in enumerate(
            [
                ("wt_rwr_x", "RWR X:", s.wt_rwr_x),
                ("wt_rwr_y", "Y:", s.wt_rwr_y),
                ("wt_rwr_w", "W:", s.wt_rwr_w),
                ("wt_rwr_h", "H:", s.wt_rwr_h),
            ]
        ):
            ctk.CTkLabel(rwr_coords, text=lbl, font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0 if col_i == 0 else 8, 4))
            ent = ctk.CTkEntry(rwr_coords, width=62, height=28, **ENTRY_STYLE)
            ent.insert(0, str(val))
            ent.pack(side="left")
            self._rwr_entries[key] = ent

        ctk.CTkButton(
            rwr_coords,
            text="Apply & Snap RWR",
            width=126,
            height=28,
            corner_radius=6,
            fg_color=BG_BTN,
            hover_color=BG_BTN_HOVER,
            border_width=1,
            border_color=BORDER_STRONG,
            text_color=TEXT_PRIMARY,
            command=self._on_rwr_save_and_snap,
        ).pack(side="left", padx=(10, 0))

        rwr_sens = ctk.CTkFrame(ew_card, fg_color="transparent")
        rwr_sens.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkLabel(rwr_sens, text="Red Threat Threshold:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left")
        self.lbl_rwr_sens = ctk.CTkLabel(rwr_sens, text=str(s.wt_rwr_sensitivity), width=36, font=ctk.CTkFont(family="Consolas", size=12, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_rwr_sens.pack(side="left", padx=6)
        self.slider_rwr_sens = ctk.CTkSlider(
            rwr_sens,
            from_=20,
            to=110,
            number_of_steps=18,
            command=self._on_rwr_sens_slide,
            **SLIDER_STYLE,
        )
        self.slider_rwr_sens.set(s.wt_rwr_sensitivity)
        self.slider_rwr_sens.pack(side="left", fill="x", expand=True, padx=(4, 10))
        self.lbl_rwr_snap_info = ctk.CTkLabel(rwr_sens, text="Red: --%", font=ctk.CTkFont(family="Consolas", size=11), text_color=TEXT_MUTED)
        self.lbl_rwr_snap_info.pack(side="right")

    def _on_wt_auto_toggle(self) -> None:
        self.engine.set_wt_auto_takeover(bool(self.var_wt_auto.get()))

    def _on_wt_preview_toggle(self, target_view: str = "radar") -> None:
        if self._wt_preview_active == target_view:
            self._wt_preview_active = None
        else:
            self._wt_preview_active = target_view
        self.engine.set_wt_preview_view(self._wt_preview_active)
        self._sync_wt_preview_buttons()

    def _sync_wt_preview_buttons(self) -> None:
        if self._wt_preview_active == "radar":
            self.btn_wt_preview.configure(
                text="■ Stop Radar Preview",
                fg_color=BG_BTN_DANGER,
                hover_color=BG_BTN_DANGER_HOVER,
                text_color=STATUS_ERR,
                border_width=1,
                border_color=BORDER_DANGER,
            )
        else:
            self.btn_wt_preview.configure(
                text="▶ Preview FCR Radar",
                fg_color=BG_BTN_PRIMARY,
                hover_color=BG_BTN_PRIMARY_HOVER,
                text_color=TEXT_ON_PRIMARY,
                border_width=0,
            )

        if self._wt_preview_active == "map":
            self.btn_wt_preview_map.configure(
                text="■ Stop Map Preview",
                fg_color=BG_BTN_DANGER,
                hover_color=BG_BTN_DANGER_HOVER,
                text_color=STATUS_ERR,
                border_width=1,
                border_color=BORDER_DANGER,
            )
        else:
            self.btn_wt_preview_map.configure(
                text="▶ Preview Ground Map",
                fg_color=BG_BTN,
                hover_color=BG_BTN_HOVER,
                text_color=TEXT_PRIMARY,
                border_width=1,
                border_color=BORDER_STRONG,
            )

    def _on_wt_switch_view_now(self) -> None:
        self.engine.toggle_wt_view()
        if self._wt_preview_active is not None:
            self._wt_preview_active = "map" if self._wt_preview_active == "radar" else "radar"
            self._sync_wt_preview_buttons()

    def _on_wt_mode_change(self, label: str) -> None:
        val = self._wt_mode_to_val.get(label, "auto")
        self.engine.set_wt_view_mode(val)

    def _on_wt_zoom_change(self, label: str) -> None:
        val = self._wt_zoom_to_val.get(label, "zone")
        self.engine.set_wt_map_options(zoom_mode=val)

    def _on_wt_grid_toggle(self) -> None:
        self.engine.set_wt_map_options(show_grid=bool(self.var_wt_grid.get()))

    def _apply_wt_preset(self, x: int, y: int, w: int, h: int) -> None:
        for k, v in (("wt_radar_x", x), ("wt_radar_y", y), ("wt_radar_w", w), ("wt_radar_h", h)):
            ent = self._wt_entries[k]
            ent.delete(0, "end")
            ent.insert(0, str(v))
        self._on_wt_save_box()

    def _on_wt_save_box(self) -> None:
        s = self.storage.settings
        for k in ("wt_radar_x", "wt_radar_y", "wt_radar_w", "wt_radar_h"):
            try:
                val = int(self._wt_entries[k].get().strip())
                setattr(s, k, max(0 if k.endswith(("x", "y")) else 64, val))
            except ValueError:
                pass
        self.storage.save()
        self._on_wt_snap_test()

    def _on_wt_filter_change(self, _val: str) -> None:
        s = self.storage.settings
        s.wt_radar_color = self.cmb_wt_color.get()
        try:
            s.wt_radar_fps = int(self.cmb_wt_fps.get())
        except ValueError:
            pass
        self.storage.save()
        if self._wt_last_raw_snap is not None and self._wt_snap_kind == "radar":
            self._render_radar_snap_preview(self._wt_last_raw_snap)

    def _on_wt_thr_slide(self, value: float) -> None:
        thr = int(round(value))
        self.lbl_wt_thr.configure(text=str(thr))
        self.storage.settings.wt_color_threshold = thr
        self.storage.save()
        if self._wt_last_raw_snap is not None and self._wt_snap_kind == "radar":
            self._render_radar_snap_preview(self._wt_last_raw_snap)

    def _render_radar_snap_preview(self, raw: np.ndarray) -> None:
        s = self.storage.settings
        iso = self.engine.wt_radar.isolate_hud_pixels(
            raw,
            color_mode=s.wt_radar_color,
            threshold=s.wt_color_threshold,
        )
        raw_pil = Image.fromarray(raw, mode="RGB")
        iso_pil = Image.fromarray(iso, mode="RGB")
        self._wt_raw_ctk = ctk.CTkImage(light_image=raw_pil, dark_image=raw_pil, size=(240, 155))
        self._wt_iso_ctk = ctk.CTkImage(light_image=iso_pil, dark_image=iso_pil, size=(240, 155))
        self.lbl_wt_raw.configure(image=self._wt_raw_ctk, text="")
        self.lbl_wt_iso.configure(image=self._wt_iso_ctk, text="")

    def _on_wt_snap_test(self) -> None:
        s = self.storage.settings
        raw = self.engine.wt_radar.capture_raw(s.wt_radar_x, s.wt_radar_y, s.wt_radar_w, s.wt_radar_h)
        if raw is None:
            return
        self._wt_last_raw_snap = raw
        self._wt_snap_kind = "radar"
        self._render_radar_snap_preview(raw)

    def _on_wt_reset_defaults(self) -> None:
        s = self.storage.settings
        s.wt_radar_color = "green"
        s.wt_color_threshold = 38
        s.wt_radar_fps = 15
        s.wt_ew_enabled = True
        s.wt_ew_backlight_pulse = True
        s.wt_rwr_sensitivity = 55
        s.wt_view_mode = "auto"
        s.wt_map_zoom = "zone"
        s.wt_map_show_grid = True
        self.storage.save()

        self.cmb_wt_color.set("green")
        self.cmb_wt_fps.set("15")
        self.slider_wt_thr.set(38)
        self.lbl_wt_thr.configure(text="38")
        self.var_ew_en.set(True)
        self.var_ew_bl.set(True)
        self.slider_rwr_sens.set(55)
        self.lbl_rwr_sens.configure(text="55")
        self.seg_wt_mode.set(self._wt_mode_from_val["auto"])
        self.seg_wt_zoom.set(self._wt_zoom_from_val["zone"])
        self.var_wt_grid.set(True)
        self.engine.set_wt_view_mode("auto")
        self.engine.set_wt_map_options(zoom_mode="zone", show_grid=True)
        if self._wt_last_raw_snap is not None and self._wt_snap_kind == "radar":
            self._render_radar_snap_preview(self._wt_last_raw_snap)

    def _start_delayed_region_pick(self, target: str) -> None:
        """4-second countdown -> passive 1-shot screenshot -> drag rectangle inside Studio (zero overlay on WT)."""
        btn = self.btn_pick_radar if target == "radar" else self.btn_pick_rwr
        orig_txt = "⌖ Pick Radar on Screen (4s)" if target == "radar" else "⌖ Pick RWR on Screen (4s)"

        def _tick(rem: int) -> None:
            try:
                if rem > 0:
                    btn.configure(text=f"Switch to WT… {rem}s", state="disabled")
                    self.after(1000, lambda: _tick(rem - 1))
                    return
                cap = self.engine.wt_radar.capture_full_primary()
                try:
                    import winsound
                    winsound.Beep(1040, 80)
                except Exception:  # noqa: BLE001
                    pass
                if cap is None:
                    messagebox.showwarning("Capture Failed", "Could not capture the primary monitor.")
                    return
                rgb_full, ox, oy = cap
                # Restore parent WITHOUT topmost pulse so the child picker dialog is never buried behind it!
                self._is_visible = True
                try:
                    self.state("normal")
                except Exception:  # noqa: BLE001
                    pass
                self.deiconify()
                self.attributes("-topmost", False)
                self._open_region_crop_dialog(target, rgb_full, ox, oy)
            except Exception:
                logger.exception("Region pick failed for %s", target)
            finally:
                if rem <= 0:
                    try:
                        btn.configure(text=orig_txt, state="normal")
                    except Exception:  # noqa: BLE001
                        pass

        _tick(4)

    def _open_region_crop_dialog(self, target: str, rgb_full: np.ndarray, ox: int, oy: int) -> None:
        """Clean non-locking Studio dialog showing a frozen screenshot to drag-select Radar or RWR coords."""
        full_h, full_w = rgb_full.shape[:2]
        # Comfortable size that fits cleanly even at 125-150% Windows DPI scaling
        max_cw, max_ch = 760, 428
        scale = min(max_cw / full_w, max_ch / full_h)
        disp_w = max(1, int(round(full_w * scale)))
        disp_h = max(1, int(round(full_h * scale)))

        dlg = ctk.CTkToplevel(self)
        title_lbl = "RADAR" if target == "radar" else "RWR DIAL"
        dlg.title(f"Drag to Select War Thunder {title_lbl} Box")
        dlg.geometry(f"{disp_w + 36}x{disp_h + 92}")
        dlg.configure(fg_color=BG_APP)
        dlg.transient(self)
        dlg.lift()
        dlg.attributes("-topmost", True)
        dlg.focus_force()
        dlg.after(300, lambda: dlg.attributes("-topmost", False) if dlg.winfo_exists() else None)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        state = {"x0": 0, "y0": 0, "rect": None, "box": None}
        s = self.storage.settings

        def _apply() -> None:
            if not state["box"]:
                dlg.destroy()
                return
            lx, ly, lw, lh = state["box"]
            rx1 = max(0, min(full_w - 2, lx - ox))
            ry1 = max(0, min(full_h - 2, ly - oy))
            rx2 = max(rx1 + 2, min(full_w, rx1 + lw))
            ry2 = max(ry1 + 2, min(full_h, ry1 + lh))
            crop_rgb = rgb_full[ry1:ry2, rx1:rx2].copy()

            if target == "radar":
                for k, v in (("wt_radar_x", lx), ("wt_radar_y", ly), ("wt_radar_w", lw), ("wt_radar_h", lh)):
                    setattr(s, k, v)
                    ent = self._wt_entries[k]
                    ent.delete(0, "end")
                    ent.insert(0, str(v))
                self.storage.save()
                self._wt_last_raw_snap = crop_rgb
                self._wt_snap_kind = "radar"
                self._render_radar_snap_preview(crop_rgb)
            else:
                for k, v in (("wt_rwr_x", lx), ("wt_rwr_y", ly), ("wt_rwr_w", lw), ("wt_rwr_h", lh)):
                    setattr(s, k, v)
                    ent = self._rwr_entries[k]
                    ent.delete(0, "end")
                    ent.insert(0, str(v))
                self.storage.save()
                self._rwr_last_raw_snap = crop_rgb
                self._wt_snap_kind = "rwr"
                red_pct, vis = self.engine.wt_rwr.analyze_rwr_rgb(crop_rgb, sensitivity=s.wt_rwr_sensitivity)
                self.lbl_rwr_snap_info.configure(
                    text=f"Red: {red_pct:.2f}%",
                    text_color=STATUS_ERR if red_pct >= 0.45 else TEXT_MUTED,
                )
                raw_pil = Image.fromarray(crop_rgb, mode="RGB")
                vis_pil = Image.fromarray(vis, mode="RGB")
                self._wt_raw_ctk = ctk.CTkImage(light_image=raw_pil, dark_image=raw_pil, size=(240, 155))
                self._wt_iso_ctk = ctk.CTkImage(light_image=vis_pil, dark_image=vis_pil, size=(240, 155))
                self.lbl_wt_raw.configure(image=self._wt_raw_ctk, text="")
                self.lbl_wt_iso.configure(image=self._wt_iso_ctk, text="")
            dlg.destroy()

        # Put Apply & Cancel right in the top bar so they can NEVER be clipped off-screen on high-DPI displays!
        top_bar = ctk.CTkFrame(dlg, fg_color="transparent")
        top_bar.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(
            top_bar,
            text=f"Drag box over {title_lbl} ({full_w}×{full_h})",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkButton(top_bar, text="Cancel", width=76, height=28, corner_radius=6, fg_color=BG_BTN, hover_color=BG_BTN_HOVER, text_color=TEXT_SECONDARY, command=dlg.destroy).pack(side="right", padx=(6, 0))
        ctk.CTkButton(top_bar, text=f"Apply {title_lbl}", width=124, height=28, corner_radius=6, fg_color=BG_BTN_PRIMARY, hover_color=BG_BTN_PRIMARY_HOVER, text_color=TEXT_ON_PRIMARY, font=ctk.CTkFont(size=12, weight="bold"), command=_apply).pack(side="right", padx=(10, 0))
        lbl_sel = ctk.CTkLabel(top_bar, text="Drag to select", font=ctk.CTkFont(family="Consolas", size=11), text_color=ACCENT)
        lbl_sel.pack(side="right", padx=(0, 8))

        canvas = tk.Canvas(
            dlg,
            width=disp_w,
            height=disp_h,
            bg="#050506",
            highlightthickness=1,
            highlightbackground=BORDER_STRONG,
            cursor="crosshair",
        )
        canvas.pack(padx=16, pady=(2, 12))

        pil_disp = Image.fromarray(rgb_full, mode="RGB").resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        tk_img = ImageTk.PhotoImage(pil_disp)
        canvas.image = tk_img  # keep ref alive
        canvas.create_image(0, 0, anchor="nw", image=tk_img)

        # Show current saved box as a faint dashed reference
        cur_x = (s.wt_radar_x if target == "radar" else s.wt_rwr_x) - ox
        cur_y = (s.wt_radar_y if target == "radar" else s.wt_rwr_y) - oy
        cur_w = s.wt_radar_w if target == "radar" else s.wt_rwr_w
        cur_h = s.wt_radar_h if target == "radar" else s.wt_rwr_h
        canvas.create_rectangle(
            cur_x * scale,
            cur_y * scale,
            (cur_x + cur_w) * scale,
            (cur_y + cur_h) * scale,
            outline="#666674",
            dash=(4, 4),
            width=1,
        )

        def _on_down(ev) -> None:
            state["x0"], state["y0"] = ev.x, ev.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline=ACCENT, width=2)

        def _on_drag(ev) -> None:
            if state["rect"] is None:
                return
            x1 = max(0, min(disp_w, ev.x))
            y1 = max(0, min(disp_h, ev.y))
            canvas.coords(state["rect"], state["x0"], state["y0"], x1, y1)
            lx = int(round(min(state["x0"], x1) / scale)) + ox
            ly = int(round(min(state["y0"], y1) / scale)) + oy
            lw = max(64, int(round(abs(x1 - state["x0"]) / scale)))
            lh = max(64, int(round(abs(y1 - state["y0"]) / scale)))
            state["box"] = (lx, ly, lw, lh)
            lbl_sel.configure(text=f"X={lx} Y={ly} W={lw} H={lh}")

        canvas.bind("<ButtonPress-1>", _on_down)
        canvas.bind("<B1-Motion>", _on_drag)

    def _on_rwr_sens_slide(self, value: float) -> None:
        val = int(round(value))
        self.lbl_rwr_sens.configure(text=str(val))
        self.storage.settings.wt_rwr_sensitivity = val
        self.storage.save()
        if self._rwr_last_raw_snap is not None and self._wt_snap_kind == "rwr":
            red_pct, vis = self.engine.wt_rwr.analyze_rwr_rgb(self._rwr_last_raw_snap, sensitivity=val)
            self.lbl_rwr_snap_info.configure(
                text=f"Red: {red_pct:.2f}%",
                text_color=STATUS_ERR if red_pct >= 0.45 else TEXT_MUTED,
            )
            vis_pil = Image.fromarray(vis, mode="RGB")
            self._wt_iso_ctk = ctk.CTkImage(light_image=vis_pil, dark_image=vis_pil, size=(240, 155))
            self.lbl_wt_iso.configure(image=self._wt_iso_ctk, text="")

    def _on_ew_options_change(self) -> None:
        s = self.storage.settings
        s.wt_ew_enabled = bool(self.var_ew_en.get())
        s.wt_ew_backlight_pulse = bool(self.var_ew_bl.get())
        s.wt_kill_hype_enabled = bool(self.var_kill_hype.get())
        s.wt_kill_hype_sound = bool(self.var_kill_sound.get())
        self.storage.save()
        self.engine.force_redraw()

    def _apply_rwr_preset(self, x: int, y: int, w: int, h: int) -> None:
        for k, v in (("wt_rwr_x", x), ("wt_rwr_y", y), ("wt_rwr_w", w), ("wt_rwr_h", h)):
            ent = self._rwr_entries[k]
            ent.delete(0, "end")
            ent.insert(0, str(v))
        self._on_rwr_save_and_snap()

    def _on_rwr_save_and_snap(self) -> None:
        s = self.storage.settings
        for k in ("wt_rwr_x", "wt_rwr_y", "wt_rwr_w", "wt_rwr_h"):
            try:
                val = int(self._rwr_entries[k].get().strip())
                setattr(s, k, max(0 if k.endswith(("x", "y")) else 64, val))
            except ValueError:
                pass
        self.storage.save()
        raw = self.engine.wt_radar.capture_raw(s.wt_rwr_x, s.wt_rwr_y, s.wt_rwr_w, s.wt_rwr_h)
        if raw is None:
            return
        self._rwr_last_raw_snap = raw
        self._wt_snap_kind = "rwr"
        red_pct, vis = self.engine.wt_rwr.analyze_rwr_rgb(raw, sensitivity=s.wt_rwr_sensitivity)
        self.lbl_rwr_snap_info.configure(
            text=f"Red: {red_pct:.2f}%",
            text_color=STATUS_ERR if red_pct >= 0.45 else TEXT_MUTED,
        )
        raw_pil = Image.fromarray(raw, mode="RGB")
        vis_pil = Image.fromarray(vis, mode="RGB")
        self._wt_raw_ctk = ctk.CTkImage(light_image=raw_pil, dark_image=raw_pil, size=(240, 155))
        self._wt_iso_ctk = ctk.CTkImage(light_image=vis_pil, dark_image=vis_pil, size=(240, 155))
        self.lbl_wt_raw.configure(image=self._wt_raw_ctk, text="")
        self.lbl_wt_iso.configure(image=self._wt_iso_ctk, text="")

    # =========================================================================
    # TAB 5: MEMORY MANAGEMENT & SETTINGS
    # =========================================================================

    def _build_memory_tab(self) -> None:
        scroll = ctk.CTkScrollableFrame(self.tab_memory, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=6, pady=6)

        # RAM Cache Card
        ram_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        ram_card.pack(fill="x", padx=4, pady=(0, 10))

        ctk.CTkLabel(ram_card, text="PRE-BAKED FRAME RAM CACHE · LRU MEMORY MANAGER", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            ram_card,
            text="Note: Turing 3.5\" Rev A (USB35INCHIPSV2) streams frames over USB (~256 KB/s) with no onboard flash.\nClips are pre-converted with per-frame dirty rects in PC RAM and automatically LRU-evicted above budget.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))

        self.lbl_ram_usage = ctk.CTkLabel(ram_card, text="RAM Cache: 0.0 / 128 MB", font=ctk.CTkFont(family="Consolas", size=12, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_ram_usage.pack(anchor="w", padx=14)
        self.bar_ram = ctk.CTkProgressBar(ram_card, height=6, progress_color=ACCENT, fg_color="#24242B", corner_radius=3)
        self.bar_ram.pack(fill="x", padx=14, pady=(6, 10))
        self.bar_ram.set(0.0)

        ctrl_row = ctk.CTkFrame(ram_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(ctrl_row, text="Max RAM Budget (MB):", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left")
        self.lbl_ram_budget = ctk.CTkLabel(ctrl_row, text=f"{self.storage.settings.max_ram_cache_mb} MB", width=64, font=ctk.CTkFont(family="Consolas", size=12, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_ram_budget.pack(side="left", padx=6)
        self.slider_ram = ctk.CTkSlider(
            ctrl_row,
            from_=32,
            to=512,
            number_of_steps=15,
            command=self._on_ram_budget_change,
            **SLIDER_STYLE,
        )
        self.slider_ram.set(self.storage.settings.max_ram_cache_mb)
        self.slider_ram.pack(side="left", fill="x", expand=True, padx=(4, 12))

        ctk.CTkButton(
            ctrl_row,
            text="Clear RAM Cache",
            width=130,
            height=28,
            corner_radius=6,
            fg_color=BG_BTN_DANGER,
            hover_color=BG_BTN_DANGER_HOVER,
            border_width=1,
            border_color=BORDER_DANGER,
            text_color=STATUS_ERR,
            command=self._on_clear_ram_cache,
        ).pack(side="right")

        self.lbl_cached_clips = ctk.CTkLabel(
            ram_card,
            text="Cached clips: (none)",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=TEXT_MUTED,
            justify="left",
            anchor="w",
        )
        self.lbl_cached_clips.pack(fill="x", padx=14, pady=(2, 12))

        # Hardware & Startup Card
        hw_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        hw_card.pack(fill="x", padx=4, pady=(0, 10))

        ctk.CTkLabel(hw_card, text="HARDWARE, PROTOCOL & STARTUP", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=14, pady=(12, 8))

        p_row = ctk.CTkFrame(hw_card, fg_color="transparent")
        p_row.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(p_row, text="Display Protocol:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 10))
        self.cmb_proto = ctk.CTkOptionMenu(
            p_row,
            values=["auto", "turing_a", "turing_b", "turing_c", "xuanfang"],
            width=140,
            command=self._on_protocol_change,
            **OPT_MENU_STYLE,
        )
        self.cmb_proto.set(self.storage.settings.protocol)
        self.cmb_proto.pack(side="left")

        self.var_autostart = ctk.BooleanVar(value=is_autostart_enabled())
        ctk.CTkSwitch(
            hw_card,
            text="Launch with Windows",
            variable=self.var_autostart,
            command=self._on_toggle_autostart,
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(anchor="w", padx=14, pady=(8, 2))

        self.var_start_min = ctk.BooleanVar(value=self.storage.settings.start_minimized)
        ctk.CTkSwitch(
            hw_card,
            text="Start Minimized to Windows System Tray on Auto-Launch",
            variable=self.var_start_min,
            command=self._on_startup_options_change,
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(anchor="w", padx=14, pady=6)

        self.var_off_exit = ctk.BooleanVar(value=self.storage.settings.turn_off_on_exit)
        ctk.CTkSwitch(
            hw_card,
            text="Turn Off Display Backlight on Exit",
            variable=self.var_off_exit,
            command=self._on_startup_options_change,
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(anchor="w", padx=14, pady=(2, 10))

        names = {"next": "Next item", "wt_toggle": "WT Radar/Map", "task_done": "Task done", "task_skip": "Task skip",
                 "story": "Story"}
        status = getattr(getattr(self.engine, "input", None), "status", {}) or {}
        hk_text = " · ".join(f"{status[k]} {v}" for k, v in names.items() if k in status) or "Hotkeys not active"
        ctk.CTkLabel(
            hw_card,
            text=f"Hotkeys: {hk_text}. Up+Down together opens the screen-mode selector (Auto, Checklist, Calendar, Claude, Tokens, Playlist, Story). Orientation is set from the UI/Tray only.",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color=TEXT_MUTED,
            justify="left",
            anchor="w",
            wraplength=600,
        ).pack(fill="x", padx=14, pady=(0, 12))

        # Antigravity Live Auto-Monitor Card
        agy_card = ctk.CTkFrame(scroll, fg_color=BG_CARD, corner_radius=8, border_width=1, border_color=BORDER_SUBTLE)
        agy_card.pack(fill="x", padx=4, pady=(0, 10))

        ctk.CTkLabel(agy_card, text="ANTIGRAVITY & CLAUDE CODE AUTO-DETECT & LIVE MONITOR", font=ctk.CTkFont(family="Consolas", size=11, weight="bold"), text_color=TEXT_MUTED).pack(anchor="w", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            agy_card,
            text="Detects Antigravity and Claude Code, shows live focus, plan progress & tool snippets while working,\nthen a TASK COMPLETE screen. Claude Code is read from its local session logs (zero tokens, no API calls).",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_MUTED,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))

        hold_row = ctk.CTkFrame(agy_card, fg_color="transparent")
        hold_row.pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(hold_row, text="Task-Complete Hold Duration:", font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(side="left")
        self.lbl_agy_hold = ctk.CTkLabel(hold_row, text=f"{self.storage.settings.antigravity_done_hold_s}s", width=44, font=ctk.CTkFont(family="Consolas", size=12, weight="bold"), text_color=TEXT_PRIMARY)
        self.lbl_agy_hold.pack(side="left", padx=6)
        self.slider_agy_hold = ctk.CTkSlider(
            hold_row,
            from_=5,
            to=60,
            number_of_steps=11,
            command=self._on_agy_hold_change,
            **SLIDER_STYLE,
        )
        self.slider_agy_hold.set(self.storage.settings.antigravity_done_hold_s)
        self.slider_agy_hold.pack(side="left", fill="x", expand=True, padx=(4, 10))

        self.var_agy_sound = ctk.BooleanVar(value=self.storage.settings.antigravity_done_sound)
        ctk.CTkSwitch(
            agy_card,
            text="Play Subtle Chime When Antigravity Finishes a Task",
            variable=self.var_agy_sound,
            command=self._on_agy_sound_change,
            text_color=TEXT_SECONDARY,
            **SWITCH_STYLE,
        ).pack(anchor="w", padx=14, pady=(2, 12))

    # =========================================================================
    # CALLBACKS & LIVE POLLERS
    # =========================================================================

    def _on_global_orient_change(self, label: str) -> None:
        deg = ORIENT_OPTIONS.get(label, 0)
        self.engine.set_rotation(deg)

    def _on_brightness_slide(self, value: float) -> None:
        pct = int(round(value))
        self.lbl_bright.configure(text=f"{pct}%")
        self.engine.set_brightness(pct)

    def _on_toggle_autostart(self) -> None:
        enabled = bool(self.var_autostart.get())
        ok = set_autostart(
            enabled,
            self.app_script_path,
            start_minimized=bool(self.var_start_min.get()),
        )
        if not ok:
            self.var_autostart.set(is_autostart_enabled())

    def _on_toggle_agy_auto(self) -> None:
        self.engine.set_antigravity_auto_takeover(bool(self.var_agy_auto.get()))

    def _on_toggle_claude_auto(self) -> None:
        self.engine.set_claude_auto_takeover(bool(self.var_claude_auto.get()))

    def _on_agy_hold_change(self, value: float) -> None:
        sec = int(round(value))
        self.lbl_agy_hold.configure(text=f"{sec}s")
        self.storage.settings.antigravity_done_hold_s = sec
        self.storage.save()
        self.engine.apply_settings()

    def _on_agy_sound_change(self) -> None:
        self.storage.settings.antigravity_done_sound = bool(self.var_agy_sound.get())
        self.storage.save()

    def _on_startup_options_change(self) -> None:
        self.storage.settings.start_minimized = bool(self.var_start_min.get())
        self.storage.settings.turn_off_on_exit = bool(self.var_off_exit.get())
        self.storage.save()
        if self.var_autostart.get():
            set_autostart(True, self.app_script_path, start_minimized=self.storage.settings.start_minimized)

    def _on_protocol_change(self, proto: str) -> None:
        self.storage.settings.protocol = proto
        self.storage.save()
        self.engine.apply_settings()

    def _on_ram_budget_change(self, value: float) -> None:
        mb = int(round(value))
        self.lbl_ram_budget.configure(text=f"{mb} MB")
        self.storage.settings.max_ram_cache_mb = mb
        self.storage.save()
        self.engine.apply_settings()
        self._refresh_memory_panel()

    def _on_clear_ram_cache(self) -> None:
        self.engine.memory.clear_all()
        self.engine.notify_playlist_changed()
        self._refresh_memory_panel()

    def _refresh_memory_panel(self) -> None:
        if not hasattr(self, "lbl_ram_usage"):
            return
        rep = self.engine.memory.get_memory_report()
        used = rep["used_mb"]
        max_mb = max(1, rep["max_mb"])
        self.lbl_ram_usage.configure(
            text=f"RAM Cache: {used:.2f} MB / {max_mb} MB  ({rep['clip_count']} active pre-baked clips)"
        )
        self.bar_ram.set(min(1.0, used / max_mb))
        if not rep["clips"]:
            self.lbl_cached_clips.configure(text="Cached clips: (none loaded yet)")
        else:
            lines = [
                f"• {c['name']:<22} | {c['zone']:<7} | {c['rotation']:3d}° | {c['frames']:3d}f | {c['ram_mb']:5.2f} MB | ~{c['est_fps']:.1f} FPS"
                for c in rep["clips"]
            ]
            self.lbl_cached_clips.configure(text="\n".join(lines))

    def _poll_memory_tab(self) -> None:
        if self._is_visible:
            self._refresh_memory_panel()
            try:
                self._refresh_today(only_if_changed=True)
            except Exception:  # noqa: BLE001
                pass
        self.after(2000, self._poll_memory_tab)

    def _poll_preview_and_status(self) -> None:
        if self._is_visible:
            snap: EngineSnapshot = self.engine.get_snapshot()

            if snap.connected:
                self.lbl_conn.configure(
                    text=f"● {snap.port} · {snap.protocol}",
                    text_color=STATUS_OK,
                )
            else:
                self.lbl_conn.configure(
                    text=f"● {snap.status_message}",
                    text_color=STATUS_WARN,
                )

            self.lbl_now_playing.configure(text=f"{snap.active_item_name}")
            self.lbl_progress.configure(text=snap.progress_label)
            self.progress_bar.set(snap.progress_ratio)
            self.lbl_perf.configure(text=f"{snap.measured_fps:.1f} FPS · {snap.tx_kbps:.0f} KB/s")
            self.btn_pause.configure(text="▶ Play" if snap.paused else "⏸ Pause")

            agy_colors = {
                "working": STATUS_INFO,
                "done": STATUS_OK,
                "ready": TEXT_SECONDARY,
                "offline": TEXT_MUTED,
            }
            self.lbl_agy_badge.configure(
                text=snap.agy_state.upper(),
                text_color=agy_colors.get(snap.agy_state, TEXT_MUTED),
            )
            if self.var_agy_auto.get() != self.storage.settings.antigravity_auto_takeover:
                self.var_agy_auto.set(self.storage.settings.antigravity_auto_takeover)
            self.lbl_claude_badge.configure(
                text=snap.claude_state.upper(),
                text_color=agy_colors.get(snap.claude_state, TEXT_MUTED),
            )
            if self.var_claude_auto.get() != self.storage.settings.claude_auto_takeover:
                self.var_claude_auto.set(self.storage.settings.claude_auto_takeover)

            view_tag = "MAP" if snap.wt_active_view == "map" else "FCR"
            wt_map = {
                "in_match": (f"● IN MATCH: {snap.wt_vehicle or 'LIVE'} [{view_tag}]", STATUS_OK),
                "hangar": (f"● HANGAR (8111 ONLINE · {view_tag})", STATUS_WARN),
                "offline": ("● OFFLINE", TEXT_MUTED),
            }
            wt_txt, wt_col = wt_map.get(snap.wt_status, ("● OFFLINE", TEXT_MUTED))
            if hasattr(self, "lbl_wt_status"):
                self.lbl_wt_status.configure(text=wt_txt, text_color=wt_col)
                if self.var_wt_auto.get() != self.storage.settings.wt_auto_takeover:
                    self.var_wt_auto.set(self.storage.settings.wt_auto_takeover)
                if self._wt_preview_active is not None and snap.wt_active_view != self._wt_preview_active:
                    self._wt_preview_active = snap.wt_active_view
                    self._sync_wt_preview_buttons()
                if snap.wt_alert_kind != "clear" and snap.wt_alert_label:
                    ew_col = STATUS_ERR if snap.wt_alert_kind in ("launch", "lws", "over_g", "overheat") else STATUS_WARN
                    self.lbl_ew_state.configure(text=f"● {snap.wt_alert_label}", text_color=ew_col)
                else:
                    self.lbl_ew_state.configure(text="● CLEAR", text_color=TEXT_MUTED)

            orient_lbl = ORIENT_REV.get(self.storage.settings.rotation, "0° V")
            if self.seg_orient.get() != orient_lbl:
                self.seg_orient.set(orient_lbl)

            if snap.active_item_id != self._last_active_item_id:
                self._last_active_item_id = snap.active_item_id
                for iid, frame in self._playlist_cards.items():
                    active = iid == snap.active_item_id
                    frame.configure(
                        fg_color=BG_CARD_ACTIVE if active else BG_CARD,
                        border_width=1,
                        border_color=BORDER_ACCENT if active else BORDER_SUBTLE,
                    )

            ver, pil_img = self.engine.get_preview_copy()
            if ver != self._last_preview_ver:
                self._last_preview_ver = ver
                # Scale smoothly inside 268x280 preview bezel preserving Vertical / Horizontal aspect
                pw, ph = pil_img.size
                scale = min(268 / pw, 260 / ph)
                disp_size = (max(1, int(round(pw * scale))), max(1, int(round(ph * scale))))
                self._preview_ctk_img = ctk.CTkImage(
                    light_image=pil_img,
                    dark_image=pil_img,
                    size=disp_size,
                )
                self.lbl_preview.configure(image=self._preview_ctk_img, text="")

        # 10 Hz refresh when open; ultra-low 1 Hz check when minimized to tray
        self.after(100 if self._is_visible else 1000, self._poll_preview_and_status)
