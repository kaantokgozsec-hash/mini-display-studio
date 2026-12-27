"""Daily routine generator: turns classes + Diyanet prayer times + your rules into a full, detailed day.

Principles
- Consistency: every day is built from the same skeleton (wake chain, prayers, deep work, training,
  review, night chain), so "every day looks similar, and every year looks different".
- Sleep: fixed bedtime (default 23:00). Wake is sunrise-aware: 06:30 (five full 90-min sleep cycles)
  or earlier when sunrise moves up, so Fajr is always prayed on time. If that leaves under 7 h of
  sleep, a short qaylulah nap is scheduled after Dhuhr.
- Prayers come from Diyanet. When you are away (commute + classes) they are combined the way you
  asked: Dhuhr+Asr before leaving (taqdim) or after returning (ta'khir) while both stay inside their
  valid window; otherwise in the first break at uni. Maghrib+Isha likewise on return.
- Deep work in the morning (peak focus), 90-minute blocks with real breaks, rotating through your
  subjects; course review in the evening.
- One break a day is a "story break": the screen plays a short inspiring film.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from .personal import section

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

SUBJECTS: Dict[str, Tuple[str, str]] = {
    # key: (title, short note shown beside the time)
    "math": ("Deep work · Mathematics", "proofs & problems"),
    "physics": ("Deep work · Physics", "solve, don't just read"),
    "coding": ("Deep work · Programming", "build something small"),
    "lab": ("Lab · hands-on practice", "hands-on"),
    "course": ("Course work · problem sets", "this week's classes"),
}
SUBJECT_LABELS: Dict[str, str] = {  # short names for the Studio menus
    "math": "Mathematics",
    "physics": "Physics",
    "coding": "Programming",
    "lab": "Lab practice",
    "course": "Course work",
}
LEARN_SUBJECTS = {"lab"}  # shown in the "learn" colour instead of "focus"

DEFAULT_STUDY_PLAN: Dict[str, List[str]] = {
    "mon": ["math", "coding"],
    "tue": ["physics", "coding"],
    "wed": ["math", "coding"],
    "thu": ["physics"],
    "fri": ["math", "coding"],
    "sat": ["physics", "lab"],
    "sun": ["math"],
}

# Private subjects and plan (data/personal.json) replace the neutral ones above
_own = section("subjects")
if _own:
    SUBJECTS = {k: (str(v.get("title", k)), str(v.get("note", ""))) for k, v in _own.items() if isinstance(v, dict)}
    SUBJECT_LABELS = {k: str(_own[k].get("label") or SUBJECTS[k][0]) for k in SUBJECTS}
    LEARN_SUBJECTS = {k for k in SUBJECTS if _own[k].get("learn")}
if section("study_plan"):
    DEFAULT_STUDY_PLAN = {wd: [str(x) for x in section("study_plan").get(wd, [])] for wd in WEEKDAYS}

DEFAULT_TRAINING: Dict[str, str] = {
    "tue": "strength",
    "thu": "strength",
    "sat": "strength",
    "fri": "run",
    "sun": "walk",
}

TRAINING_ITEMS = {
    "strength": ("Training · strength, full body", 45, "progressive overload"),
    "run": ("Run · zone 2 cardio", 35, "easy pace, nasal breathing"),
    "walk": ("Long walk · nature, no phone", 60, "think, breathe"),
}


@dataclass
class RoutineConfig:
    bedtime_min: int = 23 * 60
    wake_mode: str = "auto"  # "auto" (sunrise-aware) | "fixed"
    wake_min: int = 6 * 60 + 30
    commute_min: int = 60
    class_buffer_min: int = 10
    combine_prayers: bool = True
    study_plan: Dict[str, List[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_STUDY_PLAN.items()})
    training: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TRAINING))


@dataclass
class RItem:
    key: str
    title: str
    start: int
    end: int
    cat: str
    note: str = ""
    check: bool = True
    prompt: bool = False  # ask "did you do it?" after it ends
    kind: str = "task"  # task | prayer | class | commute | sleep | break | story | meal | free

    @property
    def dur(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ClassSlot:
    id: str
    title: str
    start: int
    end: int
    room: str


@dataclass(frozen=True)
class FixedTask:
    id: str
    title: str
    start: int
    end: int
    category: str
    note: str


def _round_down5(m: int) -> int:
    return (m // 5) * 5


class _Timeline:
    """Non-overlapping minute intervals inside one day."""

    def __init__(self, day_start: int, day_end: int) -> None:
        self.a = day_start
        self.b = day_end
        self.items: List[RItem] = []

    def free(self, s: int, e: int) -> bool:
        if s < 0 or e > 24 * 60 or e <= s:
            return False
        return all(e <= it.start or s >= it.end for it in self.items)

    def add(self, item: RItem) -> bool:
        if item.end <= item.start or not self.free(item.start, item.end):
            return False
        self.items.append(item)
        return True

    def force(self, item: RItem) -> None:
        """Insert, trimming anything it overlaps (used for hard anchors like classes)."""
        keep = []
        for it in self.items:
            if it.end <= item.start or it.start >= item.end:
                keep.append(it)
        self.items = keep + [item]

    def first_free(self, after: int, dur: int, before: int = 24 * 60) -> Optional[int]:
        t = after
        while t + dur <= before:
            clash = [it for it in self.items if not (t + dur <= it.start or t >= it.end)]
            if not clash:
                return t
            t = max(it.end for it in clash)
        return None

    def last_free_end(self, before: int, dur: int, after: int = 0) -> Optional[int]:
        """Latest end time <= before such that [end-dur, end) is free."""
        t = before
        while t - dur >= after:
            clash = [it for it in self.items if not (t <= it.start or t - dur >= it.end)]
            if not clash:
                return t
            t = min(it.start for it in clash)
        return None

    def gaps(self, s: int, e: int) -> List[Tuple[int, int]]:
        out = []
        t = s
        for it in sorted(self.items, key=lambda x: x.start):
            if it.end <= t or it.start >= e:
                continue
            if it.start > t:
                out.append((t, min(it.start, e)))
            t = max(t, it.end)
        if t < e:
            out.append((t, e))
        return out


def wake_time(cfg: RoutineConfig, sunrise: int, imsak: int) -> int:
    if cfg.wake_mode == "fixed":
        return cfg.wake_min
    w = min(cfg.wake_min, sunrise - 35)
    w = max(w, imsak)  # never before Fajr enters
    return _round_down5(w)


def build_day(
    d: date,
    prayers,  # core.prayer_times.PrayerDay
    classes: Sequence[ClassSlot],
    cfg: RoutineConfig,
    fixed_tasks: Sequence[FixedTask] = (),
) -> List[RItem]:
    wd = WEEKDAYS[d.weekday()]
    D, A, M, I = prayers.dhuhr, prayers.asr, prayers.maghrib, prayers.isha
    wake = wake_time(cfg, prayers.sunrise, prayers.imsak)
    bed = cfg.bedtime_min
    tl = _Timeline(wake, bed)
    classes = sorted(classes, key=lambda c: c.start)

    # ---- 1. Night: sleep + wind-down chain (backward from bedtime) ----
    tl.add(RItem("sleep", "Sleep · lights out", bed, 24 * 60, "sleep", "phone outside the room", check=False, kind="sleep"))

    # ---- 2. University: classes, commute, buffers ----
    away: Optional[Tuple[int, int]] = None
    class_gaps: List[Tuple[int, int]] = []
    if classes:
        first, last = classes[0], classes[-1]
        leave = first.start - cfg.commute_min - cfg.class_buffer_min
        ret = last.end + cfg.commute_min
        away = (leave, ret)
        tl.force(RItem("commute_out", "Commute → university", leave, leave + cfg.commute_min, "commute",
                       "podcast · flashcards · reflect", check=False, kind="commute"))
        if cfg.class_buffer_min > 0:
            tl.force(RItem("arrive", "Arrive · find the room, settle", leave + cfg.commute_min, first.start, "commute",
                           first.room, check=False, kind="commute"))
        for c in classes:
            tl.force(RItem(f"class:{c.id}", c.title, c.start, c.end, "class", c.room, check=True, prompt=True, kind="class"))
        for a_, b_ in zip(classes, classes[1:]):
            if b_.start > a_.end:
                class_gaps.append((a_.end, b_.start))
        tl.force(RItem("commute_home", "Commute → home", last.end, ret, "commute",
                       "review the day in your head", check=False, kind="commute"))

    def at_home(t: int) -> bool:
        return away is None or not (away[0] <= t < away[1])

    # ---- 3. Prayers (Diyanet) with combining when away ----
    def prayer(key: str, title: str, start: int, dur: int, note: str = "", wudu: bool = True) -> None:
        if wudu:
            ws = tl.last_free_end(start, 5, start - 30)
            if ws is not None:
                tl.add(RItem(f"wudu_{key}", "Wudu", ws - 5, ws, "prayer", "", check=False, kind="prayer"))
        s = tl.first_free(start, dur, start + 90) if not tl.free(start, start + dur) else start
        if s is None:
            s = start
            tl.force(RItem(key, title, s, s + dur, "prayer", note, check=True, prompt=True, kind="prayer"))
        else:
            tl.add(RItem(key, title, s, s + dur, "prayer", note, check=True, prompt=True, kind="prayer"))

    friday_jumuah = wd == "fri" and at_home(D - 60) and at_home(D + 45)

    if friday_jumuah:
        tl.add(RItem("ghusl", "Ghusl · clean clothes · perfume", D - 80, D - 60, "prayer", "Sunnah of Jumu'ah", kind="prayer"))
        tl.add(RItem("to_mosque", "Walk to the mosque · be early", D - 50, D - 30, "prayer", "read al-Kahf", kind="prayer"))
        tl.add(RItem("jumuah", "Jumu'ah · khutbah & prayer", D - 30, D + 35, "prayer", "listen fully", prompt=True, kind="prayer"))
        tl.add(RItem("from_mosque", "Walk home", D + 35, D + 50, "commute", "", check=False, kind="commute"))
        prayer("asr", "Asr", A, 10)
    elif at_home(D) and at_home(A):
        prayer("dhuhr", "Dhuhr", D, 15)
        prayer("asr", "Asr", A, 10)
    elif not cfg.combine_prayers:
        prayer("dhuhr", "Dhuhr" + ("" if at_home(D) else " · at uni"), D, 15, wudu=at_home(D))
        prayer("asr", "Asr" + ("" if at_home(A) else " · at uni"), A, 10, wudu=at_home(A))
    else:
        leave, ret = away  # type: ignore[misc]
        if at_home(D) and D + 25 <= leave:
            prayer("dhuhr_asr", "Dhuhr + Asr · combined", D, 20, "jam' taqdim · before leaving")
        elif ret + 20 <= A:
            prayer("dhuhr", "Dhuhr", max(D, ret + 5), 15, "on return")
            prayer("asr", "Asr", A, 10)
        elif ret + 25 <= M:
            prayer("dhuhr_asr", "Dhuhr + Asr · combined", max(A, ret + 5), 20, "jam' ta'khir · on return")
        else:
            gap = next(((s, e) for s, e in class_gaps if s >= D and e - s >= 8), None)
            if gap is not None:
                gs, ge = gap
                tl.force(RItem("dhuhr_asr", "Dhuhr + Asr · combined at uni", gs, min(ge, gs + 15), "prayer",
                               "prayer room · quick wudu", check=True, prompt=True, kind="prayer"))
            else:
                # Pray at uni whenever possible between Dhuhr and Asr
                t = max(D, leave + cfg.commute_min)
                tl.force(RItem("dhuhr_asr", "Dhuhr + Asr · find a prayer room", t, t + 10, "prayer",
                               "between classes", check=True, prompt=True, kind="prayer"))

    if at_home(M) and at_home(I):
        prayer("maghrib", "Maghrib", M, 10)
        prayer("isha", "Isha + witr", I, 15)
    elif not cfg.combine_prayers:
        prayer("maghrib", "Maghrib" + ("" if at_home(M) else " · on the way"), max(M, (away or (0, 0))[1]), 10)
        prayer("isha", "Isha + witr", max(I, (away or (0, 0))[1] + 15), 15)
    else:
        ret = away[1]  # type: ignore[index]
        if not at_home(M) and ret + 15 <= I:
            prayer("maghrib", "Maghrib", ret + 5, 10, "on return")
            prayer("isha", "Isha + witr", I, 15)
        else:
            prayer("maghrib_isha", "Maghrib + Isha · combined", max(I, ret + 5), 20, "jam' ta'khir · on return")

    # ---- 4. Morning chain (forward from wake) ----
    chain_m = [
        ("wake", "Wake up · feet on the floor", 2, "mind", "no snooze", True, False),
        ("bed", "Make your bed", 3, "life", "first win of the day", True, False),
        ("water_am", "Drink 500 ml water", 2, "body", "", True, False),
        ("teeth_am", "Brush teeth & wash face", 5, "life", "miswak", True, False),
        ("wudu_fajr", "Wudu", 5, "prayer", "", False, False),
        ("fajr", "Fajr · sunnah + fard", 12, "prayer", "", True, True),
        ("adhkar_am", "Morning adhkar", 10, "mind", "", True, False),
        ("quran", "Quran · read & reflect", 15, "mind", "one page, with meaning", True, True),
        ("mobility", "Mobility · 10 min", 10, "body", "hips · spine · shoulders", True, False),
        ("shower", "Shower & get dressed", 15, "life", "dress for the day", True, False),
        ("breakfast", "Breakfast", 20, "meal", "protein + slow carbs", True, False),
        ("plan_am", "Plan today · pick 3 priorities", 5, "mind", "read this list", True, False),
    ]
    own_text = section("routine_text")
    t = wake
    for key, title, dur, cat, note, check, prompt in chain_m:
        if key in own_text:
            title, note = str(own_text[key][0]), str(own_text[key][1])
        if key == "fajr":
            t = max(t, prayers.imsak)
        s = tl.first_free(t, dur, bed)
        if s is None:
            continue
        tl.add(RItem(key, title, s, s + dur, "prayer" if cat == "prayer" else cat, note, check, prompt,
                     "prayer" if key in ("fajr", "wudu_fajr") else ("meal" if cat == "meal" else "task")))
        t = s + dur
    morning_end = t

    # ---- 5. Night chain (backward from bedtime) ----
    chain_n = [
        ("plan_pm", "Plan tomorrow · check off today", 10, "mind", "", True, True),
        ("read_pm", "Read a book · paper, not screen", 20, "learn", "", True, False),
        ("prep_pm", "Screens off · lay out clothes & bag", 5, "life", "", True, False),
        ("teeth_pm", "Brush teeth · wudu before sleep", 10, "life", "sunnah", True, False),
        ("adhkar_pm", "Ayat al-Kursi & sleep adhkar", 5, "mind", "", True, False),
    ]
    end = bed
    for key, title, dur, cat, note, check, prompt in reversed(chain_n):
        if key in own_text:
            title, note = str(own_text[key][0]), str(own_text[key][1])
        e = tl.last_free_end(end, dur, morning_end)
        if e is None:
            continue
        tl.add(RItem(key, title, e - dur, e, cat, note, check, prompt))
        end = e - dur
    night_start = end

    # ---- 6. Departure prep, meals, nap ----
    if away is not None:
        leave = away[0]
        e = tl.last_free_end(leave, 10, morning_end)
        if e is not None:
            tl.add(RItem("pack", "Pack bag · charger · water · notes", e - 10, e, "life",
                         "check tomorrow's rooms", True, False))

    def place_meal(key: str, title: str, pref: int, dur: int, note: str, latest: int) -> bool:
        s = tl.first_free(pref, dur, latest)
        if s is not None:
            tl.add(RItem(key, title, s, s + dur, "meal", note, True, False, "meal"))
            return True
        return False

    # Lunch: at home after Dhuhr, or before leaving, or packed at uni, or on return
    lunch_done = False
    if away is None or at_home(D + 30):
        lunch_done = place_meal("lunch", "Lunch", D + 20, 25, "eat slowly · no phone", D + 150)
    if not lunch_done and away is not None and away[0] >= 11 * 60 + 30:
        lunch_done = place_meal("lunch", "Early lunch before leaving", away[0] - 50, 25, "", away[0])
    if not lunch_done and away is not None:
        for gs, ge in class_gaps:
            if ge - gs >= 10 and 11 * 60 + 30 <= gs <= 15 * 60:
                s = tl.first_free(gs, 10, ge)
                if s is not None:
                    tl.add(RItem("lunch", "Lunch · packed", s, min(ge, s + 15), "meal", "", True, False, "meal"))
                    lunch_done = True
                    break
    if not lunch_done and away is not None:
        lunch_done = place_meal("lunch", "Late lunch", away[1] + 5, 25, "you earned it", away[1] + 120)

    # Dinner: evening, after the last prayer anchor around it
    dinner_pref = max(19 * 60, (away[1] + 25) if away else 0)
    if M > 19 * 60:  # summer: after Maghrib
        dinner_pref = max(dinner_pref, M + 15)
    place_meal("dinner", "Dinner", dinner_pref, 30, "family table", night_start)

    # Qaylulah nap if night sleep is short
    sleep_len = (24 * 60 - bed) + wake
    if sleep_len < 7 * 60:
        nap = min(45, max(20, 7 * 60 - sleep_len))
        # Qaylulah around midday; otherwise the first free slot before late afternoon
        s = tl.first_free(11 * 60 + 30, nap, M - 60)
        if s is not None:
            label = "Qaylulah · short nap" if s < 15 * 60 else "Nap · recover sleep"
            tl.add(RItem("nap", label, s, s + nap, "rest", f"night was {sleep_len // 60}h{sleep_len % 60:02d}",
                         True, False, "rest"))

    # User-defined fixed tasks (non-class) from the Planner tab
    for ft in fixed_tasks:
        tl.force(RItem(f"user:{ft.id}", ft.title, ft.start, ft.end, ft.category, ft.note, True, True))

    # ---- 7. Flexible agenda into free gaps ----
    plan = list(cfg.study_plan.get(wd, []))
    agenda: List[Tuple[str, str, str, int, int, str, str, bool]] = []
    # (key, title, cat, pref, min, window, note, is_study)
    for i, subj in enumerate(plan):
        title, note = SUBJECTS.get(subj, (f"Deep work · {subj}", ""))
        agenda.append((f"dw{i + 1}", title, "learn" if subj in LEARN_SUBJECTS else "focus", 90, 40,
                       "morning" if i == 0 else "any", note, True))
    tr = cfg.training.get(wd)
    if classes:
        agenda.insert(min(1, len(agenda)), ("prep", "Prepare for today's classes", "learn", 30, 20, "before", "skim slides · questions", True))
        # Evening after uni: train first (not right before sleep), then review and homework
        if tr in TRAINING_ITEMS:
            title, dur, note = TRAINING_ITEMS[tr]
            agenda.append(("training", title, "body", dur, dur - 10, "after", note, False))
        agenda.append(("review", "Review today's lectures · active recall", "learn", 40, 25, "after", "write what you remember", True))
        agenda.append(("homework", "Course work · problem sets", "learn", 45, 25, "after", "", True))
    elif tr in TRAINING_ITEMS:
        title, dur, note = TRAINING_ITEMS[tr]
        agenda.append(("training", title, "body", dur, dur - 10, "afternoon", note, False))
    if wd == "sun":
        agenda.insert(0, ("weekly", "Weekly review · what worked, what to fix", "mind", 30, 25, "any", "be honest", False))
        agenda.append(("plan_week", "Plan next week · goals & blocks", "mind", 20, 15, "any", "", False))
    if wd in ("fri", "sat"):
        agenda.append(("project", "Build · personal project", "focus", 60, 30, "any", "ship something small", True))

    first_study_done = False
    story_given = False
    gaps = tl.gaps(morning_end, night_start)
    ai = 0
    for gs, ge in gaps:
        t = gs
        while ge - t >= 15 and ai < len(agenda):
            key, title, cat, pref, mn, window, note, is_study = agenda[ai]
            if away is not None:
                if window == "before" and t >= away[0]:
                    ai += 1
                    continue
                if window == "after" and t < away[1]:
                    break  # wait for a gap after returning
            if window == "afternoon" and t < 13 * 60:
                break
            room = ge - t
            if room < mn:
                break
            dur = min(pref, room)
            # leave room for a break after study if there's more agenda and the gap continues
            if is_study and room - dur < 10 and room > pref:
                dur = pref
            if not first_study_done and is_study:
                if dur >= mn + 3:
                    tl.add(RItem("focus_setup", "Phone on DND · desk clear", t, t + 3, "mind", "", True, False))
                    t += 3
                    dur = min(dur, ge - t)
                first_study_done = True
            tl.add(RItem(key, title, t, t + dur, cat, note, True, True, "task"))
            t += dur
            ai += 1
            # break after deep work
            if is_study and ge - t >= 10:
                blen = 15 if dur >= 75 else 10
                blen = min(blen, ge - t)
                is_story = not story_given and 9 * 60 + 30 <= t <= 18 * 60 and blen >= 10
                if is_story:
                    story_given = True
                    tl.add(RItem("story_break", "Break · a story on your screen", t, t + blen, "story",
                                 "watch, then move", False, False, "story"))
                else:
                    tl.add(RItem(f"break_{key}", "Break · walk, water, look far", t, t + blen, "break",
                                 "no phone", False, False, "break"))
                t += blen
        # Fill the remainder of the gap
        if ge - t >= 20:
            tl.add(RItem(f"free_{t}", "Free · family, walk, rest", t, ge, "rest", "recharge on purpose", False, False, "free"))

    # Ensure at least one story break exists (use the longest free block)
    if not story_given:
        frees = sorted((it for it in tl.items if it.kind == "free" and it.dur >= 20 and 9 * 60 <= it.start <= 20 * 60),
                       key=lambda it: -it.dur)
        if frees:
            f = frees[0]
            tl.items.remove(f)
            tl.add(RItem("story_break", "Break · a story on your screen", f.start, f.start + 10, "story",
                         "watch, then move", False, False, "story"))
            if f.end - (f.start + 10) >= 10:
                tl.add(RItem(f.key, f.title, f.start + 10, f.end, f.cat, f.note, False, False, "free"))

    items = sorted(tl.items, key=lambda it: (it.start, it.end))
    return [it for it in items if it.end > it.start]
