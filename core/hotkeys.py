"""Global keyboard input for the engine (Windows): hotkeys that cannot misfire + arrow-key checklist.

Why not pynput any more: its GlobalHotKeys kept its own record of which modifiers were held and ran our
callbacks on the keyboard-hook thread. A callback that waited for the busy render loop made Windows time
the hook out and drop the Ctrl/Alt key-ups, so "Ctrl+Alt" stayed held forever and a bare P started a
story (a bare D/X/M/S toggled tasks, the War Thunder view and the playlist).

Here:
* Hotkeys use RegisterHotKey. Windows itself matches the modifiers, so a key pressed without them can
  never fire a hotkey, and a combination is never handed to two programs at once.
* The checklist keys use a minimal WH_KEYBOARD_LL hook that only looks at the arrows, Esc and the paging
  keys. Up+Down pressed together opens/closes the mode wheel (and the checklist); while it is open those keys are captured
  (the focused app does not also get them). With Ctrl/Alt/Shift/Win held, keys always pass through.
* Nothing slow ever runs on the hook thread: events go through a queue to a worker thread.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple  # noqa: F401

logger = logging.getLogger("mini_display.input")

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x0008, 0x4000

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
VK_ESCAPE, VK_PRIOR, VK_NEXT, VK_END, VK_HOME = 0x1B, 0x21, 0x22, 0x23, 0x24
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28

NAV_NAMES: Dict[int, str] = {
    VK_UP: "up",
    VK_DOWN: "down",
    VK_LEFT: "left",
    VK_RIGHT: "right",
    VK_ESCAPE: "esc",
    VK_PRIOR: "pgup",
    VK_NEXT: "pgdn",
    VK_HOME: "home",
    VK_END: "end",
}

_NAMED_VK: Dict[str, int] = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "page_up": 0x21, "page_down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "print_screen": 0x2C,
}
_NAMED_VK.update({f"f{n}": 0x70 + n - 1 for n in range(1, 25)})
_MOD_TOKENS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL, "ctrl_l": MOD_CONTROL, "ctrl_r": MOD_CONTROL,
    "alt": MOD_ALT, "alt_l": MOD_ALT, "alt_r": MOD_ALT, "alt_gr": MOD_ALT | MOD_CONTROL,
    "shift": MOD_SHIFT, "shift_l": MOD_SHIFT, "shift_r": MOD_SHIFT,
    "cmd": MOD_WIN, "win": MOD_WIN, "super": MOD_WIN, "cmd_l": MOD_WIN, "cmd_r": MOD_WIN,
}


@dataclass(frozen=True)
class Hotkey:
    mods: int
    vk: int
    label: str


def parse_hotkey(spec: str) -> Optional[Hotkey]:
    """'<ctrl>+<alt>+p' (pynput style, also 'ctrl+alt+p') -> Hotkey. Needs Ctrl, Alt or Win:
    a hotkey without one of them would steal normal typing, so it is refused."""
    tokens = [t.strip().strip("<>").lower() for t in (spec or "").split("+") if t.strip()]
    if not tokens:
        return None
    mods, labels = 0, []
    for tok in tokens[:-1]:
        m = _MOD_TOKENS.get(tok)
        if m is None:
            return None
        mods |= m
    key = tokens[-1]
    vk: Optional[int] = None
    if key in _NAMED_VK:
        vk = _NAMED_VK[key]
        key_label = key.replace("_", " ").title() if len(key) > 3 else key.upper()
    elif len(key) == 1 and (key.isascii() and key.isalnum()):
        vk = ord(key.upper())
        key_label = key.upper()
    elif len(key) == 1 and sys.platform == "win32":
        import ctypes

        res = ctypes.windll.user32.VkKeyScanW(ord(key))
        if res != -1 and (res & 0xFF) != 0xFF:
            vk = res & 0xFF
        key_label = key
    else:
        key_label = key
    if vk is None or not (mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)):
        return None
    for bit, name in ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win")):
        if mods & bit:
            labels.append(name)
    return Hotkey(mods, vk, "+".join(labels + [key_label]))


class NavKeys:
    """The arrow-key checklist as a pure state machine (fed by the hook; unit-testable without Windows).

    feed() returns (suppress, event); event is (name, is_repeat) with name in
    open | close | up | down | left | right | esc | pgup | pgdn | home | end.
    """

    REPEAT_GAP_S = 1.1  # a second key-down within this time and no key-up in between = auto-repeat
    HELD_FRESH_S = 1.2  # a held key keeps auto-repeating; an older entry means its key-up was missed

    def __init__(self) -> None:
        self.capturing = False
        self._held: Dict[int, float] = {}
        self._swallowed: Set[int] = set()

    def reset(self) -> None:
        self.capturing = False
        self._held.clear()
        self._swallowed.clear()

    def is_held(self, vk: int, t: float) -> bool:
        # Our own record, not GetAsyncKeyState: Windows doesn't mark keys we swallowed as down, so while
        # the checklist captures the arrows only the hook knows that Up is still held when Down arrives.
        last = self._held.get(vk)
        return last is not None and (t - last) < self.HELD_FRESH_S

    def feed(
        self,
        vk: int,
        is_up: bool,
        t: float,
        modifiers_down: bool,
    ) -> Tuple[bool, Optional[Tuple[str, bool]]]:
        name = NAV_NAMES.get(vk)
        if name is None:
            return False, None
        if is_up:
            self._held.pop(vk, None)
            if vk in self._swallowed:
                self._swallowed.discard(vk)
                return True, None
            return False, None
        last = self._held.get(vk)
        repeat = last is not None and (t - last) < self.REPEAT_GAP_S
        self._held[vk] = t
        if modifiers_down:
            return False, None  # Ctrl/Alt/Shift/Win + arrow belongs to the focused app
        if name in ("up", "down") and not repeat:
            other = VK_DOWN if name == "up" else VK_UP
            if self.is_held(other, t):
                self.capturing = not self.capturing
                self._swallowed.add(vk)
                return True, ("open" if self.capturing else "close", False)
        if not self.capturing:
            return False, None
        self._swallowed.add(vk)
        if name == "esc":
            if repeat:
                return True, None
            self.capturing = False
            return True, ("close", False)
        return True, (name, repeat)


HotkeyCallback = Callable[[str], None]
NavCallback = Callable[[str, bool, float], None]


class InputService:
    """Owns one thread with a Win32 message loop (RegisterHotKey + optional low-level hook) and one
    worker thread that runs the callbacks."""

    HOOK_REFRESH_MS = 120_000  # re-install the hook now and then (Windows silently drops hooks it timed out)
    _WM_APP_RECONFIG = 0x8000 + 1

    def __init__(self, on_hotkey: HotkeyCallback, on_nav: NavCallback) -> None:
        self._on_hotkey = on_hotkey
        self._on_nav = on_nav
        self.nav = NavKeys()
        self.status: Dict[str, str] = {}
        self._events: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._cfg_lock = threading.Lock()
        self._want_hotkeys: Dict[str, str] = {}
        self._want_nav = False
        self._nav_enabled = False
        self._ids: Dict[int, str] = {}
        self._fallback: Dict[int, List[Tuple[int, str]]] = {}
        self._thread: Optional[threading.Thread] = None
        self._worker: Optional[threading.Thread] = None
        self._tid = 0
        self._ready = threading.Event()
        self._hook = None
        self._hook_proc = None
        self._api = None

    # ---- public API ----

    @property
    def available(self) -> bool:
        return sys.platform == "win32"

    @property
    def capturing(self) -> bool:
        return self.nav.capturing

    def set_capture(self, on: bool) -> None:
        """The engine opened/closed the checklist itself (tray, timeout, War Thunder)."""
        self.nav.capturing = bool(on) and self._nav_enabled

    def start(self, hotkeys: Dict[str, str], nav: bool) -> None:
        if not self.available:
            logger.info("Global hotkeys are Windows-only; skipped")
            return
        if self._thread is not None and self._thread.is_alive():
            self.configure(hotkeys, nav)
            return
        with self._cfg_lock:
            self._want_hotkeys = dict(hotkeys)
            self._want_nav = bool(nav)
        self._ready.clear()
        self._worker = threading.Thread(target=self._work, name="input-worker", daemon=True)
        self._worker.start()
        self._thread = threading.Thread(target=self._run, name="input-hook", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def configure(self, hotkeys: Dict[str, str], nav: bool) -> None:
        with self._cfg_lock:
            same = self._want_hotkeys == hotkeys and self._want_nav == bool(nav)
            self._want_hotkeys = dict(hotkeys)
            self._want_nav = bool(nav)
        if same or not self._tid or self._api is None:
            return
        self._api.user32.PostThreadMessageW(self._tid, self._WM_APP_RECONFIG, 0, 0)

    def stop(self) -> None:
        if self._tid and self._api is not None:
            self._api.user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._events.put(None)
        if self._worker is not None:
            self._worker.join(timeout=2.0)
        self._thread = self._worker = None
        self._tid = 0

    # ---- worker: runs callbacks off the hook thread ----

    def _work(self) -> None:
        while True:
            ev = self._events.get()
            if ev is None:
                return
            try:
                if ev[0] == "hotkey":
                    self._on_hotkey(ev[1])
                else:
                    self._on_nav(ev[1], ev[2], ev[3])
            except Exception:  # noqa: BLE001
                logger.exception("Input callback failed: %r", ev)

    # ---- Win32 thread ----

    def _run(self) -> None:
        try:
            api = _Win32()
        except Exception:  # noqa: BLE001
            logger.exception("Win32 input API unavailable")
            self._ready.set()
            return
        self._api = api
        u = api.user32
        import ctypes
        from ctypes import wintypes

        msg = wintypes.MSG()
        u.PeekMessageW(ctypes.byref(msg), None, 0x0400, 0x0400, 0)  # create this thread's queue
        self._tid = api.kernel32.GetCurrentThreadId()
        self._apply_config()
        self._ready.set()
        timer = u.SetTimer(None, 0, self.HOOK_REFRESH_MS, None)
        try:
            while True:
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r == 0 or r == -1:
                    break
                m = msg.message
                if m == 0x0312:  # WM_HOTKEY
                    name = self._ids.get(int(msg.wParam))
                    if name:
                        self._events.put(("hotkey", name, time.monotonic()))
                elif m == self._WM_APP_RECONFIG:
                    self._apply_config()
                elif m == 0x0113 and self._hook is not None:  # WM_TIMER
                    self._uninstall_hook()
                    self._install_hook()
        finally:
            if timer:
                u.KillTimer(None, timer)
            self._unregister_all()
            self._uninstall_hook()
            self._tid = 0

    def _unregister_all(self) -> None:
        for hid in list(self._ids):
            self._api.user32.UnregisterHotKey(None, hid)
        self._ids.clear()
        self._fallback.clear()

    def _apply_config(self) -> None:
        import ctypes

        with self._cfg_lock:
            want = dict(self._want_hotkeys)
            want_nav = self._want_nav
        self._unregister_all()
        status: Dict[str, str] = {}
        active: List[str] = []
        for hid, (name, spec) in enumerate(sorted(want.items()), start=1):
            hk = parse_hotkey(spec)
            if hk is None:
                if spec:
                    status[name] = f"{spec} (not allowed: needs Ctrl, Alt or Win)"
                    logger.warning("Hotkey %s=%r ignored: needs Ctrl, Alt or Win", name, spec)
                continue
            if self._api.user32.RegisterHotKey(None, hid, hk.mods | MOD_NOREPEAT, hk.vk):
                self._ids[hid] = name
                status[name] = hk.label
                active.append(f"{hk.label}={name}")
            else:
                err = ctypes.get_last_error()
                # Another program owns the combination: watch it through the hook instead (both act on it)
                self._fallback.setdefault(hk.vk, []).append((hk.mods, name))
                status[name] = f"{hk.label} (also used by another app)"
                logger.warning("Hotkey %s for %s is registered by another app (error %s); sharing it", hk.label, name, err)
        self.status = status
        self._nav_enabled = want_nav
        if not want_nav:
            self.nav.reset()
        need_hook = want_nav or bool(self._fallback)
        if need_hook and self._hook is None:
            self._install_hook()
        elif not need_hook and self._hook is not None:
            self._uninstall_hook()
        logger.info("Hotkeys: %s%s", ", ".join(active) or "none",
                    " · mode wheel: Up+Down" if want_nav and self._hook is not None else "")

    def _install_hook(self) -> None:
        import ctypes

        api = self._api
        if self._hook_proc is None:
            self._hook_proc = api.HOOKPROC(self._proc)
        h = api.user32.SetWindowsHookExW(13, self._hook_proc, api.kernel32.GetModuleHandleW(None), 0)  # WH_KEYBOARD_LL
        if not h:
            logger.warning("Keyboard hook failed (error %s); arrow checklist unavailable", ctypes.get_last_error())
            self._hook = None
            return
        self._hook = h

    def _uninstall_hook(self) -> None:
        if self._hook is not None:
            self._api.user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    # ---- the hook procedure (keep it tiny: it runs for every key on the system) ----

    def _proc(self, n_code: int, w_param: int, l_param: int) -> int:
        api = self._api
        if n_code == 0:
            try:
                kb = api.KBDLLHOOKSTRUCT.from_address(l_param)
                if self._handle_key(int(kb.vkCode), bool(kb.flags & 0x80)):
                    return 1
            except Exception:  # noqa: BLE001
                pass
        return api.user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _handle_key(self, vk: int, is_up: bool) -> bool:
        if vk in NAV_NAMES:
            if not self._nav_enabled:
                return False
            t = time.monotonic()
            suppress, ev = self.nav.feed(vk, is_up, t, self._mods_mask() != 0)
            if ev is not None:
                self._events.put(("nav", ev[0], ev[1], t))
            return suppress
        if self._fallback and not is_up:
            hits = self._fallback.get(vk)
            if hits:
                mods = self._mods_mask()
                for need, name in hits:
                    if mods == need:
                        self._events.put(("hotkey", name, time.monotonic()))
                        return True
        return False

    def _key_down(self, vk: int) -> bool:
        return bool(self._api.user32.GetAsyncKeyState(vk) & 0x8000)

    def _mods_mask(self) -> int:
        down = self._key_down
        m = 0
        if down(VK_CONTROL):
            m |= MOD_CONTROL
        if down(VK_MENU):
            m |= MOD_ALT
        if down(VK_SHIFT):
            m |= MOD_SHIFT
        if down(VK_LWIN) or down(VK_RWIN):
            m |= MOD_WIN
        return m


class _Win32:
    """ctypes bindings with explicit 64-bit-safe signatures."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.user32 = u = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = k = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        self.HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        self.KBDLLHOOKSTRUCT = KBDLLHOOKSTRUCT
        u.SetWindowsHookExW.argtypes = (ctypes.c_int, self.HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
        u.SetWindowsHookExW.restype = wintypes.HHOOK
        u.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
        u.UnhookWindowsHookEx.restype = wintypes.BOOL
        u.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        u.CallNextHookEx.restype = LRESULT
        u.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
        u.GetMessageW.restype = wintypes.BOOL
        u.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
        u.PeekMessageW.restype = wintypes.BOOL
        u.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        u.PostThreadMessageW.restype = wintypes.BOOL
        u.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
        u.KillTimer.restype = wintypes.BOOL
        k.GetCurrentThreadId.restype = wintypes.DWORD
        k.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
        k.GetModuleHandleW.restype = wintypes.HMODULE
