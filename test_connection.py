"""CLI diagnostic & partial-region vs. full-screen FPS benchmark for 3.5" USB-serial IPS displays."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from serial.tools import list_ports

from app import PROJECT_ROOT, _parse_usb_filters, load_config
from driver.connection import DisplayConnection, find_display_port
from renderer.dirty_rect import DirtyRectRenderer


def print_serial_inventory() -> None:
    ports = list(list_ports.comports())
    print("=== Serial Ports Visible via SetupAPI (pyserial) ===")
    if not ports:
        print("  (none found)")
        return
    for p in ports:
        vid_pid = f"{p.vid:04X}:{p.pid:04X}" if p.vid is not None and p.pid is not None else "N/A"
        print(
            f"  {p.device:<6} | VID:PID={vid_pid:<9} | SN={p.serial_number or '-':<18} | {p.description}"
        )


def run_benchmark(
    conn: DisplayConnection,
    *,
    full_frames: int = 8,
    partial_frames: int = 60,
    box_size: int = 100,
    test_flip: bool = False,
) -> None:
    renderer = DirtyRectRenderer(conn, merge_ratio=1.30, padding=0)
    w, h = conn.width, conn.height

    # --- 1) Full-screen wipe benchmark (320x480 RGB565 = 307,200 bytes/frame) ---
    print(f"\n[Benchmark 1/2] Full-screen {w}x{h} push ({full_frames} frames)...")
    colors = [
        (14, 22, 34),
        (24, 16, 40),
        (12, 34, 38),
        (36, 18, 28),
    ]
    full_bytes_total = 0
    t0 = time.perf_counter()
    for i in range(full_frames):
        frame = np.empty((h, w, 3), dtype=np.uint8)
        frame[:, :] = colors[i % len(colors)]
        stats = renderer.present(frame, force_full=True)
        full_bytes_total += stats.bytes_sent
        if not conn.is_connected:
            print("ERROR: Display disconnected during full-screen benchmark.")
            return
    full_elapsed = time.perf_counter() - t0
    full_fps = full_frames / full_elapsed
    full_ms = (full_elapsed / full_frames) * 1000.0
    full_kbps = (full_bytes_total / 1024.0) / full_elapsed

    print(
        f"  Full Screen : {full_fps:6.2f} FPS | {full_ms:6.1f} ms/frame | "
        f"{full_kbps:7.1f} KB/s ({w * h * 2 / 1024:.1f} KB/frame)"
    )

    # Clear to pure black base layer once
    base = np.zeros((h, w, 3), dtype=np.uint8)
    renderer.present(base, force_full=True)

    # --- 2) Partial-region moving 100x100 box benchmark ---
    print(
        f"\n[Benchmark 2/2] Dirty-rect {box_size}x{box_size} moving box ({partial_frames} frames)..."
    )
    bx, by = 20, 40
    vx, vy = 7, 9
    partial_bytes_total = 0
    partial_pixels_total = 0
    partial_rects_total = 0

    t1 = time.perf_counter()
    for i in range(partial_frames):
        img = Image.new("RGB", (w, h), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        hue_r = int(127 + 127 * np.sin(i * 0.15))
        hue_g = int(127 + 127 * np.sin(i * 0.15 + 2.1))
        hue_b = int(127 + 127 * np.sin(i * 0.15 + 4.2))
        draw.rounded_rectangle(
            (bx, by, bx + box_size - 1, by + box_size - 1),
            radius=12,
            fill=(hue_r, hue_g, hue_b),
            outline=(255, 255, 255),
            width=2,
        )
        draw.text((bx + 14, by + 40), f"F:{i:02d}", fill=(0, 0, 0))

        stats = renderer.present(img)
        partial_bytes_total += stats.bytes_sent
        partial_pixels_total += stats.pixels_sent
        partial_rects_total += stats.rects_sent
        if not conn.is_connected:
            print("ERROR: Display disconnected during partial-region benchmark.")
            return

        bx += vx
        by += vy
        if bx <= 8 or bx + box_size >= w - 8:
            vx = -vx
            bx = max(8, min(w - 8 - box_size, bx))
        if by <= 8 or by + box_size >= h - 8:
            vy = -vy
            by = max(8, min(h - 8 - box_size, by))

    partial_elapsed = time.perf_counter() - t1
    partial_fps = partial_frames / partial_elapsed
    partial_ms = (partial_elapsed / partial_frames) * 1000.0
    avg_kb = (partial_bytes_total / partial_frames) / 1024.0
    avg_pct = (partial_pixels_total / (partial_frames * w * h)) * 100.0
    speedup = partial_fps / full_fps if full_fps > 0 else 0.0

    print(
        f"  Partial Rect: {partial_fps:6.2f} FPS | {partial_ms:6.1f} ms/frame | "
        f"avg {avg_kb:5.1f} KB/frame ({avg_pct:4.1f}% of screen, {partial_rects_total / partial_frames:.2f} rects/frame)"
    )
    print(f"\n  >>> Partial-Region Speedup: {speedup:.2f}x faster than full-screen pushes <<<")

    if test_flip:
        print("\n[Rotation Check] Testing 0° vs 180° software flip...")
        for label, rot in (("0° NORMAL", False), ("180° FLIPPED", True)):
            conn.rotate_180 = rot
            renderer.invalidate()
            img = Image.new("RGB", (w, h), (10, 14, 22))
            draw = ImageDraw.Draw(img)
            draw.rectangle((10, 10, w - 10, 70), fill=(0, 200, 255))
            draw.text((24, 30), f"TOP BAR — {label}", fill=(0, 0, 0))
            renderer.present(img, force_full=True)
            time.sleep(1.2)
        conn.rotate_180 = False


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose and benchmark 3.5\" USB-serial IPS display")
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "config.yaml")
    parser.add_argument("--port", type=str, default=None, help="Override COM port")
    parser.add_argument("--protocol", type=str, default=None, help="Override protocol (auto|turing_a|turing_b|turing_c|xuanfang)")
    parser.add_argument("--full-frames", type=int, default=8)
    parser.add_argument("--partial-frames", type=int, default=60)
    parser.add_argument("--test-flip", action="store_true", help="Visually test 0° and 180° software rotation")
    args = parser.parse_args()

    cfg = load_config(args.config)
    disp_cfg = cfg.get("display", {}) or {}
    usb_filters = _parse_usb_filters(disp_cfg.get("usb_filters"))
    port_override = args.port or disp_cfg.get("port")
    protocol_name = args.protocol or str(disp_cfg.get("protocol", "auto"))

    print_serial_inventory()

    detected = find_display_port(usb_filters=usb_filters, port_override=port_override)
    if detected is None:
        print("\n[FAIL] No compatible 3.5\" USB-serial display detected.")
        print("       Check USB cable or configure `display.usb_filters` / `display.port` in config.yaml.")
        return 1

    print("\n=== Auto-Detected Display ===")
    print(f"  COM Port      : {detected.port}")
    print(f"  USB VID:PID   : {detected.vid_pid_str}")
    print(f"  Serial Number : {detected.serial_number or 'N/A'}")
    print(f"  Description   : {detected.description}")
    print(f"  Hardware ID   : {detected.hwid}")

    conn = DisplayConnection(
        width=int(disp_cfg.get("width", 320)),
        height=int(disp_cfg.get("height", 480)),
        protocol_name=protocol_name,
        baudrate=int(disp_cfg.get("baudrate", 115200)),
        usb_filters=usb_filters,
        port_override=port_override,
        brightness=int(disp_cfg.get("brightness", 80)),
        rotate_180=bool(disp_cfg.get("rotate_180", False)),
    )

    if not conn.connect():
        print(f"\n[FAIL] Could not open {detected.port}: {conn.last_error}")
        if "PermissionError" in conn.last_error or "Access is denied" in conn.last_error:
            print("       Another app (such as TURMO.exe) currently holds this COM port.")
            print("       Close TURMO.exe from the system tray and re-run `python test_connection.py`.")
        return 2

    print(f"  Protocol      : {conn.protocol.name if conn.protocol else 'unknown'}")
    print(f"  Resolution    : {conn.width}x{conn.height} (RGB565 LE)")

    try:
        run_benchmark(
            conn,
            full_frames=args.full_frames,
            partial_frames=args.partial_frames,
            test_flip=args.test_flip,
        )
    finally:
        conn.disconnect()
        print("\n[OK] Disconnected cleanly.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
