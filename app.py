"""Mini Display Studio — Launch the custom desktop UI + Windows System Tray controller."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import signal
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent
APP_USER_MODEL_ID = "MiniDisplayStudio.Controller.1"


def _prepare_runtime_environment() -> None:
    """Normalize CWD, sys.path, and stdio when launched by Windows boot / pythonw.exe."""
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        os.chdir(PROJECT_ROOT)
    except OSError:
        pass
    # Under pythonw.exe (no console), stdout/stderr are None; guard libraries against AttributeError
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _configure_logging(debug: bool = False) -> None:
    level = logging.DEBUG if debug else logging.INFO
    log_dir = PROJECT_ROOT / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "studio.log"

    handlers: List[logging.Handler] = []
    try:
        fh = RotatingFileHandler(log_file, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        handlers.append(fh)
    except OSError:
        pass

    # Only attach console handler when a real console stream is present
    if sys.stderr is not None and getattr(sys.stderr, "name", "") != os.devnull:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
        handlers.append(sh)

    logging.basicConfig(level=level, handlers=handlers or None, force=True)


def _set_windows_app_id() -> None:
    """Give Mini Display Studio its own Windows taskbar identity (never collides with other Python apps)."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001
        pass


def load_config(path: Path) -> Dict[str, Any]:
    """Load legacy config.yaml (used by test_connection.py and CLI overrides)."""
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _parse_usb_filters(raw_filters: Any) -> Optional[List[Tuple[int, int]]]:
    if not raw_filters:
        return None
    parsed: List[Tuple[int, int]] = []
    for item in raw_filters:
        if isinstance(item, dict) and "vid" in item and "pid" in item:
            vid = int(item["vid"], 0) if isinstance(item["vid"], str) else int(item["vid"])
            pid = int(item["pid"], 0) if isinstance(item["pid"], str) else int(item["pid"])
            parsed.append((vid, pid))
    return parsed or None


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mini Display Studio — Custom UI & Playlist Engine for 3.5\" USB-Serial IPS Displays"
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start silently minimized to the Windows System Tray (used by Auto-Launch)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run the playlist engine without opening the Studio window (console + tray)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    _prepare_runtime_environment()
    _set_windows_app_id()
    args = parse_args(argv)
    _configure_logging(debug=args.debug)
    logger = logging.getLogger("mini_display.app")

    from core.single_instance import SingleInstanceGuard

    guard = SingleInstanceGuard()
    if not guard.acquire(signal_existing_if_running=not args.minimized):
        logger.info(
            "Another Mini Display Studio instance is already running (minimized=%s); exiting cleanly.",
            args.minimized,
        )
        return 0

    engine = None
    try:
        t0 = time.perf_counter()
        from core.storage import StudioStorage

        storage = StudioStorage(PROJECT_ROOT)

        from core.playlist_engine import PlaylistEngine

        # The display engine + tray start immediately; the Studio window (customtkinter, galleries,
        # War Thunder tools) stays dormant until it is opened from the tray or a second launch.
        show_evt = threading.Event()
        exit_evt = threading.Event()
        engine = PlaylistEngine(storage, on_open_ui=show_evt.set, on_exit_app=exit_evt.set)
        engine.start(enable_tray=True)
        guard.start_wake_listener(show_evt.set)
        logger.info("Engine ready in %.2fs (UI dormant until opened)", time.perf_counter() - t0)

        if args.headless:
            signal.signal(signal.SIGINT, lambda _s, _f: exit_evt.set())

        if not args.minimized and not args.headless:
            show_evt.set()

        while not exit_evt.is_set():
            if not show_evt.wait(timeout=0.5):
                if not engine.is_alive():
                    logger.warning("Render loop stopped unexpectedly; restarting it")
                    engine.restart_render_loop()
                continue
            show_evt.clear()
            if exit_evt.is_set() or args.headless:
                continue
            t1 = time.perf_counter()
            from ui.studio_window import MiniDisplayStudioApp

            app = MiniDisplayStudioApp(
                storage=storage,
                app_script_path=Path(__file__).resolve(),
                start_minimized=False,
                engine=engine,
                show_event=show_evt,
                exit_event=exit_evt,
            )
            logger.info("Studio window opened in %.2fs", time.perf_counter() - t1)
            app.mainloop()  # returns on Exit; closing the window only hides it
            break
        return 0
    except Exception:
        logger.exception("Unhandled fatal error in Mini Display Studio")
        return 1
    finally:
        if engine is not None:
            try:
                engine.stop()
            except Exception:  # noqa: BLE001
                pass
        guard.release()


if __name__ == "__main__":
    sys.exit(main())
