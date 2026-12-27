"""Wire protocols for Turing Smart Screen (Rev A/B/C) and XuanFang 3.5" IPS displays."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Optional

import serial

logger = logging.getLogger(__name__)


class BaseDisplayProtocol(ABC):
    """Abstract wire protocol for USB-serial secondary IPS displays."""

    name: str = "base"
    little_endian_rgb565: bool = True
    chunk_size: int = 65536

    def __init__(self, width: int = 320, height: int = 480) -> None:
        self.width = width
        self.height = height

    def _write_bytes(self, ser: serial.Serial, payload: bytes) -> None:
        """Write bytes in clean chunks to prevent USB-CDC buffer stalls."""
        view = memoryview(payload)
        total = len(view)
        offset = 0
        while offset < total:
            end = min(offset + self.chunk_size, total)
            written = ser.write(view[offset:end])
            if not written:
                raise serial.SerialTimeoutException("Serial write returned 0 bytes")
            offset += written

    DRAIN_STEP_S = 0.001
    DRAIN_TIMEOUT_S = 2.0

    def _drain(self, ser: serial.Serial) -> None:
        """Wait until the queued bytes have left for the panel, like Serial.flush() but checked every 1 ms.

        pyserial's Windows flush() never gives up if the panel stalls; this raises after DRAIN_TIMEOUT_S.
        It is not a speed-up: measured on a Rev A panel, both take the same time (writes normally return
        with the queue already empty)."""
        deadline = time.perf_counter() + self.DRAIN_TIMEOUT_S
        while ser.out_waiting:
            if time.perf_counter() > deadline:
                raise serial.SerialTimeoutException("Write timeout")
            time.sleep(self.DRAIN_STEP_S)

    @abstractmethod
    def initialize(self, ser: serial.Serial, brightness: int = 80) -> None:
        """Initialize display orientation, wake screen, and set brightness."""

    @abstractmethod
    def set_brightness(self, ser: serial.Serial, percent: int) -> None:
        """Set display backlight brightness (0-100)."""

    @abstractmethod
    def screen_on(self, ser: serial.Serial) -> None:
        """Turn display backlight on."""

    @abstractmethod
    def screen_off(self, ser: serial.Serial) -> None:
        """Turn display backlight off."""

    @abstractmethod
    def clear(self, ser: serial.Serial) -> None:
        """Clear display to black."""

    @abstractmethod
    def display_bitmap(
        self,
        ser: serial.Serial,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb565_bytes: bytes,
    ) -> None:
        """Transmit a partial or full RGB565 bitmap at (x, y, w, h)."""

    def supports_hw_fill_rect(self) -> bool:
        return False

    def fill_rect(
        self,
        ser: serial.Serial,
        x: int,
        y: int,
        w: int,
        h: int,
        r: int,
        g: int,
        b: int,
    ) -> None:
        """Fill rectangle with a solid RGB color (fallback uses display_bitmap)."""
        if w <= 0 or h <= 0:
            return
        c565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        px = c565.to_bytes(2, "little" if self.little_endian_rgb565 else "big")
        self.display_bitmap(ser, x, y, w, h, px * (w * h))


class TuringRevAProtocol(BaseDisplayProtocol):
    """Turing Smart Screen 3.5" Rev A protocol (USB35INCHIPSV2, VID 1A86:PID 5722).

    Matches TURMO.exe PanelDriver wire timing:
    - 0x45 x 6 HELLO handshake
    - 16-byte mirror (122) & orientation (121) setup + LCD_29 (0x29) display-on
    - 6-byte DISPLAY_BITMAP (197) header + 15ms settle BEFORE pixel payload + 15ms settle AFTER
    """

    name = "turing_a"
    little_endian_rgb565 = True

    CMD_LCD_OFF = 0x28  # 40
    CMD_LCD_ON = 0x29   # 41
    CMD_RESET = 101
    CMD_CLEAR = 102
    CMD_TO_BLACK = 103
    CMD_SCREEN_OFF = 108
    CMD_SCREEN_ON = 109
    CMD_SET_BRIGHTNESS = 110
    CMD_SET_ORIENTATION = 121
    CMD_SET_MIRROR = 122
    CMD_FILL_RECT = 0x88  # 136 — 12-byte hardware solid rectangle fill!
    CMD_DISPLAY_BITMAP = 197

    CMD_DELAY_S = 0.015
    BITMAP_HEADER_GAP_S = 0.002
    BITMAP_TAIL_GAP_S = 0.0
    FILL_RECT_GAP_S = 0.0015

    @staticmethod
    def _build_cmd(cmd: int, x: int = 0, y: int = 0, ex: int = 0, ey: int = 0) -> bytes:
        buf = bytearray(6)
        buf[0] = (x >> 2) & 0xFF
        buf[1] = (((x & 3) << 6) + (y >> 4)) & 0xFF
        buf[2] = (((y & 15) << 4) + (ex >> 6)) & 0xFF
        buf[3] = (((ex & 63) << 2) + (ey >> 8)) & 0xFF
        buf[4] = ey & 0xFF
        buf[5] = cmd & 0xFF
        return bytes(buf)

    def _send_cmd(
        self,
        ser: serial.Serial,
        cmd: int,
        x: int = 0,
        y: int = 0,
        ex: int = 0,
        ey: int = 0,
        extra_buf: Optional[bytearray] = None,
        delay_s: float = CMD_DELAY_S,
    ) -> None:
        header = self._build_cmd(cmd, x, y, ex, ey)
        if extra_buf is not None:
            extra_buf[0:6] = header
            payload = bytes(extra_buf)
        else:
            payload = header
        self._write_bytes(ser, payload)
        self._drain(ser)
        if delay_s > 0:
            time.sleep(delay_s)

    def _send_hello(self, ser: serial.Serial) -> bytes:
        """Send 6x 0x45 ('EEEEEE') handshake matching TURMO.exe ismydev()."""
        time.sleep(0.10)
        self._write_bytes(ser, b"\x45\x45\x45\x45\x45\x45")
        self._drain(ser)
        time.sleep(0.10)
        old_timeout = ser.timeout
        try:
            ser.timeout = 0.20
            reply = ser.read(6)
            if reply:
                logger.info("Turing Rev A HELLO reply: %s", reply.hex())
            return reply
        finally:
            ser.timeout = old_timeout

    def _set_mirror_off(self, ser: serial.Serial) -> None:
        buf = bytearray(16)
        buf[6] = 0
        self._send_cmd(ser, self.CMD_SET_MIRROR, extra_buf=buf)

    def _set_portrait_hardware(self, ser: serial.Serial) -> None:
        # 16-byte Rev A orientation command (Portrait = 0 -> code 100)
        buf = bytearray(16)
        buf[6] = 100  # Portrait (0 + 100); 0/90/180/270 rotation is handled in software
        buf[7] = (self.width >> 8) & 0xFF
        buf[8] = self.width & 0xFF
        buf[9] = (self.height >> 8) & 0xFF
        buf[10] = self.height & 0xFF
        self._send_cmd(ser, self.CMD_SET_ORIENTATION, extra_buf=buf)

    def initialize(self, ser: serial.Serial, brightness: int = 80) -> None:
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        self._send_hello(ser)
        self.screen_on(ser)
        self._set_mirror_off(ser)
        self._set_portrait_hardware(ser)
        self.set_brightness(ser, brightness)
        # Ensure ST7796 panel output is enabled (LCD_29)
        self._send_cmd(ser, self.CMD_LCD_ON, delay_s=0.025)

    def set_brightness(self, ser: serial.Serial, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        # Rev A brightness is inverted: 0 = max brightness, 255 = darkest
        level = int(round((100 - pct) * 255 / 100))
        self._send_cmd(ser, self.CMD_SET_BRIGHTNESS, x=level)

    def screen_on(self, ser: serial.Serial) -> None:
        self._send_cmd(ser, self.CMD_SCREEN_ON)

    def screen_off(self, ser: serial.Serial) -> None:
        self._send_cmd(ser, self.CMD_SCREEN_OFF)

    def clear(self, ser: serial.Serial) -> None:
        self._send_cmd(ser, self.CMD_CLEAR)

    def display_bitmap(
        self,
        ser: serial.Serial,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb565_bytes: bytes,
    ) -> None:
        if w <= 0 or h <= 0:
            return
        ex = x + w - 1
        ey = y + h - 1
        # Send 6-byte CMD_DISPLAY_BITMAP header in its own flushed USB packet with
        # a minimal 2ms gap (and 0ms tail gap, matching TURMO ShaerdRenderBitmap).
        self._send_cmd(
            ser,
            self.CMD_DISPLAY_BITMAP,
            x,
            y,
            ex,
            ey,
            delay_s=self.BITMAP_HEADER_GAP_S,
        )
        self._write_bytes(ser, rgb565_bytes)
        self._drain(ser)
        if self.BITMAP_TAIL_GAP_S > 0:
            time.sleep(self.BITMAP_TAIL_GAP_S)

    def supports_hw_fill_rect(self) -> bool:
        return True

    def fill_rect(
        self,
        ser: serial.Serial,
        x: int,
        y: int,
        w: int,
        h: int,
        r: int,
        g: int,
        b: int,
    ) -> None:
        """12-byte hardware solid-color rectangle fill (TURMO RectangleSendCMD / CMD 0x88)."""
        if w <= 0 or h <= 0:
            return
        ex = x + w - 1
        ey = y + h - 1
        color565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        ecc = (((color565 >> 2) + 2) & 0x0F) | (((ey >> 3) + 3) & 0xF0)
        pkt = bytes(
            (
                (x >> 8) & 0xFF,
                x & 0xFF,
                (y >> 8) & 0xFF,
                y & 0xFF,
                (ex >> 8) & 0xFF,
                ex & 0xFF,
                (ey >> 8) & 0xFF,
                ey & 0xFF,
                (color565 >> 8) & 0xFF,
                color565 & 0xFF,
                ecc & 0xFF,
                self.CMD_FILL_RECT,
            )
        )
        self._write_bytes(ser, pkt)
        self._drain(ser)
        if self.FILL_RECT_GAP_S > 0:
            time.sleep(self.FILL_RECT_GAP_S)


class _TenByteProtocolBase(BaseDisplayProtocol):
    """Shared 10-byte command framing used by Turing Rev B/C and XuanFang."""

    little_endian_rgb565 = True

    CMD_HELLO = 0xC1
    CMD_SCREEN_OFF = 0xC3
    CMD_SCREEN_ON = 0xC4
    CMD_DISPLAY_BITMAP = 0xC5
    CMD_SET_ORIENTATION = 0xCB
    CMD_SET_BRIGHTNESS = 0xCE

    @staticmethod
    def _build_10(cmd: int, *args: int) -> bytes:
        buf = bytearray(10)
        buf[0] = cmd & 0xFF
        for idx, val in enumerate(args[:8], start=1):
            buf[idx] = val & 0xFF
        buf[9] = cmd & 0xFF
        return bytes(buf)

    def send_hello(self, ser: serial.Serial) -> bytes:
        hello = bytes([0xC1, 0xEF, 0x69, 0xEF, 0x69, 0xEF, 0x69, 0xEF, 0x69, 0xC1])
        ser.reset_input_buffer()
        self._write_bytes(ser, hello)
        old_timeout = ser.timeout
        try:
            ser.timeout = 0.25
            return ser.read(10)
        finally:
            ser.timeout = old_timeout

    def initialize(self, ser: serial.Serial, brightness: int = 80) -> None:
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        self.send_hello(ser)
        self.screen_on(ser)
        time.sleep(0.02)
        # Portrait orientation (0)
        self._write_bytes(ser, self._build_10(self.CMD_SET_ORIENTATION, 0))
        time.sleep(0.02)
        self.set_brightness(ser, brightness)

    def set_brightness(self, ser: serial.Serial, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        level = int(round(pct * 255 / 100))
        self._write_bytes(ser, self._build_10(self.CMD_SET_BRIGHTNESS, level))

    def screen_on(self, ser: serial.Serial) -> None:
        self._write_bytes(ser, self._build_10(self.CMD_SCREEN_ON))

    def screen_off(self, ser: serial.Serial) -> None:
        self._write_bytes(ser, self._build_10(self.CMD_SCREEN_OFF))

    def clear(self, ser: serial.Serial) -> None:
        black = bytes(self.width * self.height * 2)
        self.display_bitmap(ser, 0, 0, self.width, self.height, black)

    def display_bitmap(
        self,
        ser: serial.Serial,
        x: int,
        y: int,
        w: int,
        h: int,
        rgb565_bytes: bytes,
    ) -> None:
        if w <= 0 or h <= 0:
            return
        ex = x + w - 1
        ey = y + h - 1
        header = self._build_10(
            self.CMD_DISPLAY_BITMAP,
            (x >> 8) & 0xFF,
            x & 0xFF,
            (y >> 8) & 0xFF,
            y & 0xFF,
            (ex >> 8) & 0xFF,
            ex & 0xFF,
            (ey >> 8) & 0xFF,
            ey & 0xFF,
        )
        self._write_bytes(ser, header + rgb565_bytes)


class TuringRevBProtocol(_TenByteProtocolBase):
    """Turing Smart Screen 3.5" Rev B protocol."""

    name = "turing_b"


