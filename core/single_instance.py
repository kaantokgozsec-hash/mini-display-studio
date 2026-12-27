"""Windows single-instance mutex + wake-existing-window event (prevents COM7 conflicts)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import sys
import threading
from typing import Callable, Optional

logger = logging.getLogger("mini_display.instance")

MUTEX_NAME = "Local\\MiniDisplayStudio_SingleInstance_v1"
WAKE_EVENT_NAME = "Local\\MiniDisplayStudio_ShowUI_v1"

ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000


def _get_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    k32.CreateMutexW.restype = wt.HANDLE
    k32.CreateEventW.argtypes = [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    k32.CreateEventW.restype = wt.HANDLE
    k32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    k32.OpenEventW.restype = wt.HANDLE
    k32.SetEvent.argtypes = [wt.HANDLE]
    k32.SetEvent.restype = wt.BOOL
    k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    k32.WaitForSingleObject.restype = wt.DWORD
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    return k32


class SingleInstanceGuard:
    """Ensures only one Mini Display Studio process runs and holds COM7 at a time."""

    def __init__(self) -> None:
        self._mutex_handle: Optional[int] = None
        self._event_handle: Optional[int] = None
        self._stop_event = threading.Event()
        self._listener_thread: Optional[threading.Thread] = None
        self.is_primary: bool = True

    def acquire(self, *, signal_existing_if_running: bool = True) -> bool:
        """Try to claim the single-instance lock.

        Returns True if this process is the primary instance, False if another instance is active.
        """
        if sys.platform != "win32":
            self.is_primary = True
            return True

        k32 = _get_kernel32()
        handle = k32.CreateMutexW(None, False, MUTEX_NAME)
        last_err = ctypes.get_last_error()
        if not handle:
            logger.warning("CreateMutexW failed (err=%s); continuing", last_err)
            self.is_primary = True
            return True

        if last_err == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            self.is_primary = False
            if signal_existing_if_running:
                self._signal_existing_ui(k32)
            return False

        self._mutex_handle = int(handle)
        ev = k32.CreateEventW(None, False, False, WAKE_EVENT_NAME)
        self._event_handle = int(ev) if ev else None
        self.is_primary = True
        return True

    @staticmethod
    def _signal_existing_ui(k32) -> None:
        try:
            ev = k32.OpenEventW(EVENT_MODIFY_STATE, False, WAKE_EVENT_NAME)
            if ev:
                ok = k32.SetEvent(ev)
                k32.CloseHandle(ev)
                logger.info("Signaled existing Studio instance to show window (ok=%s)", bool(ok))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not signal existing instance: %s", exc)

    def start_wake_listener(self, on_wake: Callable[[], None]) -> None:
        """Listen for a second launch signaling us to show & focus the Studio window."""
        if sys.platform != "win32" or not self._event_handle:
            return
        if self._listener_thread is not None and self._listener_thread.is_alive():
            return

        self._stop_event.clear()

        def _loop() -> None:
            k32 = _get_kernel32()
            while not self._stop_event.is_set() and self._event_handle:
                res = k32.WaitForSingleObject(self._event_handle, 300)
                if res == WAIT_OBJECT_0 and not self._stop_event.is_set():
                    logger.info("Wake signal received — restoring Studio window")
                    try:
                        on_wake()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Wake callback failed: %s", exc)

        self._listener_thread = threading.Thread(
            target=_loop,
            name="studio-single-instance-wake",
            daemon=True,
        )
        self._listener_thread.start()

    def release(self) -> None:
        self._stop_event.set()
        if sys.platform != "win32":
            return
        k32 = _get_kernel32()
        if self._event_handle:
            try:
                k32.SetEvent(self._event_handle)
            except Exception:  # noqa: BLE001
                pass
        if self._listener_thread is not None and self._listener_thread.is_alive():
            self._listener_thread.join(timeout=1.0)
        if self._event_handle:
            try:
                k32.CloseHandle(self._event_handle)
            except Exception:  # noqa: BLE001
                pass
            self._event_handle = None
        if self._mutex_handle:
            try:
                k32.CloseHandle(self._mutex_handle)
            except Exception:  # noqa: BLE001
                pass
            self._mutex_handle = None
