import json
from datetime import date, datetime, timedelta

from core.planner import PlannerStore
from core.prayer_times import Location, PrayerTimesStore


def store(tmp_path):
    st = PlannerStore(tmp_path)
    st.prayers._last_attempt = 1e18
    return st


def test_eight_weeks_without_overlaps(tmp_path):
    st = store(tmp_path)
    for k in range(56):
        d = date(2026, 3, 2) + timedelta(days=k)
        items = st.day_items(d)
        keys = {i.key for i in items}
        assert {"fajr", "sleep", "wake"} <= keys, d
        for a, b in zip(items, items[1:]):
            assert a.end <= b.start, (d, a, b)


def test_ticks_survive_a_reload(tmp_path):
    st = store(tmp_path)
    now = datetime.now().replace(hour=6, minute=0)
    iid = next(v.id for v in st.snapshot(now).tasks if v.check)
    st.set_state(iid, "done")
    assert store(tmp_path).is_done(iid)


def test_location_is_private_data(tmp_path):
    assert PrayerTimesStore(tmp_path).location == Location()
    (tmp_path / "personal.json").write_text(json.dumps({"location": {
        "name": "Ankara", "lat": 39.93, "lng": 32.86, "tz": 3, "diyanet_id": 9206, "diyanet_slug": "ankara"}}), encoding="utf-8")
    p = PrayerTimesStore(tmp_path)
    assert p.location.url.endswith("/9206/ankara-icin-namaz-vakti")
    t = p.get(date(2026, 6, 21))
    assert t.imsak < t.sunrise < t.dhuhr < t.asr < t.maghrib < t.isha


def test_another_citys_cache_is_ignored(tmp_path):
    row = {k: "01:00" for k in ("imsak", "sunrise", "dhuhr", "asr", "maghrib", "isha")}
    (tmp_path / "prayer_times.json").write_text(json.dumps({"city_id": 1, "days": {"2026-06-21": row}}), encoding="utf-8")
    assert PrayerTimesStore(tmp_path).get(date(2026, 6, 21)).source == "calc"


def test_broken_personal_file_is_harmless(tmp_path):
    (tmp_path / "personal.json").write_text("{not json", encoding="utf-8")
    assert PrayerTimesStore(tmp_path).location == Location()
