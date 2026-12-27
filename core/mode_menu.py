"""The round screen-mode selector (pure state, no drawing; unit-testable).

Up+Down together opens it (core.hotkeys). Inside, the same keys as the checklist:
  Up / Down   turn the wheel one step (Up = back, Down = forward)
  Right Right choose the highlighted mode (second press within CONFIRM_S)
  Left Left   leave without changing anything
  Esc, or Up+Down again: leave
After IDLE_S seconds without a key the selector disappears and the current mode stays.

Modes lock what the screen shows:
  auto      everything as before (agents, War Thunder, planner, playlist take turns by themselves)
  calendar  only the daily tracker (planner faces)
  claude    only Claude Code (all sessions, up to six)
  tokens    only the Claude token tracker
  tokens_agy / tokens_gpt   the same for Antigravity (Gemini) and ChatGPT Codex
  media     only your playlist (GIFs, templates), no takeovers
Actions run once and leave the mode as it is:
  checklist open the arrow-key checklist
  story     play a mini movie
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class ModeItem:
    key: str
    label: str
    blurb: str
    action: bool = False  # True: runs once (checklist, story); False: a mode that stays


ITEMS: Tuple[ModeItem, ...] = (
    ModeItem("auto", "AUTO", "Everything takes turns by itself"),
    ModeItem("checklist", "CHECKLIST", "Tick off today's tasks", action=True),
    ModeItem("calendar", "CALENDAR", "Only your daily tracker"),
    ModeItem("claude", "CLAUDE", "Only Claude, up to 6 sessions"),
    ModeItem("tokens", "CLAUDE $", "Claude tokens and their value"),
    ModeItem("tokens_agy", "AGY $", "Antigravity tokens and value"),
    ModeItem("tokens_gpt", "GPT $", "ChatGPT Codex tokens and value"),
    ModeItem("tokens_war", "WAR $", "Weekly burn: all three fight"),
    ModeItem("media", "PLAYLIST", "Only your GIFs and templates"),
    ModeItem("story", "STORY", "Play a mini movie now", action=True),
)
MODES = tuple(i.key for i in ITEMS if not i.action)
BY_KEY = {i.key: i for i in ITEMS}


def normalize_mode(key: str) -> str:
    return key if key in MODES else "auto"


@dataclass
class Confirm:
    action: str  # "pick" | "back"
    since: float


class ModeMenu:
    CONFIRM_S = 2.5
    IDLE_S = 7.0

    def __init__(self) -> None:
        self.is_open = False
        self.index = 0
        self.current = "auto"
        self.opened_at = 0.0
        self.last_input = 0.0
        self.confirm: Optional[Confirm] = None
        self.double_press = True

    @property
    def item(self) -> ModeItem:
        return ITEMS[self.index]

    def open(self, t: float, current: str) -> None:
        self.current = normalize_mode(current)
        self.index = next(i for i, it in enumerate(ITEMS) if it.key == self.current)
        self.is_open = True
        self.opened_at = self.last_input = t
        self.confirm = None

    def close(self) -> None:
        self.is_open = False
        self.confirm = None

    def idle_left(self, t: float) -> float:
        return max(0.0, self.IDLE_S - (t - self.last_input))

    def confirm_left(self, t: float) -> float:
        if self.confirm is None:
            return 0.0
        return max(0.0, 1.0 - (t - self.confirm.since) / self.CONFIRM_S)

    def tick(self, t: float) -> Optional[str]:
        """Returns 'timeout' when the selector should disappear (current mode kept)."""
        if not self.is_open:
            return None
        if self.confirm is not None and t - self.confirm.since > self.CONFIRM_S:
            self.confirm = None
        if t - self.last_input >= self.IDLE_S:
            self.close()
            return "timeout"
        return None

    def handle(self, name: str, repeat: bool, t: float) -> Tuple[str, Optional[str]]:
        """One key -> (result, picked key). result: 'moved' | 'armed' | 'pick' | 'back' | 'ignored'."""
        if not self.is_open:
            return "ignored", None
        self.last_input = t
        if name in ("up", "down", "pgup", "pgdn", "home", "end"):
            self.confirm = None
            n = len(ITEMS)
            if name in ("up", "pgup"):
                self.index = (self.index - 1) % n
            elif name in ("down", "pgdn"):
                self.index = (self.index + 1) % n
            elif name == "home":
                self.index = 0
            else:
                self.index = n - 1
            return "moved", None
        if name in ("right", "left"):
            want = "pick" if name == "right" else "back"
            if repeat:
                return "ignored", None
            if not self.double_press or (self.confirm is not None and self.confirm.action == want
                                         and t - self.confirm.since <= self.CONFIRM_S):
                self.confirm = None
                key = self.item.key if want == "pick" else None
                self.close()
                return want, key
            self.confirm = Confirm(want, t)
            return "armed", None
        return "ignored", None
