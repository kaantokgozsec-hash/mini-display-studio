"""100% passive War Thunder localhost:8111 telemetry client + phosphor-green radar scope isolator.

Anti-cheat safety:
- Reads ONLY Gaijin's official built-in localhost web API (http://127.0.0.1:8111).
- Uses standard passive Windows desktop compositor capture (mss) on a user-selected screen box.
- NEVER opens, inspects, hooks, or reads the War Thunder game process or memory.
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageGrab

from scenes.base import load_mono_font

logger = logging.getLogger("mini_display.warthunder")

WT_BASE_URL = "http://127.0.0.1:8111"


@dataclass(frozen=True)
class WtTelemetry:
    server_online: bool = False
    in_match: bool = False
    is_sim: bool = False
    army: str = "air"  # "air" | "tank" | "ship"
    vehicle_name: str = ""
    ias_kmh: int = 0
    tas_kmh: int = 0
    mach: float = 0.0
    alt_m: int = 0
    climb_ms: float = 0.0
    g_load: float = 1.0
    aoa_deg: float = 0.0
    heading_deg: int = 0
    throttle_pct: int = 0
    wep_active: bool = False
    fuel_pct: int = 0
    fuel_kg: float = 0.0
    oil_temp_c: int = 0
    water_temp_c: int = 0
    gear_pct: int = 0
    flaps_pct: int = 0
    airbrake_pct: int = 0
    # Ground vehicle telemetry (from /indicators when army == "tank")
    ground_speed_kmh: int = 0
    rpm: int = 0
    tank_gear: int = 0  # <0 reverse, 0 neutral, >0 forward
    cruise_control: int = 0  # -1 rev CC, 0 off, 1..3 forward CC
    stabilizer: bool = False
    first_stage_ammo: int = -1  # -1 if vehicle has no first-stage rack
    first_stage_ammo_max: int = 0
    ammo_state: str = ""  # "" | "full" | "ok" | "low" | "empty" | "restock" | "fired"
    crew_current: int = 0
    crew_total: int = 0
    driver_state: int = 0  # 0=ok, 1=knocked out, 2=replacing
    gunner_state: int = 0  # 0=ok, 1=knocked out, 2=replacing
    lws_active: bool = False
    ircm_active: bool = False


@dataclass(frozen=True)
class WtMapObject:
    obj_type: str
    icon: str
    color_rgb: Tuple[int, int, int]
    x: float
    y: float
    dx: float = 0.0
    dy: float = 0.0
    sx: Optional[float] = None
    sy: Optional[float] = None
    ex: Optional[float] = None
    ey: Optional[float] = None
    blink: int = 0


@dataclass(frozen=True)
class WtMapSnapshot:
    valid: bool = False
    is_sim: bool = False
    map_generation: int = -1
    map_min: Tuple[float, float] = (0.0, 0.0)
    map_max: Tuple[float, float] = (4096.0, 4096.0)
    grid_steps: Tuple[float, float] = (250.0, 250.0)
    grid_zero: Tuple[float, float] = (0.0, 4096.0)
    objects: Tuple[WtMapObject, ...] = field(default_factory=tuple)
    player_x: Optional[float] = None
    player_y: Optional[float] = None
    player_heading_deg: Optional[int] = None
    player_grid: str = "--"
    grid_step_m: int = 0
    zone_crop: Tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    map_image: Optional[Image.Image] = None


def _clean_vehicle_name(raw: str, army: str = "air") -> str:
    if not raw:
        return "TANK" if army == "tank" else "AIRCRAFT"
    s = raw.strip().split("/")[-1].replace("_", " ").replace("-", " ")
    # Strip common nation prefixes on ground vehicles (e.g. "germ_leopard_2a7v" -> "LEOPARD 2A7V")
    parts = s.split()
    if len(parts) >= 2 and parts[0].lower() in (
        "us", "ussr", "germ", "uk", "jp", "cn", "it", "fr", "sw", "il",
    ):
        s = " ".join(parts[1:])
    # Compact long internal IDs cleanly (e.g. "f 16c block 50" -> "F-16C BLK50")
    s = s.upper().replace("BLOCK ", "BLK")
    tokens = s.split()
    if len(tokens) >= 2 and len(tokens[0]) <= 3 and tokens[1][0].isdigit():
        s = f"{tokens[0]}-{tokens[1]}" + (" " + " ".join(tokens[2:]) if len(tokens) > 2 else "")
    return s[:16]


def _get_float(d: Dict[str, Any], *keys: str, default: float = 0.0) -> float:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                pass
    return default


def _parse_rgb_color(obj: Dict[str, Any]) -> Tuple[int, int, int]:
    arr = obj.get("color[]")
    if isinstance(arr, (list, tuple)) and len(arr) >= 3:
        try:
            return (
                max(0, min(255, int(arr[0]))),
                max(0, min(255, int(arr[1]))),
                max(0, min(255, int(arr[2]))),
            )
        except (TypeError, ValueError):
            pass
    raw = obj.get("color")
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            return (
                max(0, min(255, int(raw[0]))),
                max(0, min(255, int(raw[1]))),
                max(0, min(255, int(raw[2]))),
            )
        except (TypeError, ValueError):
            pass
    if isinstance(raw, str):
        s = raw.strip().lstrip("#")
        if len(s) >= 6:
            try:
                return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            except ValueError:
                pass
    return (210, 230, 220)


def _compute_grid_square(
    nx: float,
    ny: float,
    map_min: Tuple[float, float],
    map_max: Tuple[float, float],
    grid_zero: Tuple[float, float],
    grid_steps: Tuple[float, float],
) -> str:
    sx, sy = abs(grid_steps[0]), abs(grid_steps[1])
    span_x = map_max[0] - map_min[0]
    span_y = map_max[1] - map_min[1]
    if sx <= 1.0 or sy <= 1.0 or span_x <= 1.0 or span_y <= 1.0:
        return "--"
    wx = map_min[0] + nx * span_x
    # Detect whether grid_zero[1] is at top (map_max[1]) or bottom (map_min[1])
    if abs(grid_zero[1] - map_max[1]) <= abs(grid_zero[1] - map_min[1]):
        wy = map_max[1] - ny * span_y
        row_idx = int(math.floor((grid_zero[1] - wy) / sy))
    else:
        wy = map_min[1] + ny * span_y
        row_idx = int(math.floor((wy - grid_zero[1]) / sy))
    col_idx = int(math.floor((wx - grid_zero[0]) / sx)) + 1
    if 0 <= row_idx < 26 and 1 <= col_idx <= 99:
        return f"{chr(ord('A') + row_idx)}{col_idx}"
    return "--"


def _compute_battle_zone_crop(objects: List[WtMapObject]) -> Tuple[float, float, float, float]:
    """Compute a static square crop box tightly framing active ground spawns & capture zones."""
    anchors: List[Tuple[float, float]] = []
    for o in objects:
        ot = o.obj_type.lower()
        ic = o.icon.lower()
        if (
            "capture_zone" in ot
            or "capture_zone" in ic
            or "respawn_base_tank" in ot
            or "defending_point" in ot
        ):
            anchors.append((o.x, o.y))
    if len(anchors) < 2:
        for o in objects:
            if o.obj_type.lower() in ("ground_model",) or o.icon == "Player":
                anchors.append((o.x, o.y))
    if len(anchors) < 2:
        return (0.0, 0.0, 1.0, 1.0)

    xs = [p[0] for p in anchors]
    ys = [p[1] for p in anchors]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    span = max(max_x - min_x, max_y - min_y) + 0.24
    span = max(0.42, min(1.0, span))
    if span >= 0.88:
        return (0.0, 0.0, 1.0, 1.0)

    half = span * 0.5
    x1 = max(0.0, min(1.0 - span, cx - half))
    y1 = max(0.0, min(1.0 - span, cy - half))
    return (round(x1, 3), round(y1, 3), round(x1 + span, 3), round(y1 + span, 3))


class WarThunderTelemetryClient:
    """Polls Gaijin's official http://127.0.0.1:8111/state & /indicators endpoints."""

    def __init__(self, base_url: str = WT_BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self._last_poll_ts: float = 0.0
        self._cached: WtTelemetry = WtTelemetry()
        self._ammo_vehicle: str = ""
        self._ammo_max: int = 0
        self._ammo_prev: int = -1
        self._ammo_event: str = ""
        self._ammo_event_until: float = 0.0

    def _fetch_json(self, endpoint: str, timeout: float = 0.16) -> Optional[Dict[str, Any]]:
        req = urllib.request.Request(
            f"{self.base_url}{endpoint}",
            headers={"User-Agent": "MiniDisplayStudio/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    def poll(self, *, force: bool = False) -> WtTelemetry:
        now = time.monotonic()
        # Low-CPU adaptive interval: 2.5s when game is closed, 0.22s (~4.5 Hz) when in match!
        interval = 0.22 if self._cached.in_match else (1.0 if self._cached.server_online else 2.5)
        if not force and (now - self._last_poll_ts) < interval:
            return self._cached
        self._last_poll_ts = now

        ind = self._fetch_json("/indicators")
        if ind is None:
            self._ammo_vehicle = ""
            self._ammo_max = 0
            self._ammo_prev = -1
            self._ammo_event = ""
            self._cached = WtTelemetry(server_online=False, in_match=False)
            return self._cached

        ind_valid = bool(ind.get("valid", False))
        st = self._fetch_json("/state") if ind_valid else None
        st_valid = bool(st and st.get("valid", False))

        if not ind_valid and not st_valid:
            self._ammo_vehicle = ""
            self._ammo_max = 0
            self._ammo_prev = -1
            self._ammo_event = ""
            self._cached = WtTelemetry(server_online=True, in_match=False)
            return self._cached

        st = st or {}
        raw_army = str(ind.get("army") or "").strip().lower()
        if raw_army in ("tank", "air", "ship"):
            army = raw_army
        elif any(
            k in ind
            for k in ("first_stage_ammo", "cruise_control", "stabilizer", "driver_state", "crew_total")
        ):
            army = "tank"
        else:
            army = "air"

        ias = int(round(_get_float(st, "IAS, km/h", default=_get_float(ind, "speed") * 3.6)))
        tas = int(round(_get_float(st, "TAS, km/h", default=ias)))
        mach = _get_float(st, "M", default=_get_float(ind, "mach"))
        alt_m = int(round(_get_float(st, "H, m", default=_get_float(ind, "altitude_10k", "altitude_hour"))))
        climb_ms = _get_float(st, "Vy, m/s", default=_get_float(ind, "vario"))
        g_load = _get_float(st, "Ny", default=_get_float(ind, "g_meter", default=1.0))
        aoa = _get_float(st, "AoA, deg", default=_get_float(ind, "aoa"))
        heading = int(round(_get_float(ind, "compass", "compass1", default=0.0))) % 360

        thr = int(round(_get_float(st, "throttle 1, %", default=_get_float(ind, "throttle") * 100.0)))
        # War Thunder reports WEP as throttle > 100%
        wep = thr > 100

        mfuel = _get_float(st, "Mfuel, kg")
        mfuel0 = _get_float(st, "Mfuel0, kg")
        if mfuel0 > 0:
            fuel_pct = max(0, min(100, int(round((mfuel / mfuel0) * 100.0))))
        else:
            fuel_pct = max(0, min(100, int(round(_get_float(ind, "fuel") * 100.0))))

        oil_c = int(round(_get_float(st, "oil temp 1, C", default=_get_float(ind, "oil_temperature"))))
        water_c = int(round(_get_float(st, "water temp 1, C", default=_get_float(ind, "water_temperature"))))
        gear_pct = int(round(_get_float(st, "gear, %", default=_get_float(ind, "gears") * 100.0)))
        flaps_pct = int(round(_get_float(st, "flaps, %", default=_get_float(ind, "flaps") * 100.0)))
        airbrake_pct = int(round(_get_float(st, "airbrake, %", default=_get_float(ind, "airbrake") * 100.0)))

        # Ground vehicle metrics (in WT /indicators, tank `speed` is km/h and `gear` is offset by `gear_neutral`!)
        raw_spd = _get_float(ind, "speed", default=0.0)
        raw_gear = _get_float(ind, "gear", default=0.0)
        if "gear_neutral" in ind and ind["gear_neutral"] is not None:
            gear_neutral = _get_float(ind, "gear_neutral", default=0.0)
            tank_gear = int(round(raw_gear - gear_neutral))
        else:
            tank_gear = int(round(raw_gear))
        # Clamp parked -1.0..+1.0 km/h sensor jitter cleanly to 0 in neutral
        if army == "tank" and tank_gear == 0 and abs(raw_spd) <= 1.2:
            ground_spd = 0
        else:
            ground_spd = int(round(abs(raw_spd))) if army == "tank" else ias
        rpm = int(round(_get_float(ind, "rpm", default=_get_float(st, "RPM 1", default=0.0))))
        cruise_ctrl = int(round(_get_float(ind, "cruise_control", default=0.0)))
        stab = _get_float(ind, "stabilizer", default=0.0) > 0.5
        if "first_stage_ammo" in ind and ind["first_stage_ammo"] is not None:
            try:
                first_stage = int(round(float(ind["first_stage_ammo"])))
            except (TypeError, ValueError):
                first_stage = -1
        else:
            first_stage = -1
        crew_cur = int(round(_get_float(ind, "crew_current", default=0.0)))
        crew_tot = int(round(_get_float(ind, "crew_total", default=0.0)))
        driver_st = int(round(_get_float(ind, "driver_state", default=0.0)))
        gunner_st = int(round(_get_float(ind, "gunner_state", default=0.0)))
        lws = _get_float(ind, "lws", default=0.0) > 0.5
        ircm = _get_float(ind, "ircm", default=0.0) > 0.5

        veh = _clean_vehicle_name(str(ind.get("type") or ""), army=army)

        # Factual first-stage ready-rack load tracking (handles ammo-type jumps cleanly without false RELOADING)
        if veh != self._ammo_vehicle:
            self._ammo_vehicle = veh
            self._ammo_max = max(0, first_stage)
            self._ammo_prev = first_stage
            self._ammo_event = ""
            self._ammo_event_until = 0.0
        elif first_stage >= 0:
            if first_stage > self._ammo_max:
                self._ammo_max = first_stage
            if self._ammo_prev >= 0:
                delta = first_stage - self._ammo_prev
                if delta in (-1, -2):
                    # Real shot fired -> show RELOADING pulse (zero guessed countdown seconds)
                    self._ammo_event = "fired"
                    self._ammo_event_until = now + 4.5
                elif delta < -2:
                    # Large jump (e.g. switched shell rack / loadout) -> recalibrate max cleanly, no fake reload
                    self._ammo_max = max(first_stage, 1)
                    self._ammo_event = ""
                elif delta in (1, 2):
                    self._ammo_event = "restock"
                    self._ammo_event_until = now + 2.5
                elif delta > 2:
                    self._ammo_max = max(self._ammo_max, first_stage)
                    self._ammo_event = ""
            self._ammo_prev = first_stage

        ammo_state = ""
        if first_stage >= 0:
            if self._ammo_event and now < self._ammo_event_until:
                ammo_state = self._ammo_event
            elif first_stage == 0 and self._ammo_max > 0:
                ammo_state = "empty"
            elif self._ammo_max > 0 and (first_stage / self._ammo_max) <= 0.28:
                ammo_state = "low"
            elif self._ammo_max > 0 and first_stage >= self._ammo_max:
                ammo_state = "full"
            else:
                ammo_state = "ok"

        self._cached = WtTelemetry(
            server_online=True,
            in_match=True,
            is_sim=False,
            army=army,
            vehicle_name=veh,
            ias_kmh=ias,
            tas_kmh=tas,
            mach=mach,
            alt_m=alt_m,
            climb_ms=climb_ms,
            g_load=g_load,
            aoa_deg=aoa,
            heading_deg=heading,
            throttle_pct=thr,
            wep_active=wep,
            fuel_pct=fuel_pct,
            fuel_kg=mfuel,
            oil_temp_c=oil_c,
            water_temp_c=water_c,
            gear_pct=gear_pct,
            flaps_pct=flaps_pct,
            airbrake_pct=airbrake_pct,
            ground_speed_kmh=ground_spd,
            rpm=rpm,
            tank_gear=tank_gear,
            cruise_control=cruise_ctrl,
            stabilizer=stab,
            first_stage_ammo=first_stage,
            first_stage_ammo_max=self._ammo_max,
            ammo_state=ammo_state,
            crew_current=crew_cur,
            crew_total=crew_tot,
            driver_state=driver_st,
            gunner_state=gunner_st,
            lws_active=lws,
            ircm_active=ircm,
        )
        return self._cached

    @staticmethod
    def simulated_telemetry(now: float) -> WtTelemetry:
        """Realistic simulated F-16C telemetry for live MFD preview out of match."""
        ias = int(round(845 + 38 * math.sin(now * 0.45)))
        mach = round(0.76 + 0.05 * math.sin(now * 0.45), 2)
        alt = int(round(4620 + 180 * math.sin(now * 0.30)))
        climb = round(18.5 * math.cos(now * 0.30), 1)
        g = round(1.2 + 2.4 * max(0.0, math.sin(now * 0.7)), 1)
        aoa = round(3.8 + 4.1 * max(0.0, math.sin(now * 0.7)), 1)
        hdg = int(round((245 + 18 * math.sin(now * 0.25)) % 360))
        thr = 110 if math.sin(now * 0.4) > 0.2 else 96
        return WtTelemetry(
            server_online=False,
            in_match=False,
            is_sim=True,
            army="air",
            vehicle_name="F-16C BLK50",
            ias_kmh=ias,
            tas_kmh=ias + 92,
            mach=mach,
            alt_m=alt,
            climb_ms=climb,
            g_load=g,
            aoa_deg=aoa,
            heading_deg=hdg,
            throttle_pct=thr,
            wep_active=thr > 100,
            fuel_pct=68,
            fuel_kg=2140.0,
            oil_temp_c=94,
            water_temp_c=102,
            gear_pct=0,
            flaps_pct=0,
            airbrake_pct=0,
        )

    @staticmethod
    def simulated_ground_telemetry(now: float) -> WtTelemetry:
        """Realistic simulated Leopard 2A7V Ground RB telemetry for Map MFD preview out of match."""
        spd = int(round(44 + 14 * math.sin(now * 0.4)))
        rpm = int(round(1950 + 380 * math.sin(now * 0.4)))
        gear = max(1, min(7, 3 + int(spd // 12)))
        hdg = int(round((54 + 28 * math.sin(now * 0.22)) % 360))
        return WtTelemetry(
            server_online=False,
            in_match=False,
            is_sim=True,
            army="tank",
            vehicle_name="LEOPARD 2A7V",
            heading_deg=hdg,
            ground_speed_kmh=spd,
            rpm=rpm,
            tank_gear=gear,
            cruise_control=2,
            stabilizer=True,
            first_stage_ammo=12,
            first_stage_ammo_max=15,
            ammo_state="ok",
            crew_current=3,
            crew_total=3,
            lws_active=(int(now // 6) % 3 == 2),
        )


def _generate_sim_map_image(size: int = 320) -> Image.Image:
    """Create a dark tactical Ground RB terrain image for out-of-match Map MFD preview."""
    img = Image.new("RGB", (size, size), (14, 24, 17))
    draw = ImageDraw.Draw(img)

    # Subtle elevation patches (dark olive/forest military topo style)
    draw.polygon([(0, 0), (140, 0), (110, 95), (0, 120)], fill=(19, 32, 22))
    draw.polygon([(195, 200), (320, 165), (320, 320), (150, 320)], fill=(18, 30, 21))
    draw.ellipse((45, 160, 175, 275), fill=(21, 35, 24))
    draw.ellipse((195, 28, 300, 130), fill=(17, 29, 20))

    # River cutting gently through upper-left to lower-right
    river = [(0, 238), (62, 225), (120, 198), (186, 178), (248, 135), (320, 95)]
    draw.line(river, fill=(14, 34, 46), width=16)
    draw.line(river, fill=(20, 48, 64), width=8)

    # Main road network & town blocks near center cap (B)
    roads = [
        [(20, 45), (112, 96), (162, 158), (225, 222), (298, 275)],
        [(36, 285), (115, 212), (162, 158), (235, 92), (292, 34)],
        [(112, 96), (235, 92)],
        [(115, 212), (225, 222)],
    ]
    for r in roads:
        draw.line(r, fill=(44, 52, 42), width=3)

    # Small urban building footprints near center cap B
    for bx, by, bw, bh in (
        (134, 136, 12, 8),
        (152, 128, 14, 7),
        (174, 142, 10, 12),
        (140, 168, 13, 8),
        (168, 172, 11, 9),
        (184, 162, 8, 13),
    ):
        draw.rectangle((bx, by, bx + bw, by + bh), fill=(36, 46, 38), outline=(56, 68, 56))

    return img


class WarThunderMapClient:
    """Polls Gaijin's official /map_info.json, /map_obj.json, and caches /map.img per map_generation."""

    def __init__(self, base_url: str = WT_BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self._last_info_ts: float = 0.0
        self._last_obj_ts: float = 0.0
        self._map_gen: int = -1
        self._map_img: Optional[Image.Image] = None
        self._map_min: Tuple[float, float] = (0.0, 0.0)
        self._map_max: Tuple[float, float] = (4096.0, 4096.0)
        self._grid_steps: Tuple[float, float] = (250.0, 250.0)
        self._grid_zero: Tuple[float, float] = (0.0, 4096.0)
        self._info_valid: bool = False
        self._locked_zone_crop: Optional[Tuple[float, float, float, float]] = None
        self._cached: WtMapSnapshot = WtMapSnapshot()
        self._sim_base_img: Optional[Image.Image] = None

    def _fetch_json(self, endpoint: str, timeout: float = 0.18) -> Optional[Any]:
        req = urllib.request.Request(
            f"{self.base_url}{endpoint}",
            headers={"User-Agent": "MiniDisplayStudio/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    def _fetch_map_image(self, gen: int, timeout: float = 0.9) -> Optional[Image.Image]:
        req = urllib.request.Request(
            f"{self.base_url}/map.img?gen={gen}",
            headers={"User-Agent": "MiniDisplayStudio/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                data = resp.read()
                img = Image.open(io.BytesIO(data)).convert("RGB")
                # Subtle dark military contrast tune so icons & phosphor markers pop cleanly
                img = ImageEnhance.Brightness(img).enhance(0.76)
                img = ImageEnhance.Contrast(img).enhance(1.12)
                return img
        except Exception as exc:  # noqa: BLE001
            logger.debug("WT /map.img fetch failed: %s", exc)
            return None

    def reset(self) -> None:
        self._map_gen = -1
        self._map_img = None
        self._info_valid = False
        self._locked_zone_crop = None
        self._cached = WtMapSnapshot()

    def poll(self, *, force: bool = False) -> WtMapSnapshot:
        now = time.monotonic()

        # 1) Refresh /map_info.json every ~1.0s (or immediately when forced / invalid)
        if force or not self._info_valid or (now - self._last_info_ts) >= 1.0:
            self._last_info_ts = now
            info = self._fetch_json("/map_info.json")
            if isinstance(info, dict) and info.get("valid", False):
                self._info_valid = True
                gen = int(_get_float(info, "map_generation", default=0.0))
                mmin = info.get("map_min") or [0.0, 0.0]
                mmax = info.get("map_max") or [4096.0, 4096.0]
                gsteps = info.get("grid_steps") or [250.0, 250.0]
                gzero = info.get("grid_zero") or [mmin[0], mmax[1]]
                try:
                    self._map_min = (float(mmin[0]), float(mmin[1]))
                    self._map_max = (float(mmax[0]), float(mmax[1]))
                    self._grid_steps = (float(gsteps[0]), float(gsteps[1]))
                    self._grid_zero = (float(gzero[0]), float(gzero[1]))
                except (TypeError, ValueError, IndexError):
                    pass

                if gen != self._map_gen or self._map_img is None:
                    fetched = self._fetch_map_image(gen)
                    if fetched is not None:
                        self._map_img = fetched
                        self._map_gen = gen
                        self._locked_zone_crop = None
            else:
                # Test Drive / some missions return map_info valid=false even while map_obj & map.img work!
                self._info_valid = False
                if self._map_img is None:
                    fetched = self._fetch_map_image(0)
                    if fetched is not None and fetched.width >= 32 and fetched.height >= 32:
                        self._map_img = fetched
                        self._map_gen = 0

        # 2) Refresh /map_obj.json at ~4.5 Hz (works even when map_info.json says valid=false in Test Drive!)
        if not force and (now - self._last_obj_ts) < 0.22 and self._cached.valid:
            return self._cached
        self._last_obj_ts = now

        raw_objs = self._fetch_json("/map_obj.json")
        if not isinstance(raw_objs, list) or (not raw_objs and not self._info_valid):
            if not self._info_valid:
                self._cached = WtMapSnapshot(valid=False)
            return self._cached

        parsed: List[WtMapObject] = []
        px: Optional[float] = None
        py: Optional[float] = None
        phdg: Optional[int] = None

        for item in raw_objs:
            if not isinstance(item, dict):
                continue
            otype = str(item.get("type") or "")
            icon = str(item.get("icon") or "")
            col = _parse_rgb_color(item)
            blink = int(_get_float(item, "blink", default=0.0))

            if "sx" in item and "sy" in item and "ex" in item and "ey" in item:
                sx = _get_float(item, "sx")
                sy = _get_float(item, "sy")
                ex = _get_float(item, "ex")
                ey = _get_float(item, "ey")
                parsed.append(
                    WtMapObject(
                        obj_type=otype,
                        icon=icon,
                        color_rgb=col,
                        x=0.5 * (sx + ex),
                        y=0.5 * (sy + ey),
                        sx=sx,
                        sy=sy,
                        ex=ex,
                        ey=ey,
                        blink=blink,
                    )
                )
                continue

            if "x" not in item or "y" not in item:
                continue
            x = _get_float(item, "x")
            y = _get_float(item, "y")
            dx = _get_float(item, "dx")
            dy = _get_float(item, "dy")
            parsed.append(
                WtMapObject(
                    obj_type=otype,
                    icon=icon,
                    color_rgb=col,
                    x=x,
                    y=y,
                    dx=dx,
                    dy=dy,
                    blink=blink,
                )
            )
            if icon == "Player":
                px, py = x, y
                if abs(dx) > 1e-4 or abs(dy) > 1e-4:
                    phdg = int(round(math.degrees(math.atan2(dx, -dy)))) % 360

        # Lock static battle-zone crop once spawns / cap points / units appear (never pans per frame!)
        if self._locked_zone_crop is None and parsed:
            has_anchors = any(
                "capture_zone" in o.obj_type.lower()
                or "respawn_base_tank" in o.obj_type.lower()
                or o.obj_type.lower() == "ground_model"
                for o in parsed
            )
            if has_anchors and len(parsed) >= 2:
                self._locked_zone_crop = _compute_battle_zone_crop(parsed)

        zone_crop = self._locked_zone_crop or (0.0, 0.0, 1.0, 1.0)
        pgrid = (
            _compute_grid_square(
                px, py, self._map_min, self._map_max, self._grid_zero, self._grid_steps
            )
            if (self._info_valid and px is not None and py is not None)
            else "--"
        )
        gstep = (
            int(round(abs(self._grid_steps[0])))
            if (self._info_valid and abs(self._grid_steps[0]) > 1.0)
            else 0
        )

        self._cached = WtMapSnapshot(
            valid=True,
            is_sim=False,
            map_generation=self._map_gen,
            map_min=self._map_min,
            map_max=self._map_max,
            grid_steps=self._grid_steps,
            grid_zero=self._grid_zero,
            objects=tuple(parsed),
            player_x=px,
            player_y=py,
            player_heading_deg=phdg,
            player_grid=pgrid,
            grid_step_m=gstep,
            zone_crop=zone_crop,
            map_image=self._map_img,
        )
        return self._cached

    def simulated_map(self, now: float) -> WtMapSnapshot:
        """Realistic animated Ground RB tactical map for out-of-match preview."""
        if self._sim_base_img is None:
            self._sim_base_img = _generate_sim_map_image(320)

        # Player tank slowly advancing toward cap B
        t = now * 0.25
        px = 0.34 + 0.06 * math.sin(t)
        py = 0.62 - 0.05 * math.cos(t * 0.8)
        hdg_rad = math.radians(54 + 28 * math.sin(now * 0.22))
        dx = math.sin(hdg_rad)
        dy = -math.cos(hdg_rad)
        phdg = int(round(math.degrees(math.atan2(dx, -dy)))) % 360

        objs = (
            # Spawns
            WtMapObject("respawn_base_tank", "respawn_base_tank", (52, 148, 255), 0.16, 0.82),
            WtMapObject("respawn_base_tank", "respawn_base_tank", (255, 68, 72), 0.84, 0.18),
            # Capture Zones A (Friendly), B (Contested/blinking), C (Enemy)
            WtMapObject("capture_zone", "capture_zone", (48, 152, 255), 0.28, 0.30, blink=0),
            WtMapObject("capture_zone", "capture_zone", (245, 245, 245), 0.51, 0.50, blink=1),
            WtMapObject("capture_zone", "capture_zone", (255, 72, 72), 0.74, 0.68, blink=0),
            # Teammates (blue) + Squadmate (bright green)
            WtMapObject("ground_model", "MediumTank", (64, 168, 255), 0.26, 0.42),
            WtMapObject("ground_model", "HeavyTank", (64, 168, 255), 0.46 + 0.02 * math.sin(t), 0.58),
            WtMapObject("ground_model", "SPAA", (64, 168, 255), 0.21, 0.75),
            WtMapObject("ground_model", "MediumTank", (62, 255, 132), 0.40 + 0.03 * math.cos(t), 0.64),
            # Scouted / spotted enemies (red)
            WtMapObject("ground_model", "MediumTank", (255, 68, 68), 0.60 - 0.02 * math.sin(t), 0.44),
            WtMapObject("ground_model", "TankDestroyer", (255, 68, 68), 0.70, 0.36),
            # Player
            WtMapObject("ground_model", "Player", (255, 224, 64), px, py, dx=dx, dy=dy),
        )
        mmin = (-1125.0, -1125.0)
        mmax = (1125.0, 1125.0)
        gsteps = (225.0, 225.0)
        gzero = (-1125.0, 1125.0)
        pgrid = _compute_grid_square(px, py, mmin, mmax, gzero, gsteps)

        return WtMapSnapshot(
            valid=True,
            is_sim=True,
            map_generation=99999,
            map_min=mmin,
            map_max=mmax,
            grid_steps=gsteps,
            grid_zero=gzero,
            objects=objs,
            player_x=px,
            player_y=py,
            player_heading_deg=phdg,
            player_grid=pgrid,
            grid_step_m=225,
            zone_crop=(0.08, 0.08, 0.92, 0.92),
            map_image=self._sim_base_img,
        )


class RadarScopeIsolator:
    """Thread-safe passive desktop cropper that isolates phosphor HUD pixels on pure black."""

    def __init__(self) -> None:
        self._tls = threading.local()
        # mss handles are per-thread (GDI DCs); track all of them so shutdown can release every one
        self._all_lock = threading.Lock()
        self._all_scts: List[Any] = []

    def _get_sct(self):
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            import mss

            sct = mss.MSS()
            self._tls.sct = sct
            with self._all_lock:
                self._all_scts.append(sct)
        return sct

    @staticmethod
    def _close_sct(sct: Any) -> None:
        try:
            sct.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        """Close the calling thread's capture handle (used to recover after a capture error)."""
        sct = getattr(self._tls, "sct", None)
        if sct is not None:
            self._tls.sct = None
            with self._all_lock:
                if sct in self._all_scts:
                    self._all_scts.remove(sct)
            self._close_sct(sct)

    def close_all(self) -> None:
        """Release capture handles created by every thread (call on shutdown)."""
        with self._all_lock:
            scts, self._all_scts = self._all_scts, []
        for sct in scts:
            self._close_sct(sct)
        self._tls = threading.local()

    def capture_raw(self, x: int, y: int, w: int, h: int) -> Optional[np.ndarray]:
        """Passively capture `(x, y, w, h)` from Windows desktop as RGB uint8 array."""
        lx, ly, lw, lh = max(0, int(x)), max(0, int(y)), max(32, int(w)), max(32, int(h))
        try:
            sct = self._get_sct()
            shot = sct.grab({"left": lx, "top": ly, "width": lw, "height": lh})
            bgra = np.asarray(shot, dtype=np.uint8)
            return bgra[:, :, 2::-1].copy()
        except Exception:  # noqa: BLE001
            self.close()
            try:
                img = ImageGrab.grab(bbox=(lx, ly, lx + lw, ly + lh))
                return np.asarray(img.convert("RGB"), dtype=np.uint8)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Desktop radar capture unavailable: %s", exc)
                return None

    def capture_full_primary(self) -> Optional[Tuple[np.ndarray, int, int]]:
        """Passively capture the primary monitor as `(rgb_uint8, origin_x, origin_y)` for region picking."""
        try:
            sct = self._get_sct()
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
            bgra = np.asarray(shot, dtype=np.uint8)
            return bgra[:, :, 2::-1].copy(), int(mon["left"]), int(mon["top"])
        except Exception:  # noqa: BLE001
            self.close()
            try:
                img = ImageGrab.grab()
                return np.asarray(img.convert("RGB"), dtype=np.uint8), 0, 0
            except Exception as exc:  # noqa: BLE001
                logger.debug("Full desktop capture unavailable: %s", exc)
                return None

    @staticmethod
    def _local_box_mean(channel_u8: np.ndarray, radius: int = 6) -> np.ndarray:
        """Ultra-fast C-backed local background estimate (~0.3ms) to reject broad green terrain."""
        blurred = Image.fromarray(channel_u8, mode="L").filter(ImageFilter.BoxBlur(radius))
        return np.asarray(blurred, dtype=np.int16)

    @staticmethod
    def isolate_hud_pixels(
        rgb: np.ndarray,
        *,
        color_mode: str = "green",
        threshold: int = 38,
    ) -> np.ndarray:
        """Strip sky, clouds, AND green ground/forests while preserving thin tracked/TWS radar targets."""
        mode = color_mode.strip().lower()
        if mode == "raw":
            return rgb

        r = rgb[:, :, 0].astype(np.int16)
        g = rgb[:, :, 1].astype(np.int16)
        b = rgb[:, :, 2].astype(np.int16)
        thr = max(12, min(140, int(threshold)))

        out = np.zeros_like(rgb, dtype=np.uint8)

        if mode == "green":
            # Green dominance over R & B
            dom = g - np.maximum(r, b)
            # Local high-pass contrast: broad green grass/trees have small (g - local_bg),
            # while thin glowing radar lines, lock boxes & tracked target bars spike sharply!
            bg_g = RadarScopeIsolator._local_box_mean(rgb[:, :, 1], radius=6)
            bg_dom = RadarScopeIsolator._local_box_mean(
                np.clip(dom, 0, 255).astype(np.uint8), radius=6
            )
            local_g_spike = g - bg_g
            local_dom_spike = dom - bg_dom

            # Gate 1: Emissive phosphor green (rejects dark/olive grass & trees where g < 155)
            emissive_mask = (g >= 155) & (dom > thr) & (
                (g >= 195) | (local_g_spike >= 18) | (local_dom_spike >= 16)
            )
            # Gate 2: Bright/whitish-green tracked targets & lock boxes over bright clouds/sky
            # (Over bright clouds, R & B rise toward 190-220 so dom drops, while G is near 255)
            bright_track_mask = (
                (g >= 218)
                & (dom >= max(14, int(thr * 0.42)))
                & ((local_dom_spike >= 10) | (dom >= max(24, int(thr * 0.72))))
            )
            # Gate 3: Fine 1px dim-ish radar grid/ticks over dark backgrounds (strong local spike)
            fine_line_mask = (
                (g >= 118)
                & (dom > max(26, int(thr * 0.85)))
                & (local_g_spike >= 26)
                & (local_dom_spike >= 22)
            )

            mask = emissive_mask | bright_track_mask | fine_line_mask
            if mask.any():
                # Boost crispness so thin TWS/STT tracked boxes & target bars glow brightly
                strength = np.clip(
                    (dom - thr * 0.35) * 2.1 + (g - 110) * 1.05 + np.maximum(0, local_g_spike) * 0.9,
                    95,
                    255,
                ).astype(np.uint8)
                s_m = strength[mask].astype(np.uint16)
                out[mask, 0] = (s_m * 32 // 255).astype(np.uint8)
                out[mask, 1] = np.clip(s_m + 45, 0, 255).astype(np.uint8)
                out[mask, 2] = (s_m * 102 // 255).astype(np.uint8)

            # Preserve bright cyan-white tracked/IFF highlight cues inside the radar scope
            gb_min = np.minimum(g, b)
            cyan_dom = gb_min - r
            cyan_mask = (~mask) & (gb_min >= 185) & (cyan_dom >= max(28, int(thr * 0.85)))
            if cyan_mask.any():
                out[cyan_mask, 0] = 95
                out[cyan_mask, 1] = 255
                out[cyan_mask, 2] = 230

            # Preserve bright red/orange missile, lock, or threat cues inside scope (rejects brown dirt)
            red_dom = r - np.maximum(g, b)
            red_mask = (~mask) & (r >= 180) & (red_dom >= max(42, int(thr + 14)))
            if red_mask.any():
                out[red_mask, 0] = 255
                out[red_mask, 1] = 68
                out[red_mask, 2] = 68

            # Preserve bright yellow/amber tracked-target or warning symbols (high R & G, low B)
            rg_min = np.minimum(r, g)
            amb_dom = rg_min - b
            amb_mask = (~mask) & (~red_mask) & (rg_min >= 195) & (amb_dom >= max(58, int(thr + 24)))
            if amb_mask.any():
                out[amb_mask, 0] = 255
                out[amb_mask, 1] = 212
                out[amb_mask, 2] = 52

        elif mode == "cyan":
            gb_min = np.minimum(g, b)
            dom = gb_min - r
            bg_gb = RadarScopeIsolator._local_box_mean(np.minimum(rgb[:, :, 1], rgb[:, :, 2]), radius=6)
            spike = gb_min - bg_gb
            mask = ((gb_min >= 145) & (dom > thr) & ((gb_min >= 195) | (spike >= 18))) | (
                (gb_min >= 220) & (dom >= max(14, int(thr * 0.45)))
            )
            strength = np.clip((dom - thr * 0.4) * 2.4 + 90, 95, 255).astype(np.uint8)
            out[mask, 0] = (strength[mask].astype(np.uint16) * 26 // 255).astype(np.uint8)
            out[mask, 1] = strength[mask]
            out[mask, 2] = 255

        elif mode == "amber":
            dom = np.minimum(r, g + 35) - b
            bg_r = RadarScopeIsolator._local_box_mean(rgb[:, :, 0], radius=6)
            spike = r - bg_r
            mask = (r >= 165) & (g >= 105) & (dom > thr) & ((r >= 210) | (spike >= 18))
            strength = np.clip((dom - thr * 0.4) * 2.2 + 95, 95, 255).astype(np.uint8)
            out[mask, 0] = 255
            out[mask, 1] = (strength[mask].astype(np.uint16) * 195 // 255).astype(np.uint8)
            out[mask, 2] = 24

        elif mode == "red":
            dom = r - np.maximum(g, b)
            mask = (dom > thr) & (r >= 150)
            out[mask, 0] = 255
            out[mask, 1] = 55
            out[mask, 2] = 55

        else:  # white high-luminance HUD
            lum = (r + g + b) // 3
            sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
            bg_l = RadarScopeIsolator._local_box_mean(np.clip(lum, 0, 255).astype(np.uint8), radius=6)
            mask = (lum > 185 + thr // 3) & (sat < 48) & ((lum - bg_l) >= 18)
            out[mask, 0] = 60
            out[mask, 1] = 255
            out[mask, 2] = 130

        return out

    def capture_isolated_pil(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        out_w: int,
        out_h: int,
        *,
        color_mode: str = "green",
        threshold: int = 38,
    ) -> Optional[Image.Image]:
        raw = self.capture_raw(x, y, w, h)
        if raw is None:
            return None
        iso = self.isolate_hud_pixels(raw, color_mode=color_mode, threshold=threshold)
        img = Image.fromarray(iso, mode="RGB")
        if img.size != (out_w, out_h):
            # When downscaling isolated 1px radar strokes (tracked boxes, velocity vectors),
            # a subtle MaxFilter(3) before LANCZOS/BILINEAR prevents 1-pixel targets from dropping out!
            if color_mode.strip().lower() != "raw" and (img.width > out_w or img.height > out_h):
                # Keep thin lines crisp: blend original with gentle dilated peak so boxes never vanish
                dil = img.filter(ImageFilter.MaxFilter(3))
                img = Image.blend(img, dil, 0.55)
            img = img.resize((out_w, out_h), Image.Resampling.BILINEAR)
        return img


def render_sim_rectangular_radar(out_w: int, out_h: int, now: float) -> Image.Image:
    """Authentic animated War Thunder B-Scope rectangular radar demo (used out of match)."""
    img = Image.new("RGB", (out_w, out_h), (0, 0, 0))
    draw = ImageDraw.Draw(img)

    PHOS_BRIGHT = (34, 255, 118)
    PHOS_MID = (12, 185, 76)
    PHOS_GRID = (6, 62, 28)
    PHOS_DIM = (5, 38, 18)

    pad_l, pad_r, pad_t, pad_b = 14, 14, 26, 18
    sx1, sy1, sx2, sy2 = pad_l, pad_t, out_w - pad_r, out_h - pad_b
    sw, sh = sx2 - sx1, sy2 - sy1

    # Subtle phosphor range & azimuth grid (B-scope rectangular radar!)
    for frac in (0.25, 0.50, 0.75):
        gy = sy1 + int(sh * frac)
        draw.line((sx1, gy, sx2, gy), fill=PHOS_DIM, width=1)
        gx = sx1 + int(sw * frac)
        draw.line((gx, sy1, gx, sy2), fill=PHOS_DIM, width=1)

    # Center boresight dashed vertical line
    cx = sx1 + sw // 2
    for yy in range(sy1, sy2, 8):
        draw.line((cx, yy, cx, min(sy2, yy + 4)), fill=PHOS_GRID, width=1)

    # Outer rectangular B-scope frame + corner ticks
    draw.rectangle((sx1, sy1, sx2, sy2), outline=PHOS_MID, width=1)
    # Azimuth scan brackets at bottom
    draw.line((sx1 + 6, sy2 + 5, sx2 - 6, sy2 + 5), fill=PHOS_GRID, width=1)
    draw.line((cx, sy2 + 2, cx, sy2 + 8), fill=PHOS_BRIGHT, width=2)

    # Mode header text (just like War Thunder's rectangular radar!)
    f_hud = load_mono_font(11, bold=True)
    f_tiny = load_mono_font(10, bold=False)
    mode_txt = "SRC PD" if (int(now // 5) % 2 == 0) else "TWS"
    draw.text((sx1, 6), mode_txt, fill=PHOS_BRIGHT, font=f_hud)
    draw.text((cx, 6), "60°×10°", fill=PHOS_MID, font=f_tiny, anchor="ma")
    draw.text((sx2, 6), "37 km", fill=PHOS_BRIGHT, font=f_hud, anchor="ra")

    # Sweeping vertical radar scan beam (back and forth across B-scope!)
    sweep_phase = 0.5 + 0.5 * math.sin(now * 2.2)
    beam_x = sx1 + 4 + int((sw - 8) * sweep_phase)
    # Faint phosphor trail behind beam
    trail_dir = -1 if math.cos(now * 2.2) >= 0 else 1
    for t_off, col in ((6, (4, 52, 22)), (3, (9, 108, 46))):
        tx = max(sx1 + 2, min(sx2 - 2, beam_x + trail_dir * t_off))
        draw.line((tx, sy1 + 2, tx, sy2 - 2), fill=col, width=2)
    draw.line((beam_x, sy1 + 2, beam_x, sy2 - 2), fill=PHOS_BRIGHT, width=2)

    # Simulated fighter contacts (horizontal bar blips + closing velocity vectors + TWS lock box!)
    contacts = [
        (0.28 + 0.04 * math.sin(now * 0.5), 0.34 + 0.03 * math.cos(now * 0.4), True, "21km"),
        (0.66 - 0.03 * math.sin(now * 0.4), 0.52 + 0.04 * math.sin(now * 0.3), False, ""),
        (0.78 + 0.02 * math.cos(now * 0.6), 0.24 + 0.02 * math.sin(now * 0.5), False, ""),
    ]
    for fx, fy, locked, rlabel in contacts:
        px = sx1 + int(sw * fx)
        py = sy1 + int(sh * fy)
        # Classic WT rectangular target bar
        draw.rectangle((px - 8, py - 2, px + 8, py + 2), fill=PHOS_BRIGHT)
        # Velocity vector tail
        draw.line((px, py, px - 5, py + 11), fill=PHOS_MID, width=1)
        if locked:
            # Pulsing TWS/STT lock brackets
            draw.rectangle((px - 14, py - 10, px + 14, py + 10), outline=PHOS_BRIGHT, width=1)
            draw.text((px + 18, py - 6), rlabel, fill=PHOS_BRIGHT, font=f_tiny)

    return img


# =============================================================================
# PASSIVE RWR RED/LAUNCH DETECTOR + NATIVE 8111 MASTER CAUTION AGGREGATOR
# =============================================================================


@dataclass(frozen=True)
class WtHudEvent:
    """Official /hudmsg own-vehicle damage, fire, leak, or repair alert."""

    kind: str = "clear"  # "fire" | "leak" | "dmg" | "repair" | "clear"
    severity: int = 0    # 0..3
    tag: str = ""        # e.g. "FIRE", "LEAK", "DMG", "REPAIR"
    message: str = ""    # Short clean text for the bottom alert ribbon
    expires_at: float = 0.0


@dataclass(frozen=True)
class WtKillEvent:
    """Official /hudmsg TARGET DESTROYED kill confirmation & streak event."""

    seq: int = 0
    is_air_kill: bool = False
    victim_vehicle: str = ""
    victim_name: str = ""
    killer_vehicle: str = ""
    streak: int = 1
    award: str = ""
    timestamp: float = 0.0
    is_test: bool = False


_KILL_RE = re.compile(
    r"^(?P<killer>.+?)\s+\((?P<kveh>[^()]+)\)\s+(?P<verb>destroyed|shot down)\s+(?P<victim>.+)$",
    re.IGNORECASE,
)
_AWARD_RE = re.compile(
    r'^(?P<killer>.+?)\s+\((?P<kveh>[^()]+)\)\s+has achieved\s+"(?P<award>[^"]+)"',
    re.IGNORECASE,
)
_VICTIM_PAREN_RE = re.compile(r"^(?P<vname>.+?)\s+\((?P<vveh>[^()]+)\)\s*$")


def _strip_squad_tag(raw_name: str) -> str:
    """Strip War Thunder squadron prefixes like '=TAG= Name', '[TAG] Name', '*Name'."""
    s = raw_name.strip()
    s = re.sub(r"^[=\[\(\-\^][^\s=\[\(\-\^]{1,8}[=\]\)\-\^]\s*", "", s)
    return s.lstrip("*@ ").strip()


def _veh_tokens(name: str) -> set[str]:
    """Extract normalized alphanumeric model tokens for fuzzy vehicle matching."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return {t for t in cleaned.split() if len(t) >= 2 and t not in ("tankmodels", "blk", "mk")}


def _vehicles_match(active_veh: str, hud_veh: str) -> bool:
    if not active_veh or not hud_veh:
        return False
    a_tok = _veh_tokens(active_veh)
    h_tok = _veh_tokens(hud_veh)
    if not a_tok or not h_tok:
        return False
    # Exact token overlap or primary model number match (e.g. "t-72b3 arena" <-> 'T-72B3 "Arena"')
    if a_tok & h_tok:
        overlap = len(a_tok & h_tok)
        return overlap >= min(2, len(a_tok), len(h_tok)) or any(
            any(ch.isdigit() for ch in t) and len(t) >= 3 for t in (a_tok & h_tok)
        )
    return False


class WarThunderHudMsgClient:
    """Polls Gaijin's official /hudmsg for own-vehicle damage alerts AND zero-config TARGET DESTROYED kills."""

    def __init__(self, base_url: str = WT_BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self._last_evt_id: int = 0
        self._last_dmg_id: int = 0
        self._seeded: bool = False
        self._last_poll_ts: float = 0.0
        self._active_event: WtHudEvent = WtHudEvent()
        self._auto_callsign: str = ""
        self._kill_seq: int = 0
        self._kill_streak: int = 0
        self._latest_kill: Optional[WtKillEvent] = None
        self._last_shot_ts: float = 0.0
        self._prev_ammo: int = -1

    @property
    def detected_callsign(self) -> str:
        return self._auto_callsign

    def reset_match(self) -> None:
        """Reset per-match streak & watermarks (keeps learned auto_callsign across matches!)."""
        self._last_evt_id = 0
        self._last_dmg_id = 0
        self._seeded = False
        self._last_poll_ts = 0.0
        self._active_event = WtHudEvent()
        self._kill_streak = 0
        self._latest_kill = None
        self._last_shot_ts = 0.0
        self._prev_ammo = -1

    def reset(self) -> None:
        self.reset_match()

    def _fetch_hudmsg(self, timeout: float = 0.16) -> Optional[Dict[str, Any]]:
        url = f"{self.base_url}/hudmsg?lastEvt={self._last_evt_id}&lastDmg={self._last_dmg_id}"
        req = urllib.request.Request(url, headers={"User-Agent": "MiniDisplayStudio/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                return data if isinstance(data, dict) else None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def classify_own_event(msg: str, now: float) -> Optional[WtHudEvent]:
        """Classify a real War Thunder /hudmsg 'events' message (own-vehicle HUD notices only)."""
        clean = " ".join(msg.strip().split())
        if not clean:
            return None
        low = clean.lower()

        if any(k in low for k in ("on fire", "engine fire", "fuel fire", "fire!", "burning")):
            return WtHudEvent("fire", 3, "FIRE", clean[:34].upper(), now + 6.5)

        if any(k in low for k in ("oil leak", "water leak", "fuel leak", "coolant leak", "leaked")):
            return WtHudEvent("leak", 2, "LEAK", clean[:34].upper(), now + 8.5)

        if any(k in low for k in ("repair", "extinguish")):
            return WtHudEvent("repair", 1, "REPAIR", clean[:34].upper(), now + 7.0)

        if any(
            k in low
            for k in (
                "overheat",
                "damaged",
                "broken",
                "jammed",
                "destroyed",
                "knocked out",
                "engine died",
                "wing",
                "tail",
                "track",
                "breech",
                "barrel",
                "transmission",
            )
        ):
            return WtHudEvent("dmg", 2, "DMG", clean[:34].upper(), now + 7.5)

        return None

    @staticmethod
    def parse_kill_line(msg: str) -> Optional[Tuple[str, str, bool, str, str]]:
        """Parse `(killer_core, killer_veh, is_air_kill, victim_veh, victim_name)` from a /hudmsg damage line."""
        m = _KILL_RE.match(msg.strip())
        if not m:
            return None
        killer_core = _strip_squad_tag(m.group("killer"))
        kveh = m.group("kveh").strip()
        is_air = m.group("verb").lower() == "shot down"
        raw_vic = m.group("victim").strip().rstrip(".")
        vm = _VICTIM_PAREN_RE.match(raw_vic)
        if vm:
            vname = _strip_squad_tag(vm.group("vname"))
            vveh = vm.group("vveh").strip()
        else:
            # AI / Test Drive target (e.g. "M1A1 HC")
            vname = ""
            vveh = raw_vic
        return killer_core, kveh, is_air, vveh, vname

    @staticmethod
    def parse_award_line(msg: str) -> Optional[Tuple[str, str, str]]:
        """Parse `(killer_core, killer_veh, award_text)` from a /hudmsg award line."""
        m = _AWARD_RE.match(msg.strip())
        if not m:
            return None
        return _strip_squad_tag(m.group("killer")), m.group("kveh").strip(), m.group("award").strip()

    def _matches_player(self, killer_core: str, configured_name: str) -> bool:
        target = _strip_squad_tag(configured_name) if configured_name else self._auto_callsign
        if not target:
            return False
        return killer_core.lower() == target.lower()

    def poll(
        self,
        *,
        tel: Optional[WtTelemetry] = None,
        configured_callsign: str = "",
        now: Optional[float] = None,
    ) -> Tuple[WtHudEvent, Optional[WtKillEvent]]:
        """Poll /hudmsg and return `(active_damage_event, newly_triggered_or_updated_kill_event)`."""
        ts = time.monotonic() if now is None else now
        if self._active_event.severity > 0 and ts >= self._active_event.expires_at:
            self._active_event = WtHudEvent()

        # Track real tank shot timestamps (first_stage_ammo decrement) to aid zero-config callsign auto-learning
        if tel is not None and tel.first_stage_ammo >= 0:
            if self._prev_ammo >= 0 and (tel.first_stage_ammo - self._prev_ammo) in (-1, -2):
                self._last_shot_ts = ts
            self._prev_ammo = tel.first_stage_ammo

        if (ts - self._last_poll_ts) < 0.35:
            return self._active_event, None
        self._last_poll_ts = ts

        data = self._fetch_hudmsg()
        if data is None:
            return self._active_event, None

        events = data.get("events") or []
        damages = data.get("damage") or []

        max_evt = self._last_evt_id
        for ev in events:
            if isinstance(ev, dict):
                try:
                    max_evt = max(max_evt, int(ev.get("id", max_evt)))
                except (TypeError, ValueError):
                    pass
        max_dmg = self._last_dmg_id
        for dm in damages:
            if isinstance(dm, dict):
                try:
                    max_dmg = max(max_dmg, int(dm.get("id", max_dmg)))
                except (TypeError, ValueError):
                    pass

        active_veh = tel.vehicle_name if tel is not None else ""

        if not self._seeded:
            # First poll on match entry: absorb backlog IDs (and auto-learn callsign if solo Test Drive!)
            if not configured_callsign and not self._auto_callsign and damages and active_veh:
                killers_for_veh = set()
                for dm in damages:
                    if isinstance(dm, dict):
                        parsed_k = self.parse_kill_line(str(dm.get("msg") or ""))
                        if parsed_k and _vehicles_match(active_veh, parsed_k[1]):
                            killers_for_veh.add(parsed_k[0])
                if len(killers_for_veh) == 1:
                    self._auto_callsign = next(iter(killers_for_veh))
                    logger.info("Auto-detected War Thunder callsign from /hudmsg: %s", self._auto_callsign)
            self._last_evt_id = max_evt
            self._last_dmg_id = max_dmg
            self._seeded = True
            return self._active_event, None

        self._last_evt_id = max_evt
        self._last_dmg_id = max_dmg

        # 1) Own-vehicle HUD status/damage notices
        for ev in events:
            if not isinstance(ev, dict):
                continue
            txt = str(ev.get("msg") or "")
            parsed = self.classify_own_event(txt, ts)
            if parsed is not None and parsed.severity >= self._active_event.severity:
                self._active_event = parsed

        # 2) Live kill & award parsing from /hudmsg `damage`
        new_kill: Optional[WtKillEvent] = None
        recently_fired = (ts - self._last_shot_ts) <= 5.0

        for dm in damages:
            if not isinstance(dm, dict):
                continue
            txt = str(dm.get("msg") or "")
            if not txt:
                continue

            # Check kill line
            pk = self.parse_kill_line(txt)
            if pk is not None:
                killer_core, kveh, is_air, vveh, vname = pk
                is_mine = self._matches_player(killer_core, configured_callsign)

                # Zero-config auto-learning when username is not manually configured:
                if not is_mine and not configured_callsign and not self._auto_callsign and active_veh:
                    if _vehicles_match(active_veh, kveh):
                        # High-confidence match: either tank shot just fired OR AI/Test Drive target (no victim paren)
                        if recently_fired or not vname or (tel is not None and tel.army == "air"):
                            self._auto_callsign = killer_core
                            is_mine = True
                            logger.info("Auto-learned War Thunder callsign: %s (via %s)", killer_core, kveh)

                if is_mine:
                    self._kill_seq += 1
                    self._kill_streak += 1
                    new_kill = WtKillEvent(
                        seq=self._kill_seq,
                        is_air_kill=is_air,
                        victim_vehicle=vveh[:20].upper(),
                        victim_name=vname[:18],
                        killer_vehicle=kveh[:18].upper(),
                        streak=self._kill_streak,
                        award="",
                        timestamp=ts,
                    )
                    self._latest_kill = new_kill
                continue

            # Check award line (attach exciting awards like "Double strike!", "God Mode!" to active kill!)
            pa = self.parse_award_line(txt)
            if pa is not None:
                killer_core, kveh, award_txt = pa
                if self._matches_player(killer_core, configured_callsign):
                    if self._latest_kill is not None and (ts - self._latest_kill.timestamp) <= 2.5:
                        # Prefer the punchiest award if multiple pop at once
                        if not self._latest_kill.award or "strike" in award_txt.lower() or "god" in award_txt.lower():
                            updated = WtKillEvent(
                                seq=self._latest_kill.seq,
                                is_air_kill=self._latest_kill.is_air_kill,
                                victim_vehicle=self._latest_kill.victim_vehicle,
                                victim_name=self._latest_kill.victim_name,
                                killer_vehicle=self._latest_kill.killer_vehicle,
                                streak=self._latest_kill.streak,
                                award=award_txt[:22].upper(),
                                timestamp=self._latest_kill.timestamp,
                            )
                            self._latest_kill = updated
                            new_kill = updated

        return self._active_event, new_kill


@dataclass(frozen=True)
class EwWarningState:
    """Real-only EW & cockpit warning state (zero guessed counters).

    kind:
      - "clear": Normal flight / combat
      - "launch": Critical missile launch detected on RWR dial (flashing/high crimson)
      - "lws": Critical Laser Warning System from 8111 tank telemetry
      - "fire": Critical vehicle/engine fire from official /hudmsg
      - "gunner_ko": Tank gunner knocked out (from 8111 gunner_state)
      - "driver_ko": Tank driver knocked out (from 8111 driver_state)
      - "lock": High RWR radar lock/track detected on RWR dial
      - "leak": Oil/water/fuel leak from official /hudmsg
      - "dmg": Vehicle module/overheat damage notice from official /hudmsg
      - "over_g": Aircraft G-load limit (>= 8.5G from 8111)
      - "overheat": Engine oil/water overheat (>= 120C from 8111)
      - "aoa": High AoA / stall warning (>= 22 deg from 8111)
      - "bingo": Low fuel warning (<= 12% from 8111)
      - "repair": Field repair / FPE notice from /hudmsg
    """

    kind: str = "clear"
    severity: int = 0  # 0=clear, 1=caution(amber), 2=warning(red-amber), 3=critical(crimson strobe)
    label: str = ""
    banner_text: str = ""  # Optional short message for bottom alert ribbon (e.g. from /hudmsg)
    red_ratio_pct: float = 0.0
    is_test: bool = False


class RwrWarningDetector:
    """Passively monitors the user's on-screen War Thunder RWR dial for real LOCK / LAUNCH red cues."""

    def __init__(self, radar_isolator: RadarScopeIsolator) -> None:
        self._isolator = radar_isolator
        self._history: List[Tuple[float, float]] = []  # (monotonic_ts, red_ratio_pct)
        self._last_sample_ts: float = 0.0
        self._last_state: EwWarningState = EwWarningState()
        self._hold_kind: str = "clear"
        self._hold_until: float = 0.0

    def reset(self) -> None:
        self._history.clear()
        self._last_state = EwWarningState()
        self._hold_kind = "clear"
        self._hold_until = 0.0

    @staticmethod
    def analyze_rwr_rgb(
        rgb: np.ndarray,
        *,
        sensitivity: int = 55,
    ) -> Tuple[float, np.ndarray]:
        """Extract bright crimson/red RWR threat pixels and return `(red_ratio_pct, mask_preview_rgb)`."""
        r = rgb[:, :, 0].astype(np.int16)
        g = rgb[:, :, 1].astype(np.int16)
        b = rgb[:, :, 2].astype(np.int16)
        thr = max(15, min(120, int(sensitivity)))

        # Bright red dominance (R strongly exceeds both G and B) — rejects sky, clouds, green/yellow search rings
        dom = r - np.maximum(g, b)
        red_mask = (dom > thr) & (r > 155) & (g < 135)
        total_px = max(1, rgb.shape[0] * rgb.shape[1])
        red_ratio_pct = (float(red_mask.sum()) / float(total_px)) * 100.0

        # Also isolate green RWR background ring lightly for calibration preview clarity
        g_dom = g - np.maximum(r, b)
        green_mask = (~red_mask) & (g_dom > 35) & (g > 90)

        vis = np.zeros_like(rgb, dtype=np.uint8)
        vis[green_mask] = (14, 140, 62)
        vis[red_mask] = (255, 36, 48)
        return red_ratio_pct, vis

    def sample_rwr(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        sensitivity: int = 55,
        now: Optional[float] = None,
    ) -> EwWarningState:
        """Passively check the RWR dial box at ~12 Hz to distinguish CLEAR, LOCK, and flashing LAUNCH."""
        ts = time.monotonic() if now is None else now
        if (ts - self._last_sample_ts) < 0.08:
            return self._last_state
        self._last_sample_ts = ts

        raw = self._isolator.capture_raw(x, y, w, h)
        if raw is None:
            return EwWarningState()

        # Downsample 2x for ultra-low CPU (~0.1ms per check)
        sub = raw[::2, ::2]
        red_pct, _ = self.analyze_rwr_rgb(sub, sensitivity=sensitivity)

        self._history.append((ts, red_pct))
        cutoff = ts - 0.9
        self._history = [(t, v) for t, v in self._history if t >= cutoff]

        vals = [v for _, v in self._history]
        max_v = max(vals) if vals else red_pct
        min_v = min(vals) if vals else red_pct
        swing = max_v - min_v

        # Distinguish LAUNCH (flashing/pulsing red OR heavy red launch graphic) vs steady LOCK
        # Launch warning in WT flashes bright red ("LAUNCH" / blinking threat line) -> distinct swing or high peak
        if (max_v >= 1.8 and swing >= 0.65) or max_v >= 4.2:
            self._hold_kind = "launch"
            self._hold_until = ts + 0.75
            self._last_state = EwWarningState(
                kind="launch",
                severity=3,
                label="MISSILE LAUNCH",
                red_ratio_pct=round(red_pct, 2),
            )
            return self._last_state

        if max_v >= 0.45:
            # Keep LAUNCH hold if recently triggered so strobe doesn't flicker off between RWR blinks
            if self._hold_kind == "launch" and ts < self._hold_until:
                self._last_state = EwWarningState(
                    kind="launch",
                    severity=3,
                    label="MISSILE LAUNCH",
                    red_ratio_pct=round(red_pct, 2),
                )
                return self._last_state
            self._hold_kind = "lock"
            self._hold_until = ts + 0.45
            self._last_state = EwWarningState(
                kind="lock",
                severity=2,
                label="RWR LOCK",
                red_ratio_pct=round(red_pct, 2),
            )
            return self._last_state

        if ts < self._hold_until and self._hold_kind in ("launch", "lock"):
            sev = 3 if self._hold_kind == "launch" else 2
            lbl = "MISSILE LAUNCH" if self._hold_kind == "launch" else "RWR LOCK"
            self._last_state = EwWarningState(
                kind=self._hold_kind,
                severity=sev,
                label=lbl,
                red_ratio_pct=round(red_pct, 2),
            )
            return self._last_state

        self._hold_kind = "clear"
        self._last_state = EwWarningState(kind="clear", severity=0, label="", red_ratio_pct=round(red_pct, 2))
        return self._last_state

    @staticmethod
    def evaluate_telemetry_warnings(
        tel: WtTelemetry,
        hud_ev: Optional[WtHudEvent] = None,
    ) -> EwWarningState:
        """Derive 100% factual alerts directly from official localhost:8111 telemetry + /hudmsg."""
        if not tel.in_match:
            return EwWarningState()

        # Priority 1: Critical Vehicle Fire (from /hudmsg) or Tank Laser Warning (LWS)
        if hud_ev is not None and hud_ev.kind == "fire" and hud_ev.severity >= 3:
            return EwWarningState(kind="fire", severity=3, label="FIRE!", banner_text=hud_ev.message)

        if tel.army == "tank":
            if tel.lws_active:
                return EwWarningState(kind="lws", severity=3, label="LASER · SMOKE", banner_text="LASER WARNING · POP SMOKE")
            if tel.gunner_state == 1:
                return EwWarningState(kind="gunner_ko", severity=2, label="GUNNER KO", banner_text="GUNNER KNOCKED OUT")
            if tel.driver_state == 1:
                return EwWarningState(kind="driver_ko", severity=2, label="DRIVER KO", banner_text="DRIVER KNOCKED OUT")
        else:
            # Aircraft 8111 alerts
            if abs(tel.g_load) >= 8.5:
                return EwWarningState(kind="over_g", severity=2, label=f"OVER-G {tel.g_load:+.1f}G")
            eng_temp = max(tel.oil_temp_c, tel.water_temp_c)
            if eng_temp >= 120:
                return EwWarningState(kind="overheat", severity=2, label=f"ENG {eng_temp}°C", banner_text=f"ENGINE OVERHEAT {eng_temp}°C")

        # Secondary /hudmsg own-vehicle alerts (leaks, module damage, repairs)
        if hud_ev is not None and hud_ev.severity >= 2:
            return EwWarningState(
                kind=hud_ev.kind,
                severity=hud_ev.severity,
                label=hud_ev.tag,
                banner_text=hud_ev.message,
            )

        if tel.army != "tank":
            if abs(tel.aoa_deg) >= 22.0 and tel.ias_kmh >= 120:
                return EwWarningState(kind="aoa", severity=1, label=f"STALL {tel.aoa_deg:.0f}°")
            if 0 < tel.fuel_pct <= 12:
                return EwWarningState(kind="bingo", severity=1, label=f"BINGO {tel.fuel_pct}%", banner_text=f"BINGO FUEL {tel.fuel_pct}%")

        if hud_ev is not None and hud_ev.severity >= 1:
            return EwWarningState(
                kind=hud_ev.kind,
                severity=hud_ev.severity,
                label=hud_ev.tag,
                banner_text=hud_ev.message,
            )

        if tel.army == "tank" and tel.first_stage_ammo == 0 and tel.first_stage_ammo_max > 0:
            return EwWarningState(
                kind="ammo_empty",
                severity=1,
                label="RACK EMPTY",
                banner_text="READY RACK EMPTY · RESTOCKING SLOW",
            )

        return EwWarningState()

    @staticmethod
    def combine_alerts(rwr: EwWarningState, tel_warn: EwWarningState) -> EwWarningState:
        """Return the highest-priority active warning (LAUNCH/LWS > LOCK/OVER-G/TEMP > AOA/BINGO)."""
        if rwr.severity > tel_warn.severity:
            return rwr
        if tel_warn.severity > rwr.severity:
            return tel_warn
        return rwr if rwr.severity > 0 else tel_warn
