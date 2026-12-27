"""Zero-token Claude Code activity watcher.

Tails the newest Claude Code session transcript (~/.claude/projects/<project>/<session>.jsonl)
that Claude Code already writes to disk, and derives a live AgySnapshot (same shape the
Antigravity HUD renders): WORKING / DONE / READY / OFFLINE, the current checklist
(update_plan / TodoWrite), the active tool, and a short feed of recent tool calls.

Nothing here calls Claude or any API: it is pure local file + process inspection.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from .antigravity_watcher import (
    AgyActivityEntry,
    AgySnapshot,
    AgyState,
    AgyStep,
    _clean_markdown,
    _parse_iso_ts,
    _short_local_time,
)

logger = logging.getLogger("mini_display.claude")

_CLAUDE_PROC_NAMES = {"claude.exe", "claude"}

# Record types that never matter for activity and can be huge (request blobs embed images)
_SKIP_MARKERS = (
    '"type":"api-request',
    '"type":"data-flow-records"',
    '"type":"file-history',
    '"type":"atis-latch"',
)

_PLAN_TOOLS = {"mcp__ccd_turn__update_plan", "TodoWrite"}

_TOOL_META: Dict[str, Tuple[str, str]] = {
    "Bash": ("RUN", "TERMINAL"),
    "PowerShell": ("RUN", "TERMINAL"),
    "Read": ("READ", "READING"),
    "Edit": ("EDIT", "EDITING"),
    "MultiEdit": ("EDIT", "EDITING"),
    "Write": ("WRITE", "WRITING"),
    "NotebookEdit": ("EDIT", "EDITING"),
    "Grep": ("FIND", "SEARCHING"),
    "Glob": ("FIND", "SEARCHING"),
    "WebSearch": ("WEB", "WEB SEARCH"),
    "WebFetch": ("WEB", "FETCHING"),
    "Agent": ("AGENT", "SUBAGENT"),
    "Task": ("AGENT", "SUBAGENT"),
    "Skill": ("SKILL", "SKILL"),
    "AskUserQuestion": ("ASK", "WAITING"),
    "Artifact": ("PAGE", "PUBLISHING"),
    "ToolSearch": ("TOOLS", "LOADING TOOLS"),
}


def default_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def _summarize_tool(name: str, inp: Dict[str, Any]) -> str:
    def s(key: str) -> str:
        v = inp.get(key)
        return str(v).strip() if v else ""

    if name in ("Bash", "PowerShell"):
        return s("description") or (s("command").splitlines() or ["Shell command"])[0][:56]
    if name in ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit"):
        p = s("file_path") or s("notebook_path")
        return Path(p).name if p else name
    if name in ("Grep", "Glob"):
        return s("pattern")[:56] or name
    if name in ("Agent", "Task"):
        return s("description") or "Subagent"
    if name == "WebSearch":
        return s("query")[:56] or "Web search"
    if name == "WebFetch":
        url = s("url")
        return url.split("/")[2] if url.count("/") >= 2 else (url or "Fetch")
    if name == "Skill":
        return f"Skill: {s('skill')}"
    if name == "AskUserQuestion":
        return "Waiting for your answer"
    if name.startswith("mcp__"):
        return name.split("__")[-1].replace("_", " ").title()
    return name.replace("_", " ")


def _tool_meta(name: str) -> Tuple[str, str]:
    if name in _TOOL_META:
        return _TOOL_META[name]
    if name.startswith("mcp__"):
        return ("MCP", "MCP TOOL")
    return (name[:5].upper(), name.upper()[:14])


def _apply_plan_update(steps: List[AgyStep], name: str, inp: Dict[str, Any]) -> List[AgyStep]:
    """Apply an update_plan / TodoWrite call to the current checklist."""
    if name == "TodoWrite":
        todos = inp.get("todos")
        if isinstance(todos, list):
            out = []
            for t in todos:
                if isinstance(t, dict) and t.get("content"):
                    st = str(t.get("status", "pending"))
                    title = str(t.get("activeForm") if st == "in_progress" and t.get("activeForm") else t["content"])
                    out.append(AgyStep(title=title, status=st))
            return out or steps
        return steps

    items = inp.get("items")
    if isinstance(items, list):
        out = [
            AgyStep(title=str(it.get("content")), status=str(it.get("status", "pending")))
            for it in items
            if isinstance(it, dict) and it.get("content")
        ]
        return out or steps

    cur = [AgyStep(st.title, st.status) for st in steps]
    if inp.get("advance"):
        idx = next((i for i, st in enumerate(cur) if st.status == "in_progress"), None)
        if idx is not None:
            cur[idx] = AgyStep(cur[idx].title, "completed")
        nxt = next((i for i, st in enumerate(cur) if st.status == "pending"), None)
        if nxt is not None:
            cur[nxt] = AgyStep(cur[nxt].title, "in_progress")
    done = inp.get("done")
    if isinstance(done, list):
        for n in done:
            if isinstance(n, int) and 1 <= n <= len(cur):
                cur[n - 1] = AgyStep(cur[n - 1].title, "completed")
    start = inp.get("start")
    if isinstance(start, int) and 1 <= start <= len(cur):
        cur = [AgyStep(st.title, "pending" if st.status == "in_progress" else st.status) for st in cur]
        cur[start - 1] = AgyStep(cur[start - 1].title, "in_progress")
    return cur


def _normalize_status(st: AgyStep) -> AgyStep:
    # HUD renderer understands done / in_progress / pending / failed
    return AgyStep(st.title, "done" if st.status in ("completed", "done") else st.status)


class ClaudeCodeWatcher:
    """Lightweight watcher that turns Claude Code transcripts into a live HUD snapshot."""

    def __init__(
        self,
        projects_dir: Optional[Path] = None,
        *,
        done_hold_s: float = 18.0,
        stale_working_s: float = 240.0,
        fixed_file: Optional[Path] = None,
    ) -> None:
        self.projects_dir = projects_dir if projects_dir is not None else default_projects_dir()
        self.fixed_file = fixed_file  # follow this one transcript (multi-session view) instead of the newest
        self.title = ""
        self.cwd = ""
        self.done_hold_s = max(4.0, float(done_hold_s))
        self.stale_working_s = max(30.0, float(stale_working_s))

        self._last_proc_check = 0.0
        self._proc_running = False
        self._last_scan = 0.0
        self._active_file: Optional[Path] = None
        self._active_mtime = 0.0
        self._active_size = 0
        self._snapshot: Optional[AgySnapshot] = None
        self._last_done_key: Tuple[str, str] = ("", "")
        self._done_detected_mono = 0.0
        self._done_seq = 0

    def set_done_hold_s(self, seconds: float) -> None:
        self.done_hold_s = max(4.0, float(seconds))

    # ---- discovery ----

    def _check_process(self, now_mono: float) -> bool:
        if (now_mono - self._last_proc_check) < 2.5:
            return self._proc_running
        self._last_proc_check = now_mono
        found = False
        try:
            for proc in psutil.process_iter(attrs=["name"]):
                if (proc.info.get("name") or "").lower() in _CLAUDE_PROC_NAMES:
                    found = True
                    break
        except Exception as exc:  # noqa: BLE001
            logger.debug("Claude process check warning: %s", exc)
        self._proc_running = found
        return found

    def _find_latest_transcript(self, now_mono: float) -> Optional[Path]:
        if self.fixed_file is not None:
            return self.fixed_file if self.fixed_file.exists() else None
        if self._active_file is not None and (now_mono - self._last_scan) < 2.0 and self._active_file.exists():
            return self._active_file
        self._last_scan = now_mono
        best: Optional[Path] = None
        best_mtime = -1.0
        try:
            for proj in self.projects_dir.iterdir():
                if not proj.is_dir():
                    continue
                for f in proj.glob("*.jsonl"):
                    try:
                        mt = f.stat().st_mtime
                    except OSError:
                        continue
                    if mt > best_mtime:
                        best, best_mtime = f, mt
        except OSError:
            pass
        self._active_file = best
        return best

    # ---- parsing ----

    @staticmethod
    def _read_tail(path: Path) -> List[Dict[str, Any]]:
        """Read the tail of the transcript, growing the window if huge records crowd it out."""
        try:
            size = path.stat().st_size
        except OSError:
            return []
        window = 262144
        while True:
            try:
                with path.open("rb") as fh:
                    if size > window:
                        fh.seek(size - window)
                        fh.readline()
                    raw = fh.read().decode("utf-8", errors="ignore")
            except OSError:
                return []
            records: List[Dict[str, Any]] = []
            for line in raw.splitlines():
                if not line or any(m in line[:60] for m in _SKIP_MARKERS):
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            has_human = any(r.get("type") == "user" and r.get("turnOrigin") == "human" for r in records)
            if has_human or size <= window or window >= 4 * 1024 * 1024:
                return records
            window *= 4

    def _parse(self, path: Path, proc_running: bool, now_mono: float) -> AgySnapshot:
        records = self._read_tail(path)
        session_id = path.stem

        title = ""
        last_prompt = ""
        for r in records:
            if r.get("type") == "custom-title" and r.get("customTitle"):
                title = str(r["customTitle"])
            elif r.get("type") == "last-prompt" and r.get("lastPrompt"):
                last_prompt = str(r["lastPrompt"])
            if r.get("cwd"):
                self.cwd = str(r["cwd"])
        self.title = title

        convo = [
            r for r in records
            if r.get("type") in ("user", "assistant", "system") and not r.get("isSidechain")
        ]

        # Start of latest human turn
        turn_start = 0
        user_task = ""
        task_started_ts = 0.0
        for i in range(len(convo) - 1, -1, -1):
            r = convo[i]
            if r.get("type") == "user" and r.get("turnOrigin") == "human" and not r.get("isMeta"):
                turn_start = i
                task_started_ts = _parse_iso_ts(r.get("timestamp"))
                content = (r.get("message") or {}).get("content")
                if isinstance(content, str):
                    user_task = content
                elif isinstance(content, list):
                    user_task = " ".join(
                        str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text"
                    )
                break
        user_task = _clean_markdown(user_task or last_prompt, max_len=140)

        steps: List[AgyStep] = []
        # Plan state carries across turns until replaced, so seed from earlier in the tail
        for r in convo[:turn_start]:
            for b in self._content_blocks(r):
                if b.get("type") == "tool_use" and b.get("name") in _PLAN_TOOLS:
                    steps = _apply_plan_update(steps, str(b.get("name")), b.get("input") or {})

        feed: List[AgyActivityEntry] = []
        active_badge, active_label, active_detail = "THINK", "THINKING", ""
        last_text = ""
        tool_calls = 0
        last_event_ts = task_started_ts
        last_stop_reason = ""
        last_kind = ""
        task_finished_ts = 0.0
        pending_tools: Dict[str, Tuple[str, str]] = {}

        for r in convo[turn_start:]:
            ts = _parse_iso_ts(r.get("timestamp"))
            if ts > 0:
                last_event_ts = ts
            rtype = r.get("type")
            if rtype == "system":
                if r.get("subtype") == "stop_hook_summary":
                    last_kind = "stop"
                continue
            if rtype == "assistant":
                msg = r.get("message") or {}
                last_stop_reason = str(msg.get("stop_reason") or last_stop_reason)
                last_kind = "assistant"
                for b in self._content_blocks(r):
                    bt = b.get("type")
                    if bt == "text" and str(b.get("text", "")).strip():
                        last_text = str(b["text"])
                        if last_stop_reason == "end_turn":
                            task_finished_ts = ts or time.time()
                    elif bt == "thinking":
                        active_badge, active_label = "THINK", "THINKING"
                    elif bt == "tool_use":
                        name = str(b.get("name") or "tool")
                        inp = b.get("input") or {}
                        if not isinstance(inp, dict):
                            inp = {}
                        if name in _PLAN_TOOLS:
                            steps = _apply_plan_update(steps, name, inp)
                            continue
                        tool_calls += 1
                        badge, label = _tool_meta(name)
                        detail = _summarize_tool(name, inp)
                        active_badge, active_label, active_detail = badge, label, detail
                        pending_tools[str(b.get("id", ""))] = (badge, detail)
                        feed.append(AgyActivityEntry(badge=badge, text=detail, ts_short=_short_local_time(ts)))
            elif rtype == "user":
                last_kind = "user"
                for b in self._content_blocks(r):
                    if b.get("type") == "tool_result" and b.get("is_error"):
                        badge, detail = pending_tools.get(str(b.get("tool_use_id", "")), ("ERR", "Tool error"))
                        feed.append(
                            AgyActivityEntry(badge="ERR", text=f"{detail} failed"[:60], ts_short=_short_local_time(ts), is_error=True)
                        )

        wall_now = time.time()
        try:
            file_age = max(0.0, wall_now - path.stat().st_mtime)
        except OSError:
            file_age = 9999.0

        turn_complete = last_stop_reason == "end_turn" and last_kind in ("assistant", "stop")
        if turn_complete and steps:
            # The app checks off the last step when a turn ends normally
            steps = [AgyStep(s.title, "completed" if s.status == "in_progress" else s.status) for s in steps]

        if not proc_running:
            state = AgyState.OFFLINE
            done_remaining = 0.0
            elapsed = max(0.0, (task_finished_ts or last_event_ts) - task_started_ts) if task_started_ts else 0.0
        elif not turn_complete and file_age <= self.stale_working_s and task_started_ts:
            state = AgyState.WORKING
            done_remaining = 0.0
            elapsed = max(0.0, wall_now - task_started_ts)
        elif turn_complete:
            done_key = (session_id, str(task_finished_ts or last_event_ts))
            if done_key != self._last_done_key:
                self._last_done_key = done_key
                finish_age = max(0.0, wall_now - (task_finished_ts or last_event_ts or wall_now))
                if finish_age <= self.done_hold_s:
                    self._done_detected_mono = now_mono - finish_age
                    self._done_seq += 1
                else:
                    self._done_detected_mono = 0.0  # finished before we started watching
            done_age = (now_mono - self._done_detected_mono) if self._done_detected_mono > 0 else 9999.0
            if done_age < self.done_hold_s:
                state = AgyState.DONE
                done_remaining = max(0.0, self.done_hold_s - done_age)
            else:
                state = AgyState.READY
                done_remaining = 0.0
            elapsed = max(0.0, (task_finished_ts or last_event_ts) - task_started_ts) if task_started_ts else 0.0
        else:
            state = AgyState.READY
            done_remaining = 0.0
            elapsed = max(0.0, last_event_ts - task_started_ts) if task_started_ts else 0.0

        steps = [_normalize_status(s) for s in steps]
        focus = next((s.title for s in steps if s.status == "in_progress"), "")
        if not focus and last_text and state == AgyState.WORKING:
            focus = _clean_markdown(last_text, max_len=120)

        # Collapse consecutive duplicate feed entries ("Read x3")
        collapsed: List[AgyActivityEntry] = []
        count = 1
        for e in feed:
            if collapsed and collapsed[-1].badge == e.badge and collapsed[-1].text.split(" (x")[0] == e.text:
                count += 1
                collapsed[-1] = AgyActivityEntry(e.badge, f"{e.text} (x{count})", e.ts_short, e.is_error)
            else:
                count = 1
                collapsed.append(e)

        return AgySnapshot(
            state=state,
            process_running=proc_running,
            conversation_id=title or session_id,
            user_task=user_task or title or "Active session",
            focus_text=focus or active_detail or "Thinking…",
            active_tool_badge=active_badge,
            active_tool_label=active_label,
            active_detail=active_detail or focus or "Working…",
            steps=tuple(steps),
            feed=tuple(collapsed[-5:]),
            final_summary=_clean_markdown(last_text, max_len=240) if turn_complete else "",
            task_started_ts=task_started_ts,
            task_finished_ts=task_finished_ts,
            last_event_ts=last_event_ts,
            elapsed_s=elapsed,
            done_remaining_s=done_remaining,
            tool_calls_in_turn=tool_calls,
            done_seq=self._done_seq,
        )

    @staticmethod
    def _content_blocks(r: Dict[str, Any]) -> List[Dict[str, Any]]:
        c = (r.get("message") or {}).get("content")
        return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []

    def poll(self) -> AgySnapshot:
        """Poll with minimal I/O: re-parse only when the transcript changed or a live state is ticking."""
        now_mono = time.monotonic()
        proc = self._check_process(now_mono)
        path = self._find_latest_transcript(now_mono)
        if path is None:
            return AgySnapshot(state=AgyState.READY if proc else AgyState.OFFLINE, process_running=proc)
        try:
            st = path.stat()
        except OSError:
            return AgySnapshot(state=AgyState.READY if proc else AgyState.OFFLINE, process_running=proc)

        changed = (
            self._snapshot is None
            or st.st_mtime != self._active_mtime
            or st.st_size != self._active_size
            or self._snapshot.process_running != proc
        )
        snap = self._snapshot
        if (
            not changed
            and snap is not None
            and snap.state == AgyState.WORKING
            and snap.task_started_ts
            and (time.time() - st.st_mtime) <= self.stale_working_s
        ):
            # Nothing new on disk: just advance the timer instead of re-parsing
            return replace(snap, elapsed_s=max(0.0, time.time() - snap.task_started_ts))
        need = changed or (snap is not None and snap.state in (AgyState.WORKING, AgyState.DONE))
        if need:
            self._active_mtime, self._active_size = st.st_mtime, st.st_size
            try:
                self._snapshot = self._parse(path, proc, now_mono)
            except Exception:  # noqa: BLE001
                logger.exception("Claude transcript parse failed")
                self._snapshot = AgySnapshot(state=AgyState.READY if proc else AgyState.OFFLINE, process_running=proc)
        return self._snapshot


# ---------------------------------------------------------------------------
# Several sessions at once (up to 6 slots on the screen)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionCard:
    slot: int  # 1..6, stable while the session stays on screen
    key: str  # transcript path
    name: str  # session title, else the project folder
    project: str  # project folder name
    snap: AgySnapshot


def _project_name(cwd: str, transcript: Path) -> str:
    if cwd:
        return Path(cwd).name or cwd
    raw = transcript.parent.name  # e.g. C--Users-me-Desktop-MyProject
    return raw.split("-")[-1] or raw


class ClaudeMultiWatcher:
    """Follows every Claude Code session touched in the last `active_window_s` (newest 6), one tracker each."""

    def __init__(
        self,
        projects_dir: Optional[Path] = None,
        *,
        max_sessions: int = 6,
        active_window_s: float = 1800.0,
        done_hold_s: float = 18.0,
    ) -> None:
        self.projects_dir = projects_dir if projects_dir is not None else default_projects_dir()
        self.max_sessions = max(1, int(max_sessions))
        self.active_window_s = float(active_window_s)
        self.done_hold_s = done_hold_s
        self._trackers: Dict[Path, ClaudeCodeWatcher] = {}
        self._slots: Dict[Path, int] = {}
        self._last_scan = 0.0
        self._paths: List[Path] = []
        self._last_proc_check = 0.0
        self._proc_running = False
        self._cards: Tuple[SessionCard, ...] = ()

    def set_done_hold_s(self, seconds: float) -> None:
        self.done_hold_s = seconds
        for t in self._trackers.values():
            t.set_done_hold_s(seconds)

    def _scan(self) -> List[Path]:
        cutoff = time.time() - self.active_window_s
        found: List[Tuple[float, Path]] = []
        try:
            for proj in self.projects_dir.iterdir():
                if not proj.is_dir():
                    continue
                for f in proj.glob("*.jsonl"):
                    try:
                        mt = f.stat().st_mtime
                    except OSError:
                        continue
                    if mt >= cutoff:
                        found.append((mt, f))
        except OSError:
            pass
        found.sort(reverse=True)
        return [f for _, f in found[: self.max_sessions]]

    def _proc(self, now_mono: float) -> bool:
        if now_mono - self._last_proc_check >= 2.5:
            self._last_proc_check = now_mono
            try:
                self._proc_running = any(
                    (p.info.get("name") or "").lower() in _CLAUDE_PROC_NAMES for p in psutil.process_iter(attrs=["name"])
                )
            except Exception:  # noqa: BLE001
                pass
        return self._proc_running

    def poll(self) -> Tuple[SessionCard, ...]:
        now_mono = time.monotonic()
        if now_mono - self._last_scan >= 3.0:
            self._last_scan = now_mono
            self._paths = self._scan()
            keep = set(self._paths)
            for gone in [p for p in self._trackers if p not in keep]:
                self._trackers.pop(gone, None)
                self._slots.pop(gone, None)
            used = set(self._slots.values())
            for p in self._paths:
                if p not in self._slots:
                    slot = next(i for i in range(1, self.max_sessions + 1) if i not in used)
                    self._slots[p] = slot
                    used.add(slot)
                    self._trackers[p] = ClaudeCodeWatcher(self.projects_dir, done_hold_s=self.done_hold_s, fixed_file=p)
        proc = self._proc(now_mono)
        cards = []
        for p in self._paths:
            t = self._trackers.get(p)
            if t is None:
                continue
            t._proc_running, t._last_proc_check = proc, now_mono
            snap = t.poll()
            project = _project_name(t.cwd, p)
            cards.append(SessionCard(self._slots[p], str(p), t.title or project, project, snap))
        self._cards = tuple(sorted(cards, key=lambda c: c.slot))
        return self._cards

    @property
    def cards(self) -> Tuple[SessionCard, ...]:
        return self._cards
