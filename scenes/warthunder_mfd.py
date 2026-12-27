"""Authentic F-16 / F-22 Phosphor-Green War Thunder Rectangular Radar + 8111 Flight Telemetry MFD."""

from __future__ import annotations

import math
import time
from typing import Any, Optional, Tuple

from PIL import Image, ImageDraw
import numpy as np

from core.warthunder_client import EwWarningState, WtKillEvent, WtMapObject, WtMapSnapshot, WtTelemetry
from driver.connection import DisplayConnection
from renderer.dirty_rect import DirtyRect
from scenes.base import load_mono_font

# Authentic Military Phosphor-Green MFD Palette
BG_MFD = (3, 9, 5)
CARD_BG = (6, 17, 10)
CARD_BORDER = (16, 78, 40)
PHOS_HI = (38, 255, 120)
PHOS_MID = (18, 178, 78)
PHOS_DIM = (11, 96, 44)
PHOS_DARK = (7, 44, 21)
AMBER = (255, 186, 48)
AMBER_BG = (52, 34, 6)
RED = (255, 68, 82)
RED_BG = (56, 12, 18)


def _draw_brackets(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    arm: int = 8,
    col: Tuple[int, int, int] = PHOS_HI,
) -> None:
    # Four crisp military corner brackets
    draw.line((x1, y1 + arm, x1, y1, x1 + arm, y1), fill=col, width=2)
    draw.line((x2 - arm, y1, x2, y1, x2, y1 + arm), fill=col, width=2)
    draw.line((x1, y2 - arm, x1, y2, x1 + arm, y2), fill=col, width=2)
    draw.line((x2 - arm, y2, x2, y2, x2, y2 - arm), fill=col, width=2)


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    text: str,
    bg: Tuple[int, int, int],
    fg: Tuple[int, int, int],
    outline: Tuple[int, int, int],
    font,
) -> None:
    draw.rounded_rectangle((x, y, x + w, y + h), radius=4, fill=bg, outline=outline, width=1)
    draw.text((x + w // 2, y + h // 2), text, fill=fg, font=font, anchor="mm")


def _draw_mfd_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    pct: float,
    fill_col: Tuple[int, int, int],
) -> None:
    draw.rectangle((x, y, x + w, y + h), fill=PHOS_DARK, outline=CARD_BORDER, width=1)
    clamped = max(0.0, min(100.0, pct))
    fw = int(round((w - 2) * clamped / 100.0))
    if fw >= 2:
        draw.rectangle((x + 1, y + 1, x + 1 + fw, y + h - 1), fill=fill_col)


class WarThunderMfdRenderer:
    """Renders the static MFD chrome once, updates radar viewport + telemetry cells cleanly."""

    @staticmethod
    def scope_rect(log_w: int, log_h: int) -> DirtyRect:
        """Return the exact inner `(x, y, w, h)` rectangle of the Rectangular Radar viewport."""
        if log_w > log_h:
            # Horizontal 480x320: Wide radar scope on left
            return DirtyRect(12, 42, 272, 236)
        # Vertical 320x480: Crisp rectangular radar scope on top
        return DirtyRect(12, 42, 296, 214)

    @staticmethod
    def telemetry_key(t: WtTelemetry) -> Tuple[Any, ...]:
        return (
            t.in_match,
            t.is_sim,
            t.vehicle_name,
            t.ias_kmh,
            round(t.mach, 2),
            t.alt_m,
            round(t.climb_ms, 0),
            round(t.g_load, 1),
            round(t.aoa_deg, 1),
            t.heading_deg,
            t.throttle_pct,
            t.wep_active,
            t.fuel_pct,
            t.oil_temp_c,
            t.water_temp_c,
            t.gear_pct > 5,
            t.flaps_pct > 5,
            t.airbrake_pct > 5,
        )

    def draw_base(self, canvas: Image.Image, t: WtTelemetry) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=BG_MFD)

        # Subtle outer MFD bezel border
        draw.rectangle((2, 2, w - 3, h - 3), outline=(10, 48, 25), width=1)

        # Header divider
        draw.line((8, 34, w - 8, 34), fill=CARD_BORDER, width=1)
        f_tag = load_mono_font(11, bold=True)
        _draw_pill(draw, 10, 8, 36, 20, "FCR", PHOS_DARK, PHOS_HI, PHOS_MID, f_tag)

        # Radar scope outer bezel + military corner brackets
        sr = self.scope_rect(w, h)
        draw.rectangle((sr.x - 2, sr.y - 2, sr.x2 + 1, sr.y2 + 1), fill=(0, 0, 0), outline=CARD_BORDER, width=1)
        _draw_brackets(draw, sr.x - 2, sr.y - 2, sr.x2 + 1, sr.y2 + 1, arm=9, col=PHOS_HI)

        f_lbl = load_mono_font(10, bold=True)
        if not is_horiz:
            # Vertical 320x480: 2x2 flight instrument boxes (y=266..364)
            col_mid = w // 2
            boxes = [
                (10, 266, col_mid - 4, 314, "IAS / MACH"),
                (col_mid + 4, 266, w - 10, 314, "ALT / V-SPD"),
                (10, 320, col_mid - 4, 368, "G-LOAD / AOA"),
                (col_mid + 4, 320, w - 10, 368, "THR / TEMP"),
            ]
            for x1, y1, x2, y2, lbl in boxes:
                draw.rectangle((x1, y1, x2, y2), fill=CARD_BG, outline=CARD_BORDER, width=1)
                draw.text((x1 + 7, y1 + 4), lbl, fill=PHOS_DIM, font=f_lbl)

            # Bars panel (y=374..434)
            draw.rectangle((10, 374, w - 10, 434), fill=CARD_BG, outline=CARD_BORDER, width=1)
            draw.text((18, 381), "THR", fill=PHOS_MID, font=f_lbl)
            draw.text((18, 409), "FUEL", fill=PHOS_MID, font=f_lbl)
        else:
            # Horizontal 480x320: Right telemetry stack (x=294..470)
            rx1, rx2 = 294, w - 10
            boxes = [
                (rx1, 40, rx2, 92, "IAS / MACH"),
                (rx1, 98, rx2, 150, "ALT / V-SPD"),
                (rx1, 156, rx2, 208, "G-LOAD / AOA"),
                (rx1, 214, rx2, 280, "THR & FUEL"),
            ]
            for x1, y1, x2, y2, lbl in boxes:
                draw.rectangle((x1, y1, x2, y2), fill=CARD_BG, outline=CARD_BORDER, width=1)
                draw.text((x1 + 7, y1 + 4), lbl, fill=PHOS_DIM, font=f_lbl)

        self.draw_telemetry(canvas, t)

    def paste_radar_scope(self, canvas: Image.Image, scope_img: Image.Image) -> DirtyRect:
        sr = self.scope_rect(*canvas.size)
        if scope_img.size != (sr.w, sr.h):
            scope_img = scope_img.resize((sr.w, sr.h), Image.Resampling.BILINEAR)
        canvas.paste(scope_img, (sr.x, sr.y))
        return sr

    def draw_telemetry(
        self,
        canvas: Image.Image,
        t: WtTelemetry,
        alert: Optional[EwWarningState] = None,
    ) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)

        f_hdr = load_mono_font(12, bold=True)
        f_pill = load_mono_font(10, bold=True)
        f_big = load_mono_font(22 if not is_horiz else 20, bold=True)
        f_sub = load_mono_font(12, bold=True)
        f_sm = load_mono_font(11, bold=False)

        # 1) Header dynamic zone: vehicle name + ALERT/LIVE/SIM badge + HDG
        draw.rectangle((50, 6, w - 7, 32), fill=BG_MFD)
        veh = (t.vehicle_name or ("SIM F-16C" if t.is_sim else "STANDBY"))[:13]
        draw.text((54, 11), veh, fill=PHOS_HI, font=f_hdr)

        hdg_str = f"HDG {t.heading_deg:03d}°"
        draw.text((w - 10, 11), hdg_str, fill=PHOS_HI, font=f_hdr, anchor="ra")

        badge_x = w - 134 if not is_horiz else w - 148
        _draw_header_status_pill(draw, badge_x, 8, t, alert, f_pill)

        # Color logic for G-load, Throttle, Temp
        g_col = RED if abs(t.g_load) >= 8.5 else (AMBER if abs(t.g_load) >= 6.0 else PHOS_HI)
        thr_col = AMBER if t.wep_active else PHOS_HI
        eng_temp = max(t.oil_temp_c, t.water_temp_c)
        temp_col = RED if eng_temp >= 120 else (AMBER if eng_temp >= 105 else PHOS_MID)
        fuel_col = RED if t.fuel_pct <= 12 else (AMBER if t.fuel_pct <= 25 else PHOS_HI)

        if not is_horiz:
            col_mid = w // 2
            # Box 1: IAS / MACH
            draw.rectangle((12, 282, col_mid - 6, 312), fill=CARD_BG)
            draw.text((17, 284), f"{t.ias_kmh:4d}", fill=PHOS_HI, font=f_big)
            draw.text((col_mid - 10, 290), f"M{t.mach:.2f}", fill=PHOS_MID, font=f_sub, anchor="ra")

            # Box 2: ALT / V-SPD
            draw.rectangle((col_mid + 6, 282, w - 12, 312), fill=CARD_BG)
            draw.text((col_mid + 11, 284), f"{t.alt_m:5d}", fill=PHOS_HI, font=f_big)
            vs_str = f"{t.climb_ms:+.0f}"
            draw.text((w - 16, 290), vs_str, fill=PHOS_MID, font=f_sub, anchor="ra")

            # Box 3: G-LOAD / AOA
            draw.rectangle((12, 336, col_mid - 6, 366), fill=CARD_BG)
            draw.text((17, 338), f"{t.g_load:+.1f}G", fill=g_col, font=f_big)
            draw.text((col_mid - 10, 344), f"{t.aoa_deg:.0f}°", fill=PHOS_MID, font=f_sub, anchor="ra")

            # Box 4: THR / TEMP
            draw.rectangle((col_mid + 6, 336, w - 12, 366), fill=CARD_BG)
            thr_txt = "WEP" if t.wep_active else f"{t.throttle_pct:3d}%"
            draw.text((col_mid + 11, 338), thr_txt, fill=thr_col, font=f_big)
            if eng_temp > 0:
                draw.text((w - 16, 344), f"{eng_temp}°C", fill=temp_col, font=f_sub, anchor="ra")

            # Throttle & Fuel Bars
            draw.rectangle((56, 380, w - 14, 430), fill=CARD_BG)
            _draw_mfd_bar(draw, 58, 382, w - 124, 14, min(100.0, t.throttle_pct), thr_col)
            draw.text((w - 18, 382), f"{t.throttle_pct:3d}%", fill=thr_col, font=f_sm, anchor="ra")

            _draw_mfd_bar(draw, 58, 409, w - 124, 14, t.fuel_pct, fuel_col)
            draw.text((w - 18, 409), f"{t.fuel_pct:3d}%", fill=fuel_col, font=f_sm, anchor="ra")

            # Bottom Annunciator Strip (y=442..470) — swaps to full-width alert ribbon on FIRE/LEAK/DMG!
            draw.rectangle((8, 440, w - 8, h - 6), fill=BG_MFD)
            if alert is not None and alert.banner_text:
                _draw_alert_banner(draw, 10, 444, w - 20, 22, alert, f_pill)
            else:
                pills = [
                    ("GEAR", t.gear_pct > 5),
                    ("FLAPS", t.flaps_pct > 5),
                    ("BRAKE", t.airbrake_pct > 5),
                    ("WEP", t.wep_active),
                ]
                pw = 68
                gap = 8
                sx = (w - (len(pills) * pw + (len(pills) - 1) * gap)) // 2
                for idx, (label, active) in enumerate(pills):
                    px = sx + idx * (pw + gap)
                    if active:
                        _draw_pill(draw, px, 444, pw, 22, label, AMBER_BG, AMBER, AMBER, f_pill)
                    else:
                        _draw_pill(draw, px, 444, pw, 22, label, CARD_BG, PHOS_DIM, PHOS_DARK, f_pill)
        else:
            # Horizontal 480x320 right column (x=294..470)
            rx1, rx2 = 294, w - 10
            # IAS / MACH
            draw.rectangle((rx1 + 2, 56, rx2 - 2, 90), fill=CARD_BG)
            draw.text((rx1 + 8, 60), f"{t.ias_kmh:4d}", fill=PHOS_HI, font=f_big)
            draw.text((rx2 - 8, 65), f"M{t.mach:.2f}", fill=PHOS_MID, font=f_sub, anchor="ra")

            # ALT / V-SPD
            draw.rectangle((rx1 + 2, 114, rx2 - 2, 148), fill=CARD_BG)
            draw.text((rx1 + 8, 118), f"{t.alt_m:5d}m", fill=PHOS_HI, font=f_big)
            draw.text((rx2 - 8, 123), f"{t.climb_ms:+.0f}", fill=PHOS_MID, font=f_sub, anchor="ra")

            # G-LOAD / AOA
            draw.rectangle((rx1 + 2, 172, rx2 - 2, 206), fill=CARD_BG)
            draw.text((rx1 + 8, 176), f"{t.g_load:+.1f}G", fill=g_col, font=f_big)
            draw.text((rx2 - 8, 181), f"A{t.aoa_deg:.0f}°", fill=PHOS_MID, font=f_sub, anchor="ra")

            # THR & FUEL bars
            draw.rectangle((rx1 + 2, 230, rx2 - 2, 278), fill=CARD_BG)
            _draw_mfd_bar(draw, rx1 + 8, 234, rx2 - rx1 - 54, 14, min(100.0, t.throttle_pct), thr_col)
            draw.text((rx2 - 6, 234), "WEP" if t.wep_active else f"{t.throttle_pct:3d}%", fill=thr_col, font=f_sm, anchor="ra")

            _draw_mfd_bar(draw, rx1 + 8, 256, rx2 - rx1 - 54, 14, t.fuel_pct, fuel_col)
            draw.text((rx2 - 6, 256), f"F{t.fuel_pct:2d}%", fill=fuel_col, font=f_sm, anchor="ra")

            # Bottom Annunciator Strip (y=286..314)
            draw.rectangle((8, 286, w - 8, h - 6), fill=BG_MFD)
            pills = [
                ("GEAR", t.gear_pct > 5),
                ("FLAPS", t.flaps_pct > 5),
                ("AIRBRK", t.airbrake_pct > 5),
                ("WEP", t.wep_active),
            ]
            px = 12
            for label, active in pills:
                if active:
                    _draw_pill(draw, px, 290, 62, 20, label, AMBER_BG, AMBER, AMBER, f_pill)
                else:
                    _draw_pill(draw, px, 290, 62, 20, label, CARD_BG, PHOS_DIM, PHOS_DARK, f_pill)
                px += 68

            temp_str = f"ENG {eng_temp}°C  •  {time.strftime('%H:%M')}" if eng_temp > 0 else f"8111 MFD  •  {time.strftime('%H:%M')}"
            draw.text((w - 12, 294), temp_str, fill=temp_col if eng_temp > 0 else PHOS_DIM, font=f_sm, anchor="ra")


