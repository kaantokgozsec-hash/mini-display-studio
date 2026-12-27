"""Windows toast notifications for the planner (with Done / Skip buttons that act in-process).

Uses windows-toasts (WinRT) under the app's own AppUserModelID, so toasts show as
"Mini Display Studio" with its icon. Button clicks call back into the running app.
Everything is best-effort: if toasts are unavailable the app keeps working silently.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from typing import Callable, Optional, Sequence, Tuple

logger = logging.getLogger("mini_display.notify")

APP_AUMID = "MiniDisplayStudio.Controller.1"
APP_NAME = "Mini Display Studio"


class Notifier:
    def __init__(self, on_action: Optional[Callable[[str], None]] = None, *, min_gap_s: float = 20.0) -> None:
        self._on_action = on_action
        self._min_gap_s = min_gap_s
        self._q: "queue.Queue[Tuple[str, str, Sequence[Tuple[str, str]], Optional[str]]]" = queue.Queue(maxsize=20)
        self._keep: deque = deque(maxlen=12)  # keep toast objects alive so their callbacks survive
        self._toaster = None
        self._failed = False
        self.enabled = True
        self._thread = threading.Thread(target=self._worker, name="toast-notifier", daemon=True)
        self._thread.start()

    def _get(self):
        if self._toaster is None and not self._failed:
            try:
                from windows_toasts import InteractableWindowsToaster

                self._toaster = InteractableWindowsToaster(APP_NAME, notifierAUMID=APP_AUMID)
            except Exception as exc:  # noqa: BLE001
                self._failed = True
                logger.warning("Toast notifications unavailable: %s", exc)
        return self._toaster

    def notify(self, title: str, body: str = "", buttons: Sequence[Tuple[str, str]] = (), tag: Optional[str] = None) -> None:
        """Queue a toast. buttons: [(label, action_string)] -> on_action(action_string) when clicked."""
        if not self.enabled:
            return
        try:
            self._q.put_nowait((title, body, tuple(buttons), tag))
        except queue.Full:
            pass

    def _worker(self) -> None:
        last = 0.0
        while True:
            title, body, buttons, tag = self._q.get()
            wait = self._min_gap_s - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            toaster = self._get()
            if toaster is None:
                continue
            try:
                from windows_toasts import Toast, ToastButton

                toast = Toast([title, body] if body else [title], tag=(tag or "")[:60] or None, group="planner")
                for label, action in buttons:
                    toast.AddAction(ToastButton(label, action))
                toast.on_activated = self._activated
                toaster.show_toast(toast)
                self._keep.append(toast)
                last = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Toast failed: %s", exc)

    def _activated(self, args) -> None:
        action = getattr(args, "arguments", "") or ""
        if action and self._on_action is not None:
            try:
                self._on_action(action)
            except Exception:  # noqa: BLE001
                logger.exception("Toast action handler failed for %r", action)
