import time

import pytest
import serial

from driver.protocols import TuringRevAProtocol


class Port:
    """Records writes; the transmit queue empties `drain_s` after each write."""

    def __init__(self, drain_s=0.004):
        self.writes, self.drain_s, self.free_at = [], drain_s, 0.0

    def write(self, data):
        assert not self.out_waiting, "wrote before the previous packet had left"
        self.writes.append(bytes(data))
        self.free_at = time.perf_counter() + self.drain_s
        return len(data)

    @property
    def out_waiting(self):
        return 1 if time.perf_counter() < self.free_at else 0

    def flush(self):
        raise AssertionError("Serial.flush() rounds every wait up to 50 ms on Windows")


def test_bitmap_header_travels_alone():
    # white-screen guard: the 6-byte header must be its own finished write before any pixels
    port = Port()
    TuringRevAProtocol().display_bitmap(port, 0, 0, 4, 4, b"\x00" * 32)
    assert [len(w) for w in port.writes] == [6, 32]


def test_bitmaps_do_not_wait_50_ms():
    port, proto = Port(), TuringRevAProtocol()
    t0 = time.perf_counter()
    for _ in range(10):
        proto.display_bitmap(port, 0, 0, 4, 4, b"\x00" * 32)
    assert (time.perf_counter() - t0) / 10 < 0.045


def test_stalled_panel_gives_up(monkeypatch):
    monkeypatch.setattr(TuringRevAProtocol, "DRAIN_TIMEOUT_S", 0.05)
    with pytest.raises(serial.SerialTimeoutException):
        TuringRevAProtocol().display_bitmap(Port(drain_s=60), 0, 0, 4, 4, b"\x00" * 32)
