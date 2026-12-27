"""Shared fixtures. Nothing here opens a COM port, hooks the keyboard or reads the real data/ folder."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class FakePanel:
    """A stand-in for DisplayConnection that keeps what a real panel would show (RGB565, portrait)."""

    width, height = 320, 480
    logical_width, logical_height = 320, 480

    def __init__(self):
        self.rotation = 0
        self.is_connected = True
        self.protocol = None
        self.device = None
        self.brightness = 80
        self.last_tx_kbps = 0.0
        self.screen = np.zeros((480, 320), dtype="<u2")
        self.bitmaps = self.fills = self.bytes = 0

    def supports_hw_fill_rect(self):
        return True

    def send_bitmap(self, x, y, w, h, payload, **_kw):
        self.screen[y : y + h, x : x + w] = np.frombuffer(bytes(payload), dtype="<u2").reshape(h, w)
        self.bitmaps += 1
        self.bytes += len(payload)
        return True

    def fill_rect(self, x, y, w, h, rgb, **_kw):
        r, g, b = rgb
        self.screen[y : y + h, x : x + w] = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        self.fills += 1
        return True

    def ensure_connected(self):
        return True

    def set_brightness(self, *_a):
        return True

    def disconnect(self, **_kw):
        pass


def to565(img):
    a = np.asarray(img.convert("RGB")).astype(np.uint16)
    return ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)


@pytest.fixture
def panel():
    return FakePanel()


@pytest.fixture
def engine(tmp_path, monkeypatch):
    import driver.connection as dc
    from core import claude_watcher, token_usage
    from core.hotkeys import InputService

    monkeypatch.setattr(dc, "find_display_port", lambda **_kw: None)
    for cls in (token_usage.TokenLedger, token_usage.CodexLedger, token_usage.AntigravityLedger):
        monkeypatch.setattr(cls, "default_root", staticmethod(lambda: tmp_path / "no-transcripts"))
    monkeypatch.setattr(claude_watcher, "default_claude_dir", lambda: tmp_path / "no-claude")
    monkeypatch.setattr(InputService, "start", lambda self, hotkeys, nav: None)
    monkeypatch.setattr(InputService, "configure", lambda self, hotkeys, nav: None)
    from core.playlist_engine import PlaylistEngine
    from core.storage import StudioStorage

    (tmp_path / "assets").mkdir()
    (tmp_path / "data").mkdir()
    eng = PlaylistEngine(StudioStorage(tmp_path))
    eng.notifier.notify = lambda *a, **k: None
    eng.planner.prayers._last_attempt = 1e18  # no network
    eng.storage.settings.claude_auto_takeover = False
    eng.storage.settings.antigravity_auto_takeover = False
    fake = FakePanel()
    eng.connection = fake
    eng.renderer.connection = fake
    eng.start(enable_tray=False)
    yield eng, fake
    eng.stop()