def _format_tank_gear(gear: int) -> str:
    if gear < 0:
        return f"R{abs(gear)}"
    if gear == 0:
        return "N"
    return f"G{gear}"


def _format_cc(cc: int) -> str:
    if cc < 0:
        return "CC R"
    if cc == 0:
        return "CC"
    if cc >= 3:
        return "CC MAX"
    return f"CC {cc}"


class WarThunderMapRenderer:
    """Vertical-first Tactical Map + Ground/Air Telemetry MFD (static terrain base + fast dirty-rect icons)."""

    def __init__(self) -> None:
        self._base_key: Optional[Tuple[Any, ...]] = None
        self._base_map_img: Optional[Image.Image] = None

    @staticmethod
    def map_rect(log_w: int, log_h: int) -> DirtyRect:
        """Return the exact inner `(x, y, w, h)` square viewport of the tactical map."""
        if log_w > log_h:
            # Horizontal 480x320: Square tactical map on left
            return DirtyRect(12, 40, 268, 268)
        # Vertical 320x480: Status & telemetry dock UP TOP, full-width 296x296 square map DOWN BOTTOM!
        return DirtyRect(12, 172, 296, 296)

    @staticmethod
    def telemetry_key(t: WtTelemetry, m: WtMapSnapshot, zoom_mode: str) -> Tuple[Any, ...]:
        eff_hdg = m.player_heading_deg if (t.army == "tank" and m.player_heading_deg is not None) else t.heading_deg
        return (
            t.in_match,
            t.is_sim,
            t.army,
            t.vehicle_name,
            eff_hdg,
            t.ground_speed_kmh,
            t.rpm // 25,
            t.tank_gear,
            t.cruise_control,
            t.stabilizer,
            t.first_stage_ammo,
            t.first_stage_ammo_max,
            t.ammo_state,
            t.crew_current,
            t.crew_total,
            t.driver_state,
            t.gunner_state,
            t.lws_active,
            t.ircm_active,
            t.ias_kmh,
            round(t.mach, 2),
            t.alt_m // 10,
            round(t.climb_ms, 0),
            round(t.g_load, 1),
            t.throttle_pct,
            t.wep_active,
            t.fuel_pct,
            t.gear_pct > 5,
            t.flaps_pct > 5,
            t.airbrake_pct > 5,
            m.player_grid,
            m.grid_step_m,
            zoom_mode,
        )

    def reset_cache(self) -> None:
        self._base_key = None
        self._base_map_img = None

    def draw_base(self, canvas: Image.Image, t: WtTelemetry, m: WtMapSnapshot, zoom_mode: str) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=BG_MFD)

        # Outer MFD bezel border + header divider
        draw.rectangle((2, 2, w - 3, h - 3), outline=(10, 48, 25), width=1)
        draw.line((8, 34, w - 8, 34), fill=CARD_BORDER, width=1)

        f_tag = load_mono_font(11, bold=True)
        _draw_pill(draw, 10, 8, 36, 20, "MAP", PHOS_DARK, PHOS_HI, PHOS_MID, f_tag)

        # Map viewport bezel + corner brackets
        mr = self.map_rect(w, h)
        draw.rectangle((mr.x - 2, mr.y - 2, mr.x2 + 1, mr.y2 + 1), fill=(4, 10, 6), outline=CARD_BORDER, width=1)
        _draw_brackets(draw, mr.x - 2, mr.y - 2, mr.x2 + 1, mr.y2 + 1, arm=9, col=PHOS_HI)

        f_lbl = load_mono_font(10, bold=True)
        is_tank = t.army == "tank"
        if not is_horiz:
            # Vertical 320x480: 2x2 status & telemetry dock UP TOP (y=40..130), annunciators y=136..158, map y=172..468
            col_mid = w // 2
            labels = (
                ("SPD / GEAR", "RPM / STAB", "AMMO / CREW", "GRID / SCALE")
                if is_tank
                else ("IAS / MACH", "ALT / V-SPD", "THR / FUEL", "GRID / G-LD")
            )
            boxes = [
                (10, 40, col_mid - 4, 82, labels[0]),
                (col_mid + 4, 40, w - 10, 82, labels[1]),
                (10, 88, col_mid - 4, 130, labels[2]),
                (col_mid + 4, 88, w - 10, 130, labels[3]),
            ]
            for x1, y1, x2, y2, lbl in boxes:
                draw.rectangle((x1, y1, x2, y2), fill=CARD_BG, outline=CARD_BORDER, width=1)
                draw.text((x1 + 7, y1 + 3), lbl, fill=PHOS_DIM, font=f_lbl)
        else:
            # Horizontal 480x320: Right telemetry stack (x=288..470)
            rx1, rx2 = 288, w - 10
            labels = (
                ("SPD / GEAR", "RPM / STAB", "READY / CREW", "GRID / SCALE")
                if is_tank
                else ("IAS / MACH", "ALT / V-SPD", "THR / FUEL", "GRID / G-LD")
            )
            boxes = [
                (rx1, 40, rx2, 92, labels[0]),
                (rx1, 98, rx2, 150, labels[1]),
                (rx1, 156, rx2, 208, labels[2]),
                (rx1, 214, rx2, 266, labels[3]),
            ]
            for x1, y1, x2, y2, lbl in boxes:
                draw.rectangle((x1, y1, x2, y2), fill=CARD_BG, outline=CARD_BORDER, width=1)
                draw.text((x1 + 7, y1 + 4), lbl, fill=PHOS_DIM, font=f_lbl)

        self.draw_telemetry(canvas, t, m, zoom_mode)

    def _get_static_map_base(
        self,
        m: WtMapSnapshot,
        mw: int,
        mh: int,
        crop_box: Tuple[float, float, float, float],
        show_grid: bool,
        zoom_mode: str,
    ) -> Image.Image:
        key = (
            m.map_generation,
            m.is_sim,
            m.map_image is not None,
            mw,
            mh,
            crop_box,
            show_grid,
            m.grid_step_m,
            zoom_mode,
        )
        if self._base_key == key and self._base_map_img is not None:
            return self._base_map_img

        cx1, cy1, cx2, cy2 = crop_box
        if m.map_image is not None:
            iw, ih = m.map_image.size
            px1 = max(0, min(iw - 2, int(round(cx1 * iw))))
            py1 = max(0, min(ih - 2, int(round(cy1 * ih))))
            px2 = max(px1 + 2, min(iw, int(round(cx2 * iw))))
            py2 = max(py1 + 2, min(ih, int(round(cy2 * ih))))
            cropped = m.map_image.crop((px1, py1, px2, py2))
            base = cropped.resize((mw, mh), Image.Resampling.LANCZOS)
        else:
            base = Image.new("RGB", (mw, mh), (9, 19, 12))

        draw = ImageDraw.Draw(base)
        f_grid = load_mono_font(9, bold=True)

        if show_grid and m.grid_step_m > 0:
            sx, sy = abs(m.grid_steps[0]), abs(m.grid_steps[1])
            span_x = m.map_max[0] - m.map_min[0]
            span_y = m.map_max[1] - m.map_min[1]
            cspan_x = max(1e-4, cx2 - cx1)
            cspan_y = max(1e-4, cy2 - cy1)

            if sx > 1.0 and sy > 1.0 and span_x > 1.0 and span_y > 1.0:
                grid_col = (34, 88, 52)
                lbl_col = (112, 215, 145)
                y_top_down = abs(m.grid_zero[1] - m.map_max[1]) <= abs(m.grid_zero[1] - m.map_min[1])

                # Vertical grid lines (Columns 1, 2, 3...)
                max_cols = min(24, int(span_x / sx) + 2)
                for ci in range(max_cols):
                    wx = m.grid_zero[0] + ci * sx
                    nx = (wx - m.map_min[0]) / span_x
                    if cx1 - 0.01 <= nx <= cx2 + 0.01:
                        lx = int(round(((nx - cx1) / cspan_x) * mw))
                        if 0 <= lx < mw:
                            draw.line((lx, 0, lx, mh), fill=grid_col, width=1)
                            lbl_x = lx + 12 if lx < 8 else lx + 3
                            if lbl_x < mw - 18:
                                draw.text((lbl_x, 2), str(ci + 1), fill=lbl_col, font=f_grid)

                # Horizontal grid lines (Rows A, B, C...)
                max_rows = min(24, int(span_y / sy) + 2)
                for ri in range(max_rows):
                    if y_top_down:
                        wy = m.grid_zero[1] - ri * sy
                        ny = (m.map_max[1] - wy) / span_y
                    else:
                        wy = m.grid_zero[1] + ri * sy
                        ny = (wy - m.map_min[1]) / span_y
                    if cy1 - 0.01 <= ny <= cy2 + 0.01:
                        ly = int(round(((ny - cy1) / cspan_y) * mh))
                        if 0 <= ly < mh:
                            draw.line((0, ly, mw, ly), fill=grid_col, width=1)
                            lbl_y = ly + 11 if ly < 8 else ly + 2
                            if lbl_y < mh - 18 and ri < 26:
                                draw.text((3, lbl_y), chr(ord("A") + ri), fill=lbl_col, font=f_grid)

        # Subtle static corner scale & zoom tags (baked into base so 0 extra dirty bytes!)
        if m.grid_step_m > 0:
            scale_txt = f"GRID {m.grid_step_m}m"
            draw.rectangle((4, mh - 17, 74, mh - 3), fill=(4, 12, 7))
            draw.text((8, mh - 15), scale_txt, fill=PHOS_HI, font=f_grid)

        ztag = "ZONE" if (zoom_mode == "zone" and crop_box != (0.0, 0.0, 1.0, 1.0)) else "FULL"
        draw.rectangle((mw - 38, mh - 17, mw - 4, mh - 3), fill=(4, 12, 7))
        draw.text((mw - 21, mh - 10), ztag, fill=PHOS_MID, font=f_grid, anchor="mm")

        self._base_key = key
        self._base_map_img = base
        return base

    def draw_map_viewport(
        self,
        canvas: Image.Image,
        m: WtMapSnapshot,
        *,
        zoom_mode: str = "zone",
        show_grid: bool = True,
        now: float = 0.0,
    ) -> DirtyRect:
        mr = self.map_rect(*canvas.size)
        crop_box = m.zone_crop if zoom_mode == "zone" else (0.0, 0.0, 1.0, 1.0)
        cx1, cy1, cx2, cy2 = crop_box
        cspan_x = max(1e-4, cx2 - cx1)
        cspan_y = max(1e-4, cy2 - cy1)

        frame = self._get_static_map_base(m, mr.w, mr.h, crop_box, show_grid, zoom_mode).copy()
        draw = ImageDraw.Draw(frame)

        def _to_px(nx: float, ny: float) -> Tuple[int, int]:
            return (
                int(round(((nx - cx1) / cspan_x) * mr.w)),
                int(round(((ny - cy1) / cspan_y) * mr.h)),
            )

        def _in_view(px: int, py: int, pad: int = 12) -> bool:
            return -pad <= px <= mr.w + pad and -pad <= py <= mr.h + pad

        blink_on = (int(now * 2.4) % 2) == 0
        f_cap = load_mono_font(10, bold=True)

        # Layer 1: Airfields / line segments
        for o in m.objects:
            if o.sx is not None and o.sy is not None and o.ex is not None and o.ey is not None:
                p1 = _to_px(o.sx, o.sy)
                p2 = _to_px(o.ex, o.ey)
                draw.line((p1[0], p1[1], p2[0], p2[1]), fill=(0, 0, 0), width=5)
                draw.line((p1[0], p1[1], p2[0], p2[1]), fill=o.color_rgb, width=3)

        # Layer 2: Respawn bases (subtle squares)
        for o in m.objects:
            if "respawn_base" in o.obj_type.lower() or "respawn_base" in o.icon.lower():
                px, py = _to_px(o.x, o.y)
                if _in_view(px, py):
                    draw.rectangle((px - 4, py - 4, px + 4, py + 4), fill=(0, 0, 0), outline=o.color_rgb, width=2)

        # Layer 3: Capture Zones (sorted left-to-right for A/B/C labels when <=3)
        caps = [
            o for o in m.objects
            if "capture_zone" in o.obj_type.lower() or "capture_zone" in o.icon.lower()
        ]
        caps.sort(key=lambda c: (round(c.x, 2), round(c.y, 2)))
        cap_letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        for idx, o in enumerate(caps):
            px, py = _to_px(o.x, o.y)
            if not _in_view(px, py):
                continue
            r = 9
            diamond = [(px, py - r), (px + r, py), (px, py + r), (px - r, py)]
            outline_col = AMBER if (o.blink > 0 and blink_on) else o.color_rgb
            # Dark fill + crisp colored diamond ring
            draw.polygon(diamond, fill=(8, 14, 10), outline=outline_col)
            if o.blink > 0 and blink_on:
                r2 = r + 3
                draw.polygon([(px, py - r2), (px + r2, py), (px, py + r2), (px - r2, py)], outline=AMBER)
            lbl = cap_letters[idx] if idx < len(cap_letters) else "•"
            draw.text((px, py), lbl, fill=outline_col, font=f_cap, anchor="mm")

        # Layer 4: Friendly & Spotted Enemy Units
        player_obj: Optional[WtMapObject] = None
        for o in m.objects:
            if o.icon == "Player":
                player_obj = o
                continue
            ot = o.obj_type.lower()
            ic = o.icon.lower()
            if (
                "capture_zone" in ot
                or "respawn_base" in ot
                or (o.sx is not None and o.ex is not None)
            ):
                continue
            px, py = _to_px(o.x, o.y)
            if not _in_view(px, py):
                continue

            col = o.color_rgb
            is_air = ot == "aircraft" or ic in ("fighter", "bomber", "assault", "helicopter")
            is_heavy_or_td = ic in ("heavytank", "tankdestroyer", "spaa")

            if is_air:
                # Crisp chevron/triangle for aircraft
                ang = math.atan2(o.dy, o.dx) if (abs(o.dx) > 1e-3 or abs(o.dy) > 1e-3) else -math.pi / 2
                tip = (px + int(round(6 * math.cos(ang))), py + int(round(6 * math.sin(ang))))
                lpt = (px + int(round(5 * math.cos(ang + 2.4))), py + int(round(5 * math.sin(ang + 2.4))))
                rpt = (px + int(round(5 * math.cos(ang - 2.4))), py + int(round(5 * math.sin(ang - 2.4))))
                draw.polygon([tip, lpt, rpt], fill=col, outline=(0, 0, 0))
            elif is_heavy_or_td:
                draw.rectangle((px - 4, py - 4, px + 4, py + 4), fill=col, outline=(0, 0, 0), width=1)
            else:
                draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=col, outline=(0, 0, 0), width=1)

        # Layer 5: Player Vehicle (top-most high-contrast directional arrow + sight line)
        if player_obj is not None:
            px, py = _to_px(player_obj.x, player_obj.y)
            if _in_view(px, py, pad=16):
                ang = (
                    math.atan2(player_obj.dy, player_obj.dx)
                    if (abs(player_obj.dx) > 1e-4 or abs(player_obj.dy) > 1e-4)
                    else -math.pi / 2
                )
                # Short forward bearing line
                fx = px + int(round(18 * math.cos(ang)))
                fy = py + int(round(18 * math.sin(ang)))
                draw.line((px, py, fx, fy), fill=(255, 232, 84), width=1)
                # Crisp directional arrow with black outline
                tip = (px + int(round(9 * math.cos(ang))), py + int(round(9 * math.sin(ang))))
                lpt = (px + int(round(7 * math.cos(ang + 2.35))), py + int(round(7 * math.sin(ang + 2.35))))
                back = (px + int(round(2 * math.cos(ang + math.pi))), py + int(round(2 * math.sin(ang + math.pi))))
                rpt = (px + int(round(7 * math.cos(ang - 2.35))), py + int(round(7 * math.sin(ang - 2.35))))
                draw.polygon([tip, lpt, back, rpt], fill=(255, 236, 72), outline=(0, 0, 0))

        if not m.valid:
            f_msg = load_mono_font(12, bold=True)
            draw.text((mr.w // 2, mr.h // 2), "AWAITING MAP DATA", fill=PHOS_MID, font=f_msg, anchor="mm")

        canvas.paste(frame, (mr.x, mr.y))
        return mr

    def draw_telemetry(
        self,
        canvas: Image.Image,
        t: WtTelemetry,
        m: WtMapSnapshot,
        zoom_mode: str,
        alert: Optional[EwWarningState] = None,
    ) -> None:
        w, h = canvas.size
        is_horiz = w > h
        is_tank = t.army == "tank"
        draw = ImageDraw.Draw(canvas)

        f_hdr = load_mono_font(12, bold=True)
        f_pill = load_mono_font(10, bold=True)
        f_big = load_mono_font(19 if not is_horiz else 18, bold=True)
        f_sub = load_mono_font(11, bold=True)

        # 1) Header dynamic zone
        draw.rectangle((50, 6, w - 7, 32), fill=BG_MFD)
        fallback_name = "SIM LEOPARD" if (t.is_sim and is_tank) else ("SIM F-16C" if t.is_sim else "STANDBY")
        veh = (t.vehicle_name or fallback_name)[:13]
        draw.text((54, 11), veh, fill=PHOS_HI, font=f_hdr)

        eff_hdg = m.player_heading_deg if (is_tank and m.player_heading_deg is not None) else t.heading_deg
        draw.text((w - 10, 11), f"HDG {eff_hdg:03d}°", fill=PHOS_HI, font=f_hdr, anchor="ra")

        badge_x = w - 134 if not is_horiz else w - 148
        _draw_header_status_pill(draw, badge_x, 8, t, alert, f_pill)

        # Compute display values for Tank vs Air-in-Map
        crew_col = PHOS_HI
        if t.crew_total > 0 and t.crew_current > 0:
            if t.crew_current <= 2:
                crew_col = RED
            elif t.crew_current < t.crew_total:
                crew_col = AMBER
        crew_txt = f"{t.crew_current}/{t.crew_total}" if t.crew_total > 0 else "--"
        if t.first_stage_ammo >= 0 and t.first_stage_ammo_max > 0:
            ready_txt = f"{t.first_stage_ammo:d}/{t.first_stage_ammo_max:d}"
            ammo_pct = (t.first_stage_ammo / float(t.first_stage_ammo_max)) * 100.0
        elif t.first_stage_ammo >= 0:
            ready_txt = f"{t.first_stage_ammo:2d}r"
            ammo_pct = 100.0 if t.first_stage_ammo > 0 else 0.0
        else:
            ready_txt = "--"
            ammo_pct = -1.0

        if t.ammo_state == "empty" or t.first_stage_ammo == 0:
            ammo_col = RED
        elif t.ammo_state in ("low", "fired"):
            ammo_col = AMBER
        elif t.ammo_state == "restock":
            ammo_col = (110, 255, 190)
        else:
            ammo_col = PHOS_HI

        gear_txt = _format_tank_gear(t.tank_gear)
        scale_txt = f"{m.grid_step_m}m" if m.grid_step_m > 0 else "--"

        if not is_horiz:
            col_mid = w // 2
            f_lbl = load_mono_font(10, bold=True)
            if is_tank:
                # Box 1 (TOP-LEFT, y=40..82): SPD / GEAR
                draw.rectangle((12, 54, col_mid - 6, 80), fill=CARD_BG)
                draw.text((17, 56), f"{t.ground_speed_kmh:3d}", fill=PHOS_HI, font=f_big)
                draw.text((col_mid - 10, 62), f"{gear_txt}", fill=AMBER if t.tank_gear < 0 else PHOS_MID, font=f_sub, anchor="ra")

                # Box 2 (TOP-RIGHT, y=40..82): RPM / STAB
                draw.rectangle((col_mid + 6, 54, w - 12, 80), fill=CARD_BG)
                rpm_txt = f"{t.rpm:4d}" if t.rpm > 0 else "  --"
                draw.text((col_mid + 11, 56), rpm_txt, fill=PHOS_HI, font=f_big)
                draw.text((w - 16, 62), "STAB" if t.stabilizer else "OFF", fill=PHOS_HI if t.stabilizer else PHOS_DIM, font=f_sub, anchor="ra")

                # Box 3 (ROW 2 LEFT, y=88..130): AMMO RACK LOAD + RELOADING / CREW
                draw.rectangle((12, 90, col_mid - 6, 128), fill=CARD_BG)
                if t.ammo_state == "fired":
                    draw.text((17, 91), "RELOADING", fill=AMBER, font=f_lbl)
                elif t.ammo_state == "restock":
                    draw.text((17, 91), "RESTOCK +1", fill=(110, 255, 190), font=f_lbl)
                elif t.ammo_state == "empty":
                    draw.text((17, 91), "RACK EMPTY", fill=RED, font=f_lbl)
                else:
                    draw.text((17, 91), "AMMO / CREW", fill=PHOS_DIM, font=f_lbl)

                f_ammo = load_mono_font(15, bold=True)
                draw.text((17, 102), ready_txt, fill=ammo_col, font=f_ammo)
                draw.text((col_mid - 10, 104), crew_txt, fill=crew_col, font=f_sub, anchor="ra")
                if ammo_pct >= 0.0:
                    _draw_mfd_bar(draw, 17, 120, (col_mid - 27), 6, ammo_pct, ammo_col)

                # Box 4 (ROW 2 RIGHT, y=88..130): GRID / SCALE
                draw.rectangle((col_mid + 6, 102, w - 12, 128), fill=CARD_BG)
                draw.text((col_mid + 11, 104), m.player_grid, fill=AMBER, font=f_big)
                draw.text((w - 16, 110), scale_txt, fill=PHOS_MID, font=f_sub, anchor="ra")

                # Annunciator Strip ABOVE MAP (y=135..161) — swaps to full-width alert ribbon on FIRE/LWS/CREW KO!
                draw.rectangle((8, 134, w - 8, 162), fill=BG_MFD)
                if alert is not None and alert.banner_text:
                    _draw_alert_banner(draw, 10, 136, w - 20, 22, alert, f_pill)
                    pills = []
                else:
                    slot1 = (
                        ("GNR KO", True, True)
                        if t.gunner_state == 1
                        else (("GNR RPL", True, False) if t.gunner_state >= 2 else ("STAB", t.stabilizer, False))
                    )
                    slot2 = (
                        ("DRV KO", True, True)
                        if t.driver_state == 1
                        else (("DRV RPL", True, False) if t.driver_state >= 2 else (_format_cc(t.cruise_control), t.cruise_control != 0, False))
                    )
                    pills = [
                        slot1,
                        slot2,
                        ("LWS", t.lws_active, True),
                        ("IRCM", True, False) if t.ircm_active else ("ZONE" if zoom_mode == "zone" else "FULL", zoom_mode == "zone", False),
                    ]
            else:
                # Air vehicle viewing Tactical Map (status UP TOP, map DOWN BOTTOM!)
                g_col = RED if abs(t.g_load) >= 8.5 else (AMBER if abs(t.g_load) >= 6.0 else PHOS_HI)
                thr_col = AMBER if t.wep_active else PHOS_HI
                draw.rectangle((12, 54, col_mid - 6, 80), fill=CARD_BG)
                draw.text((17, 56), f"{t.ias_kmh:4d}", fill=PHOS_HI, font=f_big)
                draw.text((col_mid - 10, 62), f"M{t.mach:.2f}", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((col_mid + 6, 54, w - 12, 80), fill=CARD_BG)
                draw.text((col_mid + 11, 56), f"{t.alt_m:5d}", fill=PHOS_HI, font=f_big)
                draw.text((w - 16, 62), f"{t.climb_ms:+.0f}", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((12, 102, col_mid - 6, 128), fill=CARD_BG)
                draw.text((17, 104), "WEP" if t.wep_active else f"{t.throttle_pct:3d}%", fill=thr_col, font=f_big)
                draw.text((col_mid - 10, 110), f"F{t.fuel_pct:2d}%", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((col_mid + 6, 102, w - 12, 128), fill=CARD_BG)
                draw.text((col_mid + 11, 104), m.player_grid, fill=AMBER, font=f_big)
                draw.text((w - 16, 110), f"{t.g_load:+.1f}G", fill=g_col, font=f_sub, anchor="ra")

                draw.rectangle((8, 134, w - 8, 162), fill=BG_MFD)
                if alert is not None and alert.banner_text:
                    _draw_alert_banner(draw, 10, 136, w - 20, 22, alert, f_pill)
                    pills = []
                else:
                    pills = [
                        ("GEAR", t.gear_pct > 5, False),
                        ("FLAPS", t.flaps_pct > 5, False),
                        ("BRAKE", t.airbrake_pct > 5, False),
                        ("WEP", t.wep_active, False),
                    ]

            if pills:
                pw = 68
                gap = 8
                sx = (w - (len(pills) * pw + (len(pills) - 1) * gap)) // 2
                for idx, (label, active, is_danger) in enumerate(pills):
                    px = sx + idx * (pw + gap)
                    if active and is_danger:
                        _draw_pill(draw, px, 136, pw, 22, label, RED_BG, RED, RED, f_pill)
                    elif active:
                        _draw_pill(draw, px, 136, pw, 22, label, AMBER_BG, AMBER, AMBER, f_pill)
                    else:
                        _draw_pill(draw, px, 136, pw, 22, label, CARD_BG, PHOS_DIM, PHOS_DARK, f_pill)
        else:
            # Horizontal 480x320 right column (x=288..470)
            rx1, rx2 = 288, w - 10
            if is_tank:
                draw.rectangle((rx1 + 2, 56, rx2 - 2, 90), fill=CARD_BG)
                draw.text((rx1 + 8, 60), f"{t.ground_speed_kmh:3d}kmh", fill=PHOS_HI, font=f_big)
                draw.text((rx2 - 8, 66), gear_txt, fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((rx1 + 2, 114, rx2 - 2, 148), fill=CARD_BG)
                draw.text((rx1 + 8, 118), f"{t.rpm:4d}" if t.rpm > 0 else "--", fill=PHOS_HI, font=f_big)
                draw.text((rx2 - 8, 124), "STAB" if t.stabilizer else "OFF", fill=PHOS_HI if t.stabilizer else PHOS_DIM, font=f_sub, anchor="ra")

                draw.rectangle((rx1 + 2, 172, rx2 - 2, 206), fill=CARD_BG)
                draw.text((rx1 + 8, 173), ready_txt, fill=ammo_col, font=load_mono_font(16, bold=True))
                draw.text((rx2 - 8, 176), f"CRW {crew_txt}", fill=crew_col, font=f_sub, anchor="ra")
                if ammo_pct >= 0.0:
                    _draw_mfd_bar(draw, rx1 + 8, 196, (rx2 - rx1) - 16, 6, ammo_pct, ammo_col)

                draw.rectangle((rx1 + 2, 230, rx2 - 2, 264), fill=CARD_BG)
                draw.text((rx1 + 8, 234), m.player_grid, fill=AMBER, font=f_big)
                draw.text((rx2 - 8, 240), scale_txt, fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((rx1, 274, rx2, h - 8), fill=BG_MFD)
                _draw_pill(draw, rx1, 278, 56, 22, "STAB", AMBER_BG if t.stabilizer else CARD_BG, AMBER if t.stabilizer else PHOS_DIM, AMBER if t.stabilizer else PHOS_DARK, f_pill)
                _draw_pill(draw, rx1 + 62, 278, 56, 22, _format_cc(t.cruise_control), AMBER_BG if t.cruise_control != 0 else CARD_BG, AMBER if t.cruise_control != 0 else PHOS_DIM, AMBER if t.cruise_control != 0 else PHOS_DARK, f_pill)
                _draw_pill(draw, rx1 + 124, 278, 56, 22, "LWS", RED_BG if t.lws_active else CARD_BG, RED if t.lws_active else PHOS_DIM, RED if t.lws_active else PHOS_DARK, f_pill)
            else:
                draw.rectangle((rx1 + 2, 56, rx2 - 2, 90), fill=CARD_BG)
                draw.text((rx1 + 8, 60), f"{t.ias_kmh:4d}", fill=PHOS_HI, font=f_big)
                draw.text((rx2 - 8, 66), f"M{t.mach:.2f}", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((rx1 + 2, 114, rx2 - 2, 148), fill=CARD_BG)
                draw.text((rx1 + 8, 118), f"{t.alt_m:5d}m", fill=PHOS_HI, font=f_big)
                draw.text((rx2 - 8, 124), f"{t.climb_ms:+.0f}", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((rx1 + 2, 172, rx2 - 2, 206), fill=CARD_BG)
                draw.text((rx1 + 8, 176), "WEP" if t.wep_active else f"{t.throttle_pct:3d}%", fill=AMBER if t.wep_active else PHOS_HI, font=f_big)
                draw.text((rx2 - 8, 182), f"F{t.fuel_pct:2d}%", fill=PHOS_MID, font=f_sub, anchor="ra")

                draw.rectangle((rx1 + 2, 230, rx2 - 2, 264), fill=CARD_BG)
                draw.text((rx1 + 8, 234), m.player_grid, fill=AMBER, font=f_big)
                draw.text((rx2 - 8, 240), f"{t.g_load:+.1f}G", fill=PHOS_MID, font=f_sub, anchor="ra")


def _draw_alert_banner(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    alert: EwWarningState,
    font,
) -> None:
    """High-contrast full-width bottom alert ribbon for real /hudmsg fires, leaks, damage & crew KO."""
    txt = (alert.banner_text or alert.label or alert.kind.upper())[:34]
    if alert.severity >= 3:
        bg, fg, out = (195, 18, 34), (255, 255, 255), (255, 115, 125)
    elif alert.severity == 2:
        bg, fg, out = RED_BG, RED, RED
    else:
        bg, fg, out = AMBER_BG, AMBER, AMBER
    draw.rounded_rectangle((x, y, x + w, y + h), radius=4, fill=bg, outline=out, width=1)
    draw.text((x + w // 2, y + h // 2), txt, fill=fg, font=font, anchor="mm")


def _draw_header_status_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    t: WtTelemetry,
    alert: Optional[EwWarningState],
    font,
) -> None:
    """Render either a bold EW/Damage threat pill or normal LIVE/SIM pill."""
    if alert is not None and alert.severity > 0:
        short_map = {
            "launch": "LAUNCH",
            "lws": "LASER!",
            "fire": "FIRE!",
            "gunner_ko": "GNR KO",
            "driver_ko": "DRV KO",
            "lock": "LOCK",
            "leak": "LEAK!",
            "dmg": "DMG!",
            "over_g": "OVER-G",
            "overheat": "TEMP!",
            "aoa": "STALL",
            "bingo": "BINGO",
            "repair": "REPAIR",
            "ammo_empty": "RACK 0",
        }
        txt = short_map.get(alert.kind, alert.kind.upper()[:6])
        if alert.severity >= 3:
            _draw_pill(draw, x, y, 56, 20, txt, (220, 20, 36), (255, 255, 255), (255, 110, 120), font)
        elif alert.severity == 2:
            _draw_pill(draw, x, y, 56, 20, txt, RED_BG, RED, RED, font)
        else:
            _draw_pill(draw, x, y, 56, 20, txt, AMBER_BG, AMBER, AMBER, font)
        return

    if t.in_match:
        _draw_pill(draw, x + 12, y, 44, 20, "LIVE", PHOS_DARK, PHOS_HI, PHOS_HI, font)
    else:
        _draw_pill(draw, x + 12, y, 44, 20, "SIM", AMBER_BG, AMBER, AMBER, font)


class EwBezelAnimator:
    """20 FPS hardware-accelerated CMD 0x88 perimeter warning strobe (~48-96 bytes/frame over USB!).

    Draws strictly inside the outer 0..5 px bezel margin so zero radar/map/telemetry pixels are touched.
    """

    BORDER_T = 5

    def __init__(self) -> None:
        self._active: bool = False
        self._last_step_key: Optional[Tuple[Any, ...]] = None
        self._last_step_ts: float = 0.0

    def reset(self) -> None:
        self._active = False
        self._last_step_key = None
        self._last_step_ts = 0.0

    @staticmethod
    def _fill_rect_synced(
        draw: ImageDraw.ImageDraw,
        connection: DisplayConnection,
        shadow: Optional[np.ndarray],
        x: int,
        y: int,
        w: int,
        h: int,
        col: Tuple[int, int, int],
    ) -> None:
        if w <= 0 or h <= 0:
            return
        draw.rectangle((x, y, x + w - 1, y + h - 1), fill=col)
        if shadow is not None and y + h <= shadow.shape[0] and x + w <= shadow.shape[1]:
            shadow[y : y + h, x : x + w] = col
        if connection.is_connected and connection.supports_hw_fill_rect():
            connection.fill_rect(x, y, w, h, col)

    def _draw_ring(
        self,
        draw: ImageDraw.ImageDraw,
        connection: DisplayConnection,
        shadow: Optional[np.ndarray],
        w: int,
        h: int,
        col: Tuple[int, int, int],
        t: int = BORDER_T,
    ) -> None:
        self._fill_rect_synced(draw, connection, shadow, 0, 0, w, t, col)
        self._fill_rect_synced(draw, connection, shadow, 0, h - t, w, t, col)
        self._fill_rect_synced(draw, connection, shadow, 0, t, t, h - 2 * t, col)
        self._fill_rect_synced(draw, connection, shadow, w - t, t, t, h - 2 * t, col)

    def _restore_clean_bezel(
        self,
        draw: ImageDraw.ImageDraw,
        connection: DisplayConnection,
        shadow: Optional[np.ndarray],
        w: int,
        h: int,
    ) -> None:
        # Restore matte BG_MFD margin + subtle 1px dark phosphor frame at (2, 2, w-3, h-3)
        self._draw_ring(draw, connection, shadow, w, h, BG_MFD, t=self.BORDER_T)
        frame_col = (10, 48, 25)
        self._fill_rect_synced(draw, connection, shadow, 2, 2, w - 4, 1, frame_col)
        self._fill_rect_synced(draw, connection, shadow, 2, h - 3, w - 4, 1, frame_col)
        self._fill_rect_synced(draw, connection, shadow, 2, 3, 1, h - 6, frame_col)
        self._fill_rect_synced(draw, connection, shadow, w - 3, 3, 1, h - 6, frame_col)

    def step(
        self,
        canvas: Image.Image,
        connection: DisplayConnection,
        alert: EwWarningState,
        now: float,
        *,
        shadow: Optional[np.ndarray] = None,
    ) -> bool:
        """Advance hardware bezel strobe if due; returns True if pixels changed."""
        w, h = canvas.size
        draw = ImageDraw.Draw(canvas)

        if alert.severity <= 0:
            if self._active:
                self._restore_clean_bezel(draw, connection, shadow, w, h)
                self._active = False
                self._last_step_key = None
                return True
            return False

        # Rate-limit hardware strobe cleanly to ~16-18 Hz
        if (now - self._last_step_ts) < 0.055 and self._active:
            return False
        self._last_step_ts = now
        self._active = True
        t = self.BORDER_T

        if alert.severity >= 3:
            # CRITICAL (MISSILE LAUNCH / TANK LWS):
            # High-speed 10 Hz crimson full-perimeter strobe + alternating bright-white corner flash!
            phase = int(now * 11.0) % 4
            skey = ("crit", phase, w, h)
            if skey == self._last_step_key:
                return False
            self._last_step_key = skey

            if phase in (0, 2):
                # Full blinding crimson ring
                self._draw_ring(draw, connection, shadow, w, h, (255, 22, 38), t=t)
                # High-contrast white-hot corner accents (peripheral vision magnet!)
                arm = 26
                hot = (255, 232, 232) if phase == 0 else (255, 175, 48)
                for cx, cy, cw, ch in (
                    (0, 0, arm, t), (0, 0, t, arm),
                    (w - arm, 0, arm, t), (w - t, 0, t, arm),
                    (0, h - t, arm, t), (0, h - arm, t, arm),
                    (w - arm, h - t, arm, t), (w - t, h - arm, t, arm),
                ):
                    self._fill_rect_synced(draw, connection, shadow, cx, cy, cw, ch, hot)
            else:
                # Deep dark-red trough so the strobe flash contrast hits hard
                self._draw_ring(draw, connection, shadow, w, h, (56, 5, 10), t=t)
            return True

        if alert.severity == 2:
            # HIGH WARNING (RWR LOCK / OVER-G / OVERHEAT):
            # Breathing crimson-amber side rails + sweeping top/bottom threat scanner
            wave = 0.5 + 0.5 * math.sin(now * 7.5)
            lvl = int(round(wave * 5))
            pos_step = int(round((0.5 + 0.5 * math.sin(now * 4.5)) * 12))
            skey = ("warn", alert.kind, lvl, pos_step, w, h)
            if skey == self._last_step_key:
                return False
            self._last_step_key = skey

            if alert.kind == "lock":
                rail_col = (int(120 + 135 * (lvl / 5.0)), int(18 + 38 * (lvl / 5.0)), 24)
                bar_col = (255, 168, 36)
            else:
                rail_col = (int(140 + 115 * (lvl / 5.0)), int(55 + 75 * (lvl / 5.0)), 18)
                bar_col = (255, 68, 68)

            # Side vertical caution rails
            self._fill_rect_synced(draw, connection, shadow, 0, t, t, h - 2 * t, rail_col)
            self._fill_rect_synced(draw, connection, shadow, w - t, t, t, h - 2 * t, rail_col)
            # Top & bottom dark rail + moving threat pulse block
            self._fill_rect_synced(draw, connection, shadow, 0, 0, w, t, (42, 12, 10))
            self._fill_rect_synced(draw, connection, shadow, 0, h - t, w, t, (42, 12, 10))
            seg_w = max(44, w // 4)
            sx = int(round((w - seg_w) * (pos_step / 12.0)))
            self._fill_rect_synced(draw, connection, shadow, sx, 0, seg_w, t, bar_col)
            self._fill_rect_synced(draw, connection, shadow, w - seg_w - sx, h - t, seg_w, t, bar_col)
            return True

        # CAUTION (BINGO FUEL / STALL AOA):
        # Calm slow warm-amber breathing top & bottom bars
        wave = 0.5 + 0.5 * math.sin(now * 3.2)
        lvl = int(round(wave * 4))
        skey = ("caut", lvl, w, h)
        if skey == self._last_step_key:
            return False
        self._last_step_key = skey

        col = (int(90 + 165 * (lvl / 4.0)), int(55 + 115 * (lvl / 4.0)), 16)
        self._fill_rect_synced(draw, connection, shadow, 0, 0, w, 4, col)
        self._fill_rect_synced(draw, connection, shadow, 0, h - 4, w, 4, col)
        self._fill_rect_synced(draw, connection, shadow, 0, 4, 4, h - 8, BG_MFD)
        self._fill_rect_synced(draw, connection, shadow, w - 4, 4, 4, h - 8, BG_MFD)
        return True


# =============================================================================
# TARGET DESTROYED — FAST GUN-CAM KILL CONFIRMED SPLASH (CMD 0x88 HARDWARE FX)
# =============================================================================

_HYPE_BG = (7, 5, 6)
_HYPE_CARD = (20, 10, 12)
_HYPE_CRIMSON = (255, 26, 40)
_HYPE_DARK_RED = (92, 12, 18)
_HYPE_ORANGE = (255, 106, 26)
_HYPE_GOLD = (255, 202, 46)
_HYPE_WHITE = (255, 248, 236)


def _streak_theme(streak: int) -> Tuple[str, Tuple[int, int, int], Tuple[int, int, int]]:
    """Return `(streak_label, primary_col, secondary_col)` escalating with kill streak."""
    if streak >= 5:
        return f"ACE · UNSTOPPABLE x{streak}", _HYPE_WHITE, _HYPE_CRIMSON
    if streak == 4:
        return "QUAD KILL · x4", _HYPE_GOLD, _HYPE_CRIMSON
    if streak == 3:
        return "TRIPLE KILL · x3", _HYPE_GOLD, _HYPE_ORANGE
    if streak == 2:
        return "DOUBLE KILL · x2", _HYPE_ORANGE, _HYPE_GOLD
    return f"KILL CONFIRMED · #{max(1, streak)}", _HYPE_GOLD, _HYPE_CRIMSON


class KillHypeRenderer:
    """Fast, crystal-clear Gun-Cam TARGET DESTROYED screen with CMD 0x88 FCS lock-on & ordnance flash FX.

    Zero slow full-screen wipes and zero recycled equalizer bars:
    - Single instant black clear + tight explicit_rects so the killed target appears in ~0.45s.
    - Stays rock-solid readable for the full 4.5-5.0s while the perimeter bezel, FCS lock-on
      brackets, target plaque side-rails, and top/bottom ordnance caution tape flash cleanly.
    """

    def __init__(self) -> None:
        self._last_size: Tuple[int, int] = (0, 0)
        self._last_fx_ts: float = 0.0
        self._last_phase: int = -1
        self._last_prog_w: int = -1
        self._prev_top_tape: list[Tuple[int, int, int]] = []
        self._prev_bot_tape: list[Tuple[int, int, int]] = []

    def reset(self) -> None:
        self._last_size = (0, 0)
        self._last_fx_ts = 0.0
        self._last_phase = -1
        self._last_prog_w = -1
        self._prev_top_tape = []
        self._prev_bot_tape = []

    @staticmethod
    def base_dirty_rects(w: int, h: int) -> list[DirtyRect]:
        """Tight non-empty rects covering ONLY the static kill-screen artwork (~50% smaller USB transfer!)."""
        if h > w:
            return [
                DirtyRect(122, 42, 76, 74),     # Center FCS kill-X crosshair emblem
                DirtyRect(18, 128, w - 36, 76), # TARGET / AIRCRAFT DESTROYED headline
                DirtyRect(16, 214, w - 32, 108),# Huge killed vehicle & victim plaque
                DirtyRect(20, 332, w - 40, 88), # Kill-mark tally + streak + award ribbon
            ]
        return [
            DirtyRect(54, 114, 78, 78),         # Left FCS kill-X crosshair emblem
            DirtyRect(172, 44, w - 190, 224),   # Right headline + plaque + tally + award
        ]

    def draw_base(self, canvas: Image.Image, kill: WtKillEvent) -> None:
        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 0, w, h), fill=_HYPE_BG)

        streak_txt, pri, sec = _streak_theme(kill.streak)
        cx = w // 2

        f_sub = load_mono_font(10, bold=True)
        f_streak = load_mono_font(12, bold=True)
        f_title_sm = load_mono_font(20 if not is_horiz else 17, bold=True)
        f_title_big = load_mono_font(36 if not is_horiz else 30, bold=True)
        veh_str = (kill.victim_vehicle or "HOSTILE")[:18]
        veh_pt = (26 if len(veh_str) <= 11 else 21) if not is_horiz else (22 if len(veh_str) <= 12 else 18)
        f_veh = load_mono_font(veh_pt, bold=True)
        f_vic = load_mono_font(13, bold=True)

        def _draw_kill_marks(center_x: int, y_top: int, count: int) -> None:
            """Draw 5 military fuselage kill-mark chevrons/blocks (lit up to current streak)."""
            slots = 5
            mw, mh, gap = 24, 12, 8
            total_w = slots * mw + (slots - 1) * gap
            sx = center_x - total_w // 2
            lit = min(slots, max(1, count))
            for i in range(slots):
                x1 = sx + i * (mw + gap)
                # Slanted military kill-notch polygon
                poly = [(x1 + 4, y_top), (x1 + mw, y_top), (x1 + mw - 4, y_top + mh), (x1, y_top + mh)]
                if i < lit:
                    col = _HYPE_WHITE if (count >= 5 and i == lit - 1) else (pri if i % 2 == 0 else sec)
                    draw.polygon(poly, fill=col, outline=_HYPE_WHITE if i == lit - 1 else pri)
                else:
                    draw.polygon(poly, fill=(24, 12, 14), outline=(72, 24, 28))

        if not is_horiz:
            # -------- VERTICAL 320x480 --------
            # 1) Static FCS Kill-X Crosshair Core (cx=160, cy=79; animated lock-on brackets drawn by CMD 0x88!)
            ey = 79
            r = 26
            draw.ellipse((cx - r, ey - r, cx + r, ey + r), fill=(26, 8, 10), outline=sec, width=2)
            draw.ellipse((cx - 15, ey - 15, cx + 15, ey + 15), outline=(115, 26, 32), width=1)
            draw.line((cx - r - 8, ey, cx - r + 4, ey), fill=pri, width=2)
            draw.line((cx + r - 4, ey, cx + r + 8, ey), fill=pri, width=2)
            draw.line((cx, ey - r - 8, cx, ey - r + 4), fill=pri, width=2)
            draw.line((cx, ey + r - 4, cx, ey + r + 8), fill=pri, width=2)
            draw.line((cx - 14, ey - 14, cx + 14, ey + 14), fill=pri, width=4)
            draw.line((cx + 14, ey - 14, cx - 14, ey + 14), fill=pri, width=4)

            # 2) Massive Headline: TARGET / AIRCRAFT DESTROYED (y=128..204)
            top_word = "AIRCRAFT" if kill.is_air_kill else "TARGET"
            draw.text((cx, 142), top_word, fill=_HYPE_WHITE, font=f_title_sm, anchor="mm")
            draw.text((cx + 2, 178), "DESTROYED", fill=(95, 10, 16), font=f_title_big, anchor="mm")
            draw.text((cx, 176), "DESTROYED", fill=_HYPE_CRIMSON, font=f_title_big, anchor="mm")
            draw.line((24, 200, w - 24, 200), fill=(85, 18, 24), width=1)
            draw.line((cx - 56, 200, cx + 56, 200), fill=pri, width=3)

            # 3) HUGE Crystal-Clear Destroyed Target Plaque (y=214..322)
            px1, py1, px2, py2 = 16, 214, w - 16, 322
            draw.rectangle((px1, py1, px2, py2), fill=_HYPE_CARD, outline=(112, 28, 34), width=2)
            _draw_brackets(draw, px1, py1, px2, py2, arm=10, col=pri)
            draw.text((cx, py1 + 16), "HOSTILE ELIMINATED", fill=(210, 108, 104), font=f_sub, anchor="mm")
            draw.text((cx, py1 + 52), veh_str, fill=_HYPE_WHITE, font=f_veh, anchor="mm")
            if kill.victim_name:
                draw.text((cx, py1 + 86), kill.victim_name[:22], fill=_HYPE_GOLD, font=f_vic, anchor="mm")
            elif kill.killer_vehicle:
                draw.text((cx, py1 + 86), f"BY {kill.killer_vehicle[:18]}", fill=(205, 150, 115), font=f_vic, anchor="mm")

            # 4) Military Kill-Mark Tally + Streak Label + Award Ribbon (y=332..420)
            draw.text((cx, 342), streak_txt, fill=pri, font=f_streak, anchor="mm")
            _draw_kill_marks(cx, 358, kill.streak)

            if kill.award:
                _draw_pill(draw, 24, 386, w - 48, 26, f"{kill.award}", (52, 36, 8), _HYPE_GOLD, _HYPE_GOLD, f_sub)
                for dx in (40, w - 40):
                    dy = 399
                    draw.polygon([(dx, dy - 5), (dx + 4, dy), (dx, dy + 5), (dx - 4, dy)], fill=_HYPE_GOLD)
            else:
                sub_tag = "AIR-TO-AIR KILL CONFIRMED" if kill.is_air_kill else "ARMOR KILL CONFIRMED"
                draw.text((cx, 399), sub_tag, fill=(165, 86, 80), font=f_sub, anchor="mm")

            # Slim fuse countdown track (y=434..440)
            draw.rectangle((18, 434, w - 18, 440), fill=(34, 14, 16))
        else:
            # -------- HORIZONTAL 480x320 --------
            ex, ey, r = 93, 153, 28
            draw.ellipse((ex - r, ey - r, ex + r, ey + r), fill=(26, 8, 10), outline=sec, width=2)
            draw.ellipse((ex - 16, ey - 16, ex + 16, ey + 16), outline=(115, 26, 32), width=1)
            draw.line((ex - r - 8, ey, ex - r + 4, ey), fill=pri, width=2)
            draw.line((ex + r - 4, ey, ex + r + 8, ey), fill=pri, width=2)
            draw.line((ex, ey - r - 8, ex, ey - r + 4), fill=pri, width=2)
            draw.line((ex, ey + r - 4, ex, ey + r + 8), fill=pri, width=2)
            draw.line((ex - 15, ey - 15, ex + 15, ey + 15), fill=pri, width=4)
            draw.line((ex + 15, ey - 15, ex - 15, ey + 15), fill=pri, width=4)

            rx = 316
            draw.text((rx, 58), "AIRCRAFT" if kill.is_air_kill else "TARGET", fill=_HYPE_WHITE, font=f_title_sm, anchor="mm")
            draw.text((rx + 2, 88), "DESTROYED", fill=(95, 10, 16), font=f_title_big, anchor="mm")
            draw.text((rx, 86), "DESTROYED", fill=_HYPE_CRIMSON, font=f_title_big, anchor="mm")

            px1, py1, px2, py2 = 176, 112, w - 20, 198
            draw.rectangle((px1, py1, px2, py2), fill=_HYPE_CARD, outline=(112, 28, 34), width=2)
            _draw_brackets(draw, px1, py1, px2, py2, arm=8, col=pri)
            draw.text((rx, py1 + 14), "HOSTILE ELIMINATED", fill=(210, 108, 104), font=f_sub, anchor="mm")
            draw.text((rx, py1 + 44), veh_str, fill=_HYPE_WHITE, font=f_veh, anchor="mm")
            if kill.victim_name:
                draw.text((rx, py1 + 72), kill.victim_name[:22], fill=_HYPE_GOLD, font=f_vic, anchor="mm")

            draw.text((rx, 212), streak_txt, fill=pri, font=f_streak, anchor="mm")
            _draw_kill_marks(rx, 224, kill.streak)
            if kill.award:
                _draw_pill(draw, 186, 244, 260, 22, f"{kill.award}", (52, 36, 8), _HYPE_GOLD, _HYPE_GOLD, f_sub)
                for dx in (200, 432):
                    dy = 255
                    draw.polygon([(dx, dy - 4), (dx + 4, dy), (dx, dy + 4), (dx - 4, dy)], fill=_HYPE_GOLD)

            draw.rectangle((18, 280, w - 18, 286), fill=(34, 14, 16))

        self._last_phase = -1
        self._last_prog_w = -1
        self._prev_top_tape = []
        self._prev_bot_tape = []

    def step_fx(
        self,
        canvas: Image.Image,
        connection: DisplayConnection,
        kill: WtKillEvent,
        now: float,
        remaining_ratio: float,
    ) -> bool:
        """Crisp 8 Hz CMD 0x88 tactical flash: bezel strobe + snapping FCS brackets + marching ordnance tape."""
        if (now - self._last_fx_ts) < 0.125:
            return False
        self._last_fx_ts = now

        w, h = canvas.size
        is_horiz = w > h
        draw = ImageDraw.Draw(canvas)
        hw = connection.is_connected and connection.supports_hw_fill_rect()
        _, pri, sec = _streak_theme(kill.streak)

        def _put(x: int, y: int, rw: int, rh: int, col: Tuple[int, int, int]) -> None:
            if rw <= 0 or rh <= 0:
                return
            draw.rectangle((x, y, x + rw - 1, y + rh - 1), fill=col)
            if hw:
                connection.fill_rect(x, y, rw, rh, col)

        ops = 0
        phase = int(now * 6.0) % 4  # Clean 6 Hz rhythmic pulse (bright flash <-> tactical ember)
        if phase != self._last_phase:
            self._last_phase = phase
            bright_on = phase in (0, 2)
            peak = phase == 0

            # 1) Bold Rhythmic Perimeter Bezel Flash (6 px) — catches peripheral vision cleanly!
            t = 6
            edge_col = _HYPE_CRIMSON if bright_on else _HYPE_DARK_RED
            _put(0, 0, w, t, edge_col)
            _put(0, h - t, w, t, edge_col)
            _put(0, t, t, h - 2 * t, edge_col)
            _put(w - t, t, t, h - 2 * t, edge_col)

            # High-contrast Gold/White Corner Flashes on peak beats
            if bright_on:
                c_col = _HYPE_WHITE if (peak and kill.streak >= 2) else _HYPE_GOLD
                arm = 32
                _put(0, 0, arm, t, c_col)
                _put(0, 0, t, arm, c_col)
                _put(w - arm, 0, arm, t, c_col)
                _put(w - t, 0, t, arm, c_col)
                _put(0, h - t, arm, t, c_col)
                _put(0, h - arm, t, arm, c_col)
                _put(w - arm, h - t, arm, t, c_col)
                _put(w - t, h - arm, t, arm, c_col)

            # 2) Snapping FCS Gun-Cam Lock-On Brackets around the Kill-X Crosshair!
            if not is_horiz:
                cx_e, cy_e = w // 2, 79
                # Clear previous bracket ring & draw tight (locked) vs wide (breathing) brackets
                out_r, in_r = 44, 36
            else:
                cx_e, cy_e = 93, 153
                out_r, in_r = 46, 38

            def _draw_fcs_brackets(rad: int, col: Tuple[int, int, int]) -> None:
                arm_b = 12
                bw = 3
                # TL
                _put(cx_e - rad, cy_e - rad, arm_b, bw, col)
                _put(cx_e - rad, cy_e - rad, bw, arm_b, col)
                # TR
                _put(cx_e + rad - arm_b, cy_e - rad, arm_b, bw, col)
                _put(cx_e + rad - bw, cy_e - rad, bw, arm_b, col)
                # BL
                _put(cx_e - rad, cy_e + rad - bw, arm_b, bw, col)
                _put(cx_e - rad, cy_e + rad - arm_b, bw, arm_b, col)
                # BR
                _put(cx_e + rad - arm_b, cy_e + rad - bw, arm_b, bw, col)
                _put(cx_e + rad - bw, cy_e + rad - arm_b, bw, arm_b, col)

            if bright_on:
                _draw_fcs_brackets(out_r, _HYPE_BG)
                _draw_fcs_brackets(in_r, _HYPE_WHITE if peak else pri)
            else:
                _draw_fcs_brackets(in_r, _HYPE_BG)
                _draw_fcs_brackets(out_r, sec)

            # 3) Target Plaque Pulsing Side Accent Rails (keeps the text steady while framing it!)
            rail_col = pri if bright_on else _HYPE_DARK_RED
            if not is_horiz:
                _put(16, 228, 4, 80, rail_col)
                _put(w - 20, 228, 4, 80, rail_col)
            else:
                _put(176, 124, 4, 62, rail_col)
                _put(w - 24, 124, 4, 62, rail_col)

            # 4) Marching Military Ordnance Hazard Blocks (Top & Bottom — delta-cached!)
            n_blk = 14 if is_horiz else 10
            margin_x = 14
            gap = 5
            blk_w = max(12, (w - 2 * margin_x - (n_blk - 1) * gap) // n_blk)
            sx = (w - (n_blk * blk_w + (n_blk - 1) * gap)) // 2
            top_y = 12
            bot_y = h - 22
            blk_h = 9
            palette = (pri, _HYPE_CRIMSON, (36, 14, 16), (36, 14, 16))

            if len(self._prev_top_tape) != n_blk:
                self._prev_top_tape = [(-1, -1, -1)] * n_blk
                self._prev_bot_tape = [(-1, -1, -1)] * n_blk

            for i in range(n_blk):
                bx = sx + i * (blk_w + gap)
                c_top = palette[(i - phase) % 4]
                c_bot = palette[(i + phase) % 4]
                if c_top != self._prev_top_tape[i]:
                    _put(bx, top_y, blk_w, blk_h, c_top)
                    self._prev_top_tape[i] = c_top
                if c_bot != self._prev_bot_tape[i]:
                    _put(bx, bot_y, blk_w, blk_h, c_bot)
                    self._prev_bot_tape[i] = c_bot

            ops += 1

        # 5) Smooth Depleting Laser-Fuse Countdown Bar
        bar_y = 280 if is_horiz else 434
        full_w = w - 36
        cur_w = max(0, min(full_w, int(round(full_w * max(0.0, min(1.0, remaining_ratio))))))
        cur_w = (cur_w // 4) * 4
        if cur_w != self._last_prog_w:
            if self._last_prog_w < 0:
                _put(18, bar_y, cur_w, 6, pri)
                if cur_w < full_w:
                    _put(18 + cur_w, bar_y, full_w - cur_w, 6, (34, 14, 16))
            elif cur_w < self._last_prog_w:
                _put(18 + cur_w, bar_y, self._last_prog_w - cur_w, 6, (34, 14, 16))
            else:
                _put(18, bar_y, cur_w, 6, pri)
            self._last_prog_w = cur_w
            ops += 1

        return ops > 0
