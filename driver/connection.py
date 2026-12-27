"""Resilient USB-serial connection engine with auto-detection, reconnect, and 4-way orientation."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Iterable, Optional

import serial
from serial.tools import list_ports

from .protocols import BaseDisplayProtocol, create_protocol, detect_protocol
from .rgb565 import (
    logical_dimensions,
    map_logical_rect_to_physical,
    normalize_rotation,
    rotate_rgb565_buffer,
)

logger = logging.getLogger(__name__)


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"


@dataclass(frozen=True)
class DetectedDevice:
    port: str
    vid: Optional[int]
    pid: Optional[int]
    serial_number: Optional[str]
    description: str
    hwid: str

    @property
    def vid_pid_str(self) -> str:
        if self.vid is not None and self.pid is not None:
            return f"{self.vid:04X}:{self.pid:04X}"
        return "N/A"


DEFAULT_USB_FILTERS: tuple[tuple[int, int], ...] = (
    (0x1A86, 0x5722),  # Turing Smart Screen 3.5" Rev A / XuanFang (WCH USB CDC)
    (0x1A86, 0x7523),  # CH340 USB-Serial variant
)

KNOWN_SERIAL_MARKERS = ("USB35INCHIPSV2", "TURMO_SCREEM", "2017-2-25")
KNOWN_DESC_MARKERS = ("USBMONITOR", "TURING", "XUANFANG", "CH340")


def find_display_port(
    usb_filters: Optional[Iterable[tuple[int, int]]] = None,
    port_override: Optional[str] = None,
) -> Optional[DetectedDevice]:
    """Auto-detect the mini display via Windows SetupAPI (`serial.tools.list_ports`).

    Avoids WMI `Win32_SerialPort` completely so paired Bluetooth COM ports can never hang detection.
    """
    ports = list(list_ports.comports())

    if port_override:
        target = port_override.upper()
        for p in ports:
            if p.device.upper() == target:
                return DetectedDevice(
                    port=p.device,
                    vid=p.vid,
                    pid=p.pid,
                    serial_number=p.serial_number,
                    description=p.description or "",
                    hwid=p.hwid or "",
                )
        return None

    filters = tuple(usb_filters) if usb_filters is not None else DEFAULT_USB_FILTERS

    # Pass 1: Exact known serial number / hardware ID markers
    for p in ports:
        sn = (p.serial_number or "").upper()
        hwid = (p.hwid or "").upper()
        if any(marker in sn or marker in hwid for marker in KNOWN_SERIAL_MARKERS):
            return DetectedDevice(
                port=p.device,
                vid=p.vid,
                pid=p.pid,
                serial_number=p.serial_number,
                description=p.description or "",
                hwid=p.hwid or "",
            )

    # Pass 2: Configured USB VID/PID match
    for p in ports:
        if p.vid is not None and p.pid is not None and (p.vid, p.pid) in filters:
            return DetectedDevice(
                port=p.device,
                vid=p.vid,
                pid=p.pid,
                serial_number=p.serial_number,
                description=p.description or "",
                hwid=p.hwid or "",
            )

    # Pass 3: Fallback description match (skip Bluetooth virtual ports)
    for p in ports:
        hwid = (p.hwid or "").upper()
        if "BTHENUM" in hwid:
            continue
        desc = (p.description or "").upper()
        if any(marker in desc for marker in KNOWN_DESC_MARKERS):
            return DetectedDevice(
                port=p.device,
                vid=p.vid,
                pid=p.pid,
                serial_number=p.serial_number,
                description=p.description or "",
                hwid=p.hwid or "",
            )

    return None


class DisplayConnection:
    """Thread-safe serial driver with automatic reconnect and 0/90/180/270-deg software rotation."""

    def __init__(
        self,
        width: int = 320,
        height: int = 480,
        protocol_name: str = "auto",
        baudrate: int = 115200,
        usb_filters: Optional[Iterable[tuple[int, int]]] = None,
        port_override: Optional[str] = None,
        brightness: int = 80,
        rotate_180: bool = False,
        rotation: Optional[int] = None,
        reconnect_interval_s: float = 1.0,
        on_connected: Optional[Callable[[DetectedDevice, BaseDisplayProtocol], None]] = None,
        on_disconnected: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.width = width
        self.height = height
        self.protocol_name = protocol_name
        self.baudrate = baudrate
        self.usb_filters = tuple(usb_filters) if usb_filters is not None else DEFAULT_USB_FILTERS
        self.port_override = port_override
        self._brightness = max(0, min(100, int(brightness)))
        self._rotation = normalize_rotation(
            rotation if rotation is not None else (180 if rotate_180 else 0)
        )
        self.reconnect_interval_s = max(0.25, float(reconnect_interval_s))
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected

        self._lock = threading.RLock()
        self._ser: Optional[serial.Serial] = None
        self._protocol: Optional[BaseDisplayProtocol] = None
        self._device: Optional[DetectedDevice] = None
        self._state: ConnectionState = ConnectionState.DISCONNECTED
        self._last_attempt_ts: float = 0.0
        self._consecutive_failures: int = 0
        self._last_error: str = ""
        self.bytes_sent_total: int = 0
        self.last_tx_kbps: float = 0.0
        self._timer_1ms_active: bool = False

    def _set_high_res_timer(self, enable: bool) -> None:
        if sys.platform != "win32":
            return
        try:
            winmm = ctypes.WinDLL("winmm")
            if enable and not self._timer_1ms_active:
                winmm.timeBeginPeriod(1)
                self._timer_1ms_active = True
            elif not enable and self._timer_1ms_active:
                winmm.timeEndPeriod(1)
                self._timer_1ms_active = False
        except Exception:  # noqa: BLE001
            pass

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def is_connected(self) -> bool:
        return self._state == ConnectionState.CONNECTED and self._ser is not None and self._ser.is_open

    @property
    def device(self) -> Optional[DetectedDevice]:
        return self._device

    @property
    def protocol(self) -> Optional[BaseDisplayProtocol]:
        return self._protocol

    @property
    def rotation(self) -> int:
        return self._rotation

    @rotation.setter
    def rotation(self, value: int) -> None:
        with self._lock:
            self._rotation = normalize_rotation(value)

    @property
    def logical_width(self) -> int:
        return logical_dimensions(self.width, self.height, self._rotation)[0]

    @property
    def logical_height(self) -> int:
        return logical_dimensions(self.width, self.height, self._rotation)[1]

    @property
    def rotate_180(self) -> bool:
        return self._rotation == 180

    @rotate_180.setter
    def rotate_180(self, value: bool) -> None:
        with self._lock:
            self._rotation = 180 if value else 0

    @property
    def brightness(self) -> int:
        return self._brightness

    @property
    def last_error(self) -> str:
        return self._last_error

    def set_protocol_name(self, protocol_name: str) -> None:
        with self._lock:
            if protocol_name != self.protocol_name:
                self.protocol_name = protocol_name
                if self.is_connected:
                    self.disconnect(reason="protocol_changed")

    def connect(self) -> bool:
        """Attempt a single auto-detect and connection cycle."""
        with self._lock:
            if self.is_connected:
                return True

            self._state = ConnectionState.CONNECTING
            dev = find_display_port(
                usb_filters=self.usb_filters,
                port_override=self.port_override,
            )
            if dev is None:
                self._state = ConnectionState.DISCONNECTED
                self._last_error = "No compatible display found"
                return False

            try:
                ser = serial.Serial(
                    port=dev.port,
                    baudrate=57600 if self.baudrate == 115200 else self.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=0.5,
                    # Init commands are tiny: fail fast if the panel MCU is wedged instead of
                    # blocking the render loop for 2s per attempt. Raised to STREAM_WRITE_TIMEOUT_S after init.
                    write_timeout=self.INIT_WRITE_TIMEOUT_S,
                    rtscts=False,
                    dsrdtr=False,
                )
                ser.dtr = True
                ser.rts = True
                try:
                    ser.set_buffer_size(rx_size=65536, tx_size=524288)
                except Exception:  # noqa: BLE001
                    pass
                self._set_high_res_timer(True)
                time.sleep(0.015)
            except (serial.SerialException, OSError) as exc:
                self._state = ConnectionState.DISCONNECTED
                self._last_error = str(exc)
                self._consecutive_failures += 1
                logger.warning("Failed to open %s (%s): %s", dev.port, dev.vid_pid_str, exc)
                return False

            try:
                if self.protocol_name.strip().lower() == "auto":
                    proto = detect_protocol(
                        ser,
                        serial_number=dev.serial_number,
                        description=dev.description,
                        width=self.width,
                        height=self.height,
                    )
                else:
                    proto = create_protocol(
                        self.protocol_name,
                        width=self.width,
                        height=self.height,
                    )

                proto.initialize(ser, brightness=self._brightness)
                ser.write_timeout = self.STREAM_WRITE_TIMEOUT_S
                self._consecutive_failures = 0
                self._ser = ser
                self._protocol = proto
                self._device = dev
                self._state = ConnectionState.CONNECTED
                self._last_error = ""
                logger.info(
                    "Connected to %s (VID:PID=%s, SN=%s, protocol=%s)",
                    dev.port,
                    dev.vid_pid_str,
                    dev.serial_number,
                    proto.name,
                )
            except (serial.SerialException, OSError) as exc:
                self._abort_and_close(ser)
                self._set_high_res_timer(False)
                self._state = ConnectionState.DISCONNECTED
                self._last_error = str(exc)
                self._consecutive_failures += 1
                logger.warning(
                    "Display init failed on %s: %s (attempt %d, next retry in %.1fs)",
                    dev.port,
                    exc,
                    self._consecutive_failures,
                    self._retry_interval_s(),
                )
                return False

        if self._on_connected is not None and self._device is not None and self._protocol is not None:
            self._on_connected(self._device, self._protocol)
        return True

    INIT_WRITE_TIMEOUT_S = 0.5
    STREAM_WRITE_TIMEOUT_S = 2.0
    MAX_RETRY_INTERVAL_S = 8.0

    def _retry_interval_s(self) -> float:
        """Exponential backoff while a wedged panel keeps rejecting init (1s, 2s, 4s, 8s cap)."""
        if self._consecutive_failures <= 1:
            return self.reconnect_interval_s
        return min(
            self.MAX_RETRY_INTERVAL_S,
            self.reconnect_interval_s * (2 ** (self._consecutive_failures - 1)),
        )

    @staticmethod
    def _abort_and_close(ser: Optional[serial.Serial]) -> None:
        """Drop any queued TX bytes before closing so a stalled write can't keep the driver busy."""
        if ser is None:
            return
        for fn in ("cancel_write", "reset_output_buffer"):
            try:
                getattr(ser, fn)()
            except Exception:  # noqa: BLE001
                pass
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass

    def ensure_connected(self) -> bool:
        """Low-CPU connection state machine tick with exponential backoff on repeated failures."""
        if self.is_connected:
            return True
        now = time.monotonic()
        if now - self._last_attempt_ts < self._retry_interval_s():
            return False
        self._last_attempt_ts = now
        return self.connect()

    def _handle_io_error(self, exc: Exception) -> None:
        reason = str(exc)
        logger.warning("Serial I/O error (unplug/reset detected): %s", reason)
        self.disconnect(reason=reason)

    def disconnect(self, *, turn_off: bool = False, reason: str = "manual") -> None:
        """Cleanly close the serial port and enter DISCONNECTED state."""
        was_connected = False
        with self._lock:
            was_connected = self._state == ConnectionState.CONNECTED
            if self._ser is not None:
                if turn_off and self._protocol is not None and self._ser.is_open:
                    try:
                        self._protocol.screen_off(self._ser)
                    except Exception:  # noqa: BLE001
                        pass
                if reason in ("manual", "shutdown", "protocol_changed"):
                    try:
                        self._ser.close()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    # I/O error path: abort the stalled write first
                    self._abort_and_close(self._ser)
            self._ser = None
            self._state = ConnectionState.DISCONNECTED
            self._set_high_res_timer(False)
            self._last_attempt_ts = time.monotonic()
            if reason != "manual":
                self._last_error = reason

        if was_connected and self._on_disconnected is not None:
            self._on_disconnected(reason)

    def set_brightness(self, percent: int) -> bool:
        pct = max(0, min(100, int(percent)))
        io_exc: Optional[Exception] = None
        with self._lock:
            self._brightness = pct
            if not self.is_connected or self._protocol is None or self._ser is None:
                return False
            try:
                if pct == 0:
                    self._protocol.screen_off(self._ser)
                else:
                    self._protocol.screen_on(self._ser)
                    self._protocol.set_brightness(self._ser, pct)
                return True
            except (serial.SerialException, OSError) as exc:
                io_exc = exc
        if io_exc is not None:
            self._handle_io_error(io_exc)
        return False

    def clear(self) -> bool:
        io_exc: Optional[Exception] = None
        with self._lock:
            if not self.is_connected or self._protocol is None or self._ser is None:
                return False
            try:
                self._protocol.clear(self._ser)
                return True
            except (serial.SerialException, OSError) as exc:
                io_exc = exc
        if io_exc is not None:
            self._handle_io_error(io_exc)
        return False

    def send_bitmap(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb565_bytes: bytes,
        *,
        already_rotated: bool = False,
        rotation_override: Optional[int] = None,
    ) -> bool:
        """Transmit a partial RGB565 region, mapping logical coords to physical 0/90/180/270."""
        io_exc: Optional[Exception] = None
        with self._lock:
            if not self.is_connected or self._protocol is None or self._ser is None:
                return False

            rot = self._rotation if rotation_override is None else normalize_rotation(rotation_override)
            px, py, pw, ph = map_logical_rect_to_physical(
                x, y, w, h, self.width, self.height, rot
            )
            payload = rgb565_bytes
            if rot != 0 and not already_rotated:
                payload = rotate_rgb565_buffer(rgb565_bytes, w, h, rot)

            t0 = time.perf_counter()
            try:
                self._protocol.display_bitmap(self._ser, px, py, pw, ph, payload)
                dt = max(1e-5, time.perf_counter() - t0)
                nbytes = len(payload)
                self.bytes_sent_total += nbytes
                self.last_tx_kbps = (nbytes / 1024.0) / dt
                return True
            except (serial.SerialException, OSError) as exc:
                io_exc = exc
        if io_exc is not None:
            self._handle_io_error(io_exc)
        return False

    def supports_hw_fill_rect(self) -> bool:
        return self._protocol is not None and self._protocol.supports_hw_fill_rect()

    def fill_rect(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb: tuple[int, int, int],
        *,
        rotation_override: Optional[int] = None,
    ) -> bool:
        """Hardware 12-byte solid rectangle fill with automatic 0/90/180/270 coordinate mapping."""
        io_exc: Optional[Exception] = None
        with self._lock:
            if not self.is_connected or self._protocol is None or self._ser is None:
                return False
            rot = self._rotation if rotation_override is None else normalize_rotation(rotation_override)
            px, py, pw, ph = map_logical_rect_to_physical(
                x, y, w, h, self.width, self.height, rot
            )
            try:
                self._protocol.fill_rect(self._ser, px, py, pw, ph, rgb[0], rgb[1], rgb[2])
                self.bytes_sent_total += 12
                return True
            except (serial.SerialException, OSError) as exc:
                io_exc = exc
        if io_exc is not None:
            self._handle_io_error(io_exc)
        return False
