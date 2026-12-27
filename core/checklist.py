"""On-screen checklist: rows, selection, paging and double-press confirmation (pure logic).

The list has up to three sections:
- YESTERDAY: only items you never answered (so a late night or a forgotten tick can still be fixed);
- TODAY: every checklist item (optionally breaks/commute too);
- TOMORROW: view-only, to see when you wake, leave and what you study.

Keys (sent by core.hotkeys while the checklist is open):
  up/down move · pgup/pgdn page · home jump to now · end last row
  right ×2  mark done          left ×2  not done (skip) / undo a done or skipped item
A press arms the action for CONFIRM_S seconds; the same key again confirms it. Any move cancels it.
After answering an item that was waiting for an answer, the selection jumps to the next one.

Drawing lives in scenes/checklist_screen.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, List, Optional, Tuple

from .planner import PlannerStore, TaskView


@dataclass(frozen=True)
class Row:
    key: str
    kind: str  # "header" | "item"
    day: date
    section: str  # "yesterday" | "today" | "tomorrow"
    view: Optional[TaskView] = None
    label: str = ""
    note: str = ""

    @property
    def is_item(self) -> bool:
        return self.kind == "item"

    @property
    def readonly(self) -> bool:
        return self.section == "tomorrow" or self.view is None or not self.view.check

    @property
    def needs_answer(self) -> bool:
        v = self.view
        return (
            self.kind == "item"
            and self.section != "tomorrow"
            and v is not None
            and v.check
            and v.status == "past"
            and not v.settled
        )


@dataclass(frozen=True)
class Confirm:
    action: str  # "done" | "skip" | "undo"
    row_key: str
    t0: float


ACTION_STATE = {"done": "done", "skip": "skipped", "undo": "pending"}


class Checklist:
    CONFIRM_S = 2.5
    FLASH_S = 1.8

    def __init__(self, planner: PlannerStore) -> None:
        self.planner = planner
        self.is_open = False
        self.rows: List[Row] = []
        self.sel = 0
        self.top = 0
        self.capacity = 9
        self.confirm: Optional[Confirm] = None
        self.flash: Optional[Tuple[str, str, float]] = None  # (text, tone, until)
        self.double_press = True
        self.show_all = False
        self.opened_at = 0.0
        self.last_input = 0.0
        self._rows_key: Any = None
        self._sel_key: Optional[str] = None

    # ---- lifecycle ----

    def open(self, t: float, now: Optional[datetime] = None) -> None:
        now = now or datetime.now()
        self.is_open = True
        self.opened_at = self.last_input = t
        self.confirm = None
        self.flash = None
        self._rows_key = None
        self.refresh(now)
        self._select_index(self._now_index(now), center=True)

    def close(self) -> None:
        self.is_open = False
        self.confirm = None
        self.flash = None

    def set_capacity(self, n: int) -> None:
        n = max(3, int(n))
        if n != self.capacity:
            self.capacity = n
            self._scroll_to_sel(center=True)

    # ---- rows ----

    def refresh(self, now: Optional[datetime] = None) -> None:
        """Rebuild rows when the planner changed or the minute ticked; the selection stays on its item."""
        now = now or datetime.now()
        key = (self.planner.version, now.strftime("%Y-%m-%d %H:%M"), self.show_all)
        if key == self._rows_key:
            return
        self._rows_key = key
        top_key = self.rows[self.top].key if 0 <= self.top < len(self.rows) else None
        self.rows = self._build(now)
        tidx = next((i for i, r in enumerate(self.rows) if r.key == top_key), None)
        if tidx is not None:
            self.top = tidx
        idx = next((i for i, r in enumerate(self.rows) if r.key == self._sel_key), None)
        if idx is None:
            idx = self._now_index(now)
        self._select_index(idx)

    def _build(self, now: datetime) -> List[Row]:
        today = now.date()
        yday, tmrw = today - timedelta(days=1), today + timedelta(days=1)
        keep = (lambda v: True) if self.show_all else (lambda v: v.check)
        rows: List[Row] = []

        # Yesterday's unanswered items, only if you were using the checklist yesterday (no nagging about
        # a day you never tracked), newest 12 at most.
        y_views = self.planner.day_views(yday, now)
        y_open = [v for v in y_views if v.check and not v.settled]
        if not any(v.settled for v in y_views):
            y_open = []
        y_open = y_open[-12:]
        if y_open:
            rows.append(Row(f"hdr:{yday}", "header", yday, "yesterday", label="YESTERDAY",
                            note=f"{len(y_open)} TO ANSWER"))
            rows += [Row(f"{yday}|{v.id}", "item", yday, "yesterday", v) for v in y_open]

        t_views = [v for v in self.planner.day_views(today, now) if keep(v)]
        checks = [v for v in t_views if v.check]
        done = sum(1 for v in checks if v.done)
        rows.append(Row(f"hdr:{today}", "header", today, "today",
                        label="TODAY · " + now.strftime("%a %d %b").upper(), note=f"{done}/{len(checks)}"))
        rows += [Row(f"{today}|{v.id}", "item", today, "today", v) for v in t_views]

        m_views = [v for v in self.planner.day_views(tmrw, now) if keep(v) or v.kind == "commute"]
        if m_views:
            rows.append(Row(f"hdr:{tmrw}", "header", tmrw, "tomorrow",
                            label="TOMORROW · " + tmrw.strftime("%a %d %b").upper(), note="VIEW ONLY"))
            rows += [Row(f"{tmrw}|{v.id}", "item", tmrw, "tomorrow", v) for v in m_views]
        return rows

    def _now_index(self, now: datetime) -> int:
        """Where 'now' is: the item waiting for an answer, else the current item, else the next one."""
        today_rows = [(i, r) for i, r in enumerate(self.rows) if r.is_item and r.section == "today"]
        minute = now.hour * 60 + now.minute
        recent = [i for i, r in today_rows if r.needs_answer and minute - r.view.end_min <= 45]
        if recent:
            return recent[-1]
        cur = [i for i, r in today_rows if r.view.status == "current" and r.view.check and not r.view.settled]
        if cur:
            return cur[-1]
        cur = [i for i, r in today_rows if r.view.status == "current"]
        if cur:
            return cur[-1]
        nxt = [i for i, r in today_rows if r.view.status == "upcoming"]
        if nxt:
            return nxt[0]
        if today_rows:
            return today_rows[-1][0]
        return next((i for i, r in enumerate(self.rows) if r.is_item), 0)

    # ---- selection & scrolling ----

    def current_row(self) -> Optional[Row]:
        if 0 <= self.sel < len(self.rows):
            return self.rows[self.sel]
        return None

    def _select_index(self, idx: int, *, center: bool = False) -> None:
        if not self.rows:
            self.sel, self.top, self._sel_key = 0, 0, None
            return
        idx = max(0, min(len(self.rows) - 1, idx))
        if not self.rows[idx].is_item:
            nxt = next((i for i in range(idx + 1, len(self.rows)) if self.rows[i].is_item), None)
            prv = next((i for i in range(idx - 1, -1, -1) if self.rows[i].is_item), None)
            idx = nxt if nxt is not None else (prv if prv is not None else idx)
        self.sel = idx
        self._sel_key = self.rows[idx].key
        self._scroll_to_sel(center=center)

    def _scroll_to_sel(self, *, center: bool = False) -> None:
        n, cap = len(self.rows), self.capacity
        max_top = max(0, n - cap)
        if center:
            self.top = self.sel - cap // 3
        elif self.sel < self.top:
            self.top = self.sel - (cap - 2)  # page up: the selection lands near the bottom
        elif self.sel >= self.top + cap:
            self.top = self.sel - 1  # page down: one row of context above
        # Keep a section header visible right above the selection when it starts a section
        if self.sel == self.top and self.sel > 0 and not self.rows[self.sel - 1].is_item:
            self.top -= 1
        self.top = max(0, min(max_top, self.top))

    def move(self, delta: int) -> bool:
        if not self.rows:
            return False
        step = 1 if delta > 0 else -1
        idx, remaining = self.sel, abs(delta)
        while remaining > 0:
            j = idx + step
            while 0 <= j < len(self.rows) and not self.rows[j].is_item:
                j += step
            if not (0 <= j < len(self.rows)):
                break
            idx = j
            remaining -= 1
        if idx == self.sel:
            return False
        self._select_index(idx)
        return True

    # ---- input ----

    def handle(self, event: str, repeat: bool, t: float, now: Optional[datetime] = None) -> Optional[str]:
        """Apply one key. Returns 'changed' when a planner state was written."""
        now = now or datetime.now()
        self.last_input = t
        self.refresh(now)
        if event in ("up", "down", "pgup", "pgdn", "home", "end"):
            self.confirm = None
            if event == "up":
                self.move(-1)
            elif event == "down":
                self.move(1)
            elif event == "pgup":
                self.move(-(self.capacity - 1))
            elif event == "pgdn":
                self.move(self.capacity - 1)
            elif event == "home":
                self._select_index(self._now_index(now), center=True)
            else:
                last = max((i for i, r in enumerate(self.rows) if r.is_item), default=0)
                self._select_index(last)
            return None
        if event in ("right", "left"):
            if repeat:
                return None  # holding a key never confirms anything
            return self._press(event, t, now)
        return None

    def _press(self, key: str, t: float, now: datetime) -> Optional[str]:
        row = self.current_row()
        if row is None or not row.is_item or row.view is None:
            return None
        v = row.view
        if row.section == "tomorrow":
            self.confirm = None
            self._flash("TOMORROW IS VIEW-ONLY", "dim", t)
            return None
        if not v.check:
            self.confirm = None
            self._flash("NOTHING TO TICK HERE", "dim", t)
            return None
        if key == "right":
            if v.done:
                self.confirm = None
                self._flash("ALREADY DONE", "ok", t)
                return None
            action = "done"
        else:
            action = "undo" if v.settled else "skip"
        if self.double_press:
            c = self.confirm
            if c is None or c.action != action or c.row_key != row.key or t - c.t0 > self.CONFIRM_S:
                self.confirm = Confirm(action, row.key, t)
                return None
        self.confirm = None
        was_waiting = row.needs_answer
        self.planner.set_state(v.id, ACTION_STATE[action], row.day)
        label = {"done": "DONE", "skip": "NOT DONE", "undo": "UNDONE"}[action]
        self._flash(f"{label} · {v.title}", {"done": "ok", "skip": "bad", "undo": "dim"}[action], t)
        if was_waiting and action != "undo":
            self._advance_after(row)
        self.refresh(now)
        return "changed"

    def _advance_after(self, answered: Row) -> None:
        """Select the next item of the same day still waiting for an answer (later first, then earlier)."""
        order = list(range(self.sel + 1, len(self.rows))) + list(range(self.sel - 1, -1, -1))
        for i in order:
            r = self.rows[i]
            if r.key != answered.key and r.section == answered.section and r.needs_answer:
                self._sel_key = r.key
                self._select_index(i)
                return

    def _flash(self, text: str, tone: str, t: float) -> None:
        self.flash = (text, tone, t + self.FLASH_S)

    def tick(self, t: float) -> None:
        if self.confirm is not None and t - self.confirm.t0 > self.CONFIRM_S:
            self.confirm = None
        if self.flash is not None and t >= self.flash[2]:
            self.flash = None

    # ---- facts for the screen ----

    def waiting_count(self) -> int:
        return sum(1 for r in self.rows if r.needs_answer)

    def confirm_left(self, t: float) -> float:
        """0..1 of the confirmation window still left (0 when nothing is armed)."""
        if self.confirm is None:
            return 0.0
        return max(0.0, 1.0 - (t - self.confirm.t0) / self.CONFIRM_S)
