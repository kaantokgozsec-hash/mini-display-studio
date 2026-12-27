"""Prayer times from Diyanet (namazvakitleri.diyanet.gov.tr) for one city, cached locally.

- The city comes from "location" in data/personal.json (see core/personal.py); the default is Istanbul.
- Source of truth: Diyanet's official page for that city, which lists the daily times
  (İmsak, Güneş, Öğle, İkindi, Akşam, Yatsı) for the coming months.
- Cached in data/prayer_times.json and refreshed in the background when fewer than 10 days remain.
- Fallback when a date isn't cached (offline / beyond Diyanet's table): an astronomical calculation
  with Diyanet's parameters (Fajr 18°, Isha 17°, Shafi'i Asr), calibrated with per-prayer offsets
  learned from the cached Diyanet data so it stays within about a minute of the official times.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Dict, Optional

from .personal import load_personal

logger = logging.getLogger("mini_display.prayer")


@dataclass(frozen=True)
class Location:
    name: str = "Istanbul"
    lat: float = 41.0082
    lng: float = 28.9784
    tz: float = 3.0  # hours from UTC; fixed offset, no daylight saving
    diyanet_id: int = 9541  # the number in the city's page address on namazvakitleri.diyanet.gov.tr
    diyanet_slug: str = "istanbul"

    @property
    def url(self) -> str:
        return f"https://namazvakitleri.diyanet.gov.tr/tr-TR/{self.diyanet_id}/{self.diyanet_slug}-icin-namaz-vakti"

    @classmethod
    def from_dict(cls, d: Any) -> "Location":
        if not isinstance(d, dict):
            return cls()
        try:
            return cls(str(d["name"]), float(d["lat"]), float(d["lng"]), float(d["tz"]), int(d["diyanet_id"]),
                       str(d["diyanet_slug"]))
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("Incomplete location in personal.json (%s); using the default city", exc)
            return cls()


KEYS = ("imsak", "sunrise", "dhuhr", "asr", "maghrib", "isha")
LABELS = {
    "imsak": "Fajr",
    "sunrise": "Sunrise",
    "dhuhr": "Dhuhr",
    "asr": "Asr",
    "maghrib": "Maghrib",
    "isha": "Isha",
}

_TR_MONTHS = {
    "Ocak": 1, "Şubat": 2, "Mart": 3, "Nisan": 4, "Mayıs": 5, "Haziran": 6,
    "Temmuz": 7, "Ağustos": 8, "Eylül": 9, "Ekim": 10, "Kasım": 11, "Aralık": 12,
}
_ROW_RE = re.compile(
    r"(\d{1,2})\s+(" + "|".join(_TR_MONTHS) + r")\s+(\d{4})[^<]*</td>"
    r"(?:\s*<td[^>]*>[^<]*</td>)?"  # Hijri date column
    r"\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>"
    r"\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>"
    r"\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>\s*<td[^>]*>\s*(\d{2}:\d{2})\s*</td>",
    re.S,
)


def _to_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


@dataclass(frozen=True)
class PrayerDay:
    day: date
    imsak: int
    sunrise: int
    dhuhr: int
    asr: int
    maghrib: int
    isha: int
    source: str = "diyanet"  # "diyanet" | "calc"

    def get(self, key: str) -> int:
        return getattr(self, key)


# ---------------------------------------------------------------------------
# Astronomical fallback (PrayTimes-style), Diyanet parameters
# ---------------------------------------------------------------------------


def _sun_position(jd: float):
    d = jd - 2451545.0
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    lam = math.radians((q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360)
    e = math.radians(23.439 - 0.00000036 * d)
    ra = math.degrees(math.atan2(math.cos(e) * math.sin(lam), math.cos(lam))) / 15.0
    eqt = q / 15.0 - (ra % 24)
    if eqt > 12:
        eqt -= 24
    if eqt < -12:
        eqt += 24
    decl = math.asin(math.sin(e) * math.sin(lam))
    return decl, eqt


def _julian(d: date) -> float:
    y, m, day = d.year, d.month, d.day
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + day + b - 1524.5


def calc_times(d: date, loc: Location = Location()) -> Dict[str, float]:
    """Raw astronomical times (minutes since local midnight, float)."""
    lat, lng, tz = loc.lat, loc.lng, loc.tz
    jd = _julian(d) - lng / 360.0
    phi = math.radians(lat)

    def noon(t_hours: float) -> float:
        _, eqt = _sun_position(jd + t_hours / 24.0)
        return 12 - eqt

    def sun_angle_time(angle_deg: float, t_hours: float, ccw: bool) -> float:
        decl, _ = _sun_position(jd + t_hours / 24.0)
        cos_t = (-math.sin(math.radians(angle_deg)) - math.sin(decl) * math.sin(phi)) / (math.cos(decl) * math.cos(phi))
        cos_t = max(-1.0, min(1.0, cos_t))
        t = math.degrees(math.acos(cos_t)) / 15.0
        return noon(t_hours) + (-t if ccw else t)

    def asr_time(factor: float, t_hours: float) -> float:
        decl, _ = _sun_position(jd + t_hours / 24.0)
        angle = -math.degrees(math.atan(1.0 / (factor + math.tan(abs(phi - decl)))))
        return sun_angle_time(angle, t_hours, ccw=False)

    # Two refinement passes around rough guesses (hours)
    t = {"imsak": 5.0, "sunrise": 6.0, "dhuhr": 12.0, "asr": 13.0, "maghrib": 18.0, "isha": 18.0}
    for _ in range(2):
        t = {
            "imsak": sun_angle_time(18.0, t["imsak"], ccw=True),
            "sunrise": sun_angle_time(0.833, t["sunrise"], ccw=True),
            "dhuhr": noon(t["dhuhr"]),
            "asr": asr_time(1.0, t["asr"]),
            "maghrib": sun_angle_time(0.833, t["maghrib"], ccw=False),
            "isha": sun_angle_time(17.0, t["isha"], ccw=False),
        }
    adj = tz - lng / 15.0
    return {k: (v + adj) * 60.0 for k, v in t.items()}


# Default Diyanet-style offsets (minutes) used until real data is cached
_DEFAULT_OFFSETS = {"imsak": 0.0, "sunrise": -7.0, "dhuhr": 5.0, "asr": 4.0, "maghrib": 7.0, "isha": 0.0}


class PrayerTimesStore:
    """Cached Diyanet times with background refresh and a calibrated fallback."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "prayer_times.json"
        self.location = Location.from_dict(load_personal(data_dir).get("location"))
        self._lock = threading.RLock()
        self._days: Dict[str, Dict[str, str]] = {}
        self._fetched_at: str = ""
        self._offsets: Dict[str, float] = dict(_DEFAULT_OFFSETS)
        self._refreshing = False
        self._last_attempt = 0.0
        self._load()

    # ---- persistence ----

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if int(raw.get("city_id") or 0) == self.location.diyanet_id:  # ignore another city's table
                self._days = {k: v for k, v in (raw.get("days") or {}).items() if isinstance(v, dict)}
                self._fetched_at = str(raw.get("fetched_at", ""))
        except (OSError, ValueError):
            self._days = {}
        self._calibrate()

    def _save(self) -> None:
        payload = {
            "source": "Diyanet İşleri Başkanlığı · namazvakitleri.diyanet.gov.tr",
            "city": self.location.name,
            "city_id": self.location.diyanet_id,
            "url": self.location.url,
            "fetched_at": self._fetched_at,
            "days": dict(sorted(self._days.items())),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def _calibrate(self) -> None:
        """Learn per-prayer offsets between the raw calculation and Diyanet's published times."""
        diffs: Dict[str, list] = {k: [] for k in KEYS}
        for iso, row in list(self._days.items())[-120:]:
            try:
                d = date.fromisoformat(iso)
                raw = calc_times(d, self.location)
                for k in KEYS:
                    diffs[k].append(_to_min(row[k]) - raw[k])
            except (KeyError, ValueError):
                continue
        for k, vals in diffs.items():
            if len(vals) >= 5:
                self._offsets[k] = float(median(vals))

    # ---- public API ----

    @property
    def fetched_at(self) -> str:
        return self._fetched_at

    def cached_until(self) -> Optional[date]:
        with self._lock:
            if not self._days:
                return None
            return date.fromisoformat(max(self._days))

    def get(self, d: date) -> PrayerDay:
        with self._lock:
            row = self._days.get(d.isoformat())
            if row:
                try:
                    return PrayerDay(d, *(_to_min(row[k]) for k in KEYS), source="diyanet")
                except (KeyError, ValueError):
                    pass
            raw = calc_times(d, self.location)
            vals = [int(round(raw[k] + self._offsets.get(k, 0.0))) for k in KEYS]
            return PrayerDay(d, *vals, source="calc")

    def needs_refresh(self, today: Optional[date] = None) -> bool:
        today = today or date.today()
        until = self.cached_until()
        return until is None or (until - today).days < 10

    def refresh_async(self, force: bool = False) -> None:
        """Fetch Diyanet in a background thread (at most once per 6 hours unless forced)."""
        if self._refreshing or (not force and time.time() - self._last_attempt < 6 * 3600):
            return
        if not force and not self.needs_refresh():
            return
        self._refreshing = True
        self._last_attempt = time.time()
        threading.Thread(target=self._refresh, name="diyanet-refresh", daemon=True).start()

    def _refresh(self) -> None:
        try:
            n = self.fetch_now()
            logger.info("Diyanet prayer times refreshed: %d days (cached until %s)", n, self.cached_until())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Diyanet prayer times refresh failed (%s); using cache/calculation", exc)
        finally:
            self._refreshing = False

    def fetch_now(self, timeout: float = 20.0) -> int:
        req = urllib.request.Request(
            self.location.url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MiniDisplayStudio/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        days = parse_diyanet_html(html)
        if len(days) < 7:
            raise ValueError(f"only {len(days)} rows parsed")
        with self._lock:
            self._days.update(days)
            # keep a rolling window (60 days back) so the file stays small
            cutoff = (date.today() - timedelta(days=60)).isoformat()
            self._days = {k: v for k, v in self._days.items() if k >= cutoff}
            self._fetched_at = datetime.now().isoformat(timespec="seconds")
            self._calibrate()
            self._save()
        return len(days)


def parse_diyanet_html(html: str) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for m in _ROW_RE.finditer(html):
        dd, mon, yy = int(m.group(1)), _TR_MONTHS[m.group(2)], int(m.group(3))
        try:
            iso = date(yy, mon, dd).isoformat()
        except ValueError:
            continue
        out[iso] = dict(zip(KEYS, m.groups()[3:9]))
    return out
