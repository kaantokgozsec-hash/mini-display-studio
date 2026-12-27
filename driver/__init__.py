"""Hardware driver package for 3.5-inch 320x480 USB-serial IPS displays."""

from .connection import ConnectionState, DetectedDevice, DisplayConnection
from .protocols import (
    BaseDisplayProtocol,
    TuringRevAProtocol,
    TuringRevBProtocol,
    TuringRevCProtocol,
    XuanFangProtocol,
    create_protocol,
    detect_protocol,
)
from .rgb565 import pil_to_rgb565, rgb888_to_rgb565

__all__ = [
    "BaseDisplayProtocol",
    "ConnectionState",
    "DetectedDevice",
    "DisplayConnection",
    "TuringRevAProtocol",
    "TuringRevBProtocol",
    "TuringRevCProtocol",
    "XuanFangProtocol",
    "create_protocol",
    "detect_protocol",
    "pil_to_rgb565",
    "rgb888_to_rgb565",
]