class TuringRevCProtocol(_TenByteProtocolBase):
    """Turing Smart Screen Rev C protocol."""

    name = "turing_c"


class XuanFangProtocol(_TenByteProtocolBase):
    """XuanFang 3.5" Rev B (serial 2017-2-25) protocol."""

    name = "xuanfang"


_PROTOCOL_MAP = {
    "turing_a": TuringRevAProtocol,
    "turing_b": TuringRevBProtocol,
    "turing_c": TuringRevCProtocol,
    "xuanfang": XuanFangProtocol,
}


def create_protocol(name: str, width: int = 320, height: int = 480) -> BaseDisplayProtocol:
    """Instantiate a protocol implementation by config name."""
    key = name.strip().lower()
    if key not in _PROTOCOL_MAP:
        raise ValueError(
            f"Unknown protocol '{name}'. Expected one of: auto, {', '.join(_PROTOCOL_MAP)}"
        )
    return _PROTOCOL_MAP[key](width=width, height=height)


def detect_protocol(
    ser: serial.Serial,
    serial_number: Optional[str] = None,
    description: Optional[str] = None,
    width: int = 320,
    height: int = 480,
) -> BaseDisplayProtocol:
    """Auto-detect the matching wire protocol from USB descriptors and optional HELLO probe."""
    sn = (serial_number or "").upper()
    desc = (description or "").upper()

    if "USB35INCHIPSV2" in sn or "TURMO_SCREEM" in sn:
        logger.info("Auto-detected Turing Rev A via serial descriptor (%s)", serial_number)
        return TuringRevAProtocol(width=width, height=height)

    if "2017-2-25" in sn or "XUANFANG" in desc:
        logger.info("Auto-detected XuanFang Rev B via serial descriptor (%s)", serial_number)
        return XuanFangProtocol(width=width, height=height)

    # Probe with 10-byte HELLO for Rev B / Rev C / XuanFang
    probe = XuanFangProtocol(width=width, height=height)
    try:
        reply = probe.send_hello(ser)
        if len(reply) >= 2 and reply[0] == 0xC1:
            if len(reply) >= 10 and reply[9] == 0xC1:
                logger.info("Auto-detected XuanFang / Rev B via HELLO reply: %s", reply.hex())
                return TuringRevBProtocol(width=width, height=height)
    except Exception as exc:  # noqa: BLE001
        logger.debug("HELLO probe did not match Rev B/XuanFang: %s", exc)

    logger.info("Defaulting to Turing Rev A protocol")
    return TuringRevAProtocol(width=width, height=height)
