"""Real-time Antigravity process auto-detector and live transcript activity watcher."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

logger = logging.getLogger("mini_display.antigravity")

_ANTIGRAVITY_PROC_NAMES = {"antigravity.exe", "antigravity"}

_TOOL_META: Dict[str, Tuple[str, str]] = {
    "run_command": ("RUN", "TERMINAL"),
    "edit_file": ("EDIT", "EDITING"),
    "write_file": ("WRITE", "WRITING"),
    "read_file": ("READ", "READING"),
    "search_web": ("WEB", "SEARCHING"),
    "invoke_subagent": ("AGENT", "SUBAGENT"),
    "run_workflow": ("FLOW", "WORKFLOW"),
    "manage_task": ("TASK", "BG TASK"),
    "update_steps": ("PLAN", "PLANNING"),
    "update_focus": ("FOCUS", "WORKING"),
    "ask_question": ("ASK", "WAITING"),
    "call_mcp_tool": ("MCP", "MCP TOOL"),
}

_MD_CLEAN_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_TAG_CLEAN_RE = re.compile(r"</?USER_REQUEST>", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


class AgyState(str, Enum):
    OFFLINE = "offline"
    READY = "ready"
    WORKING = "working"
    DONE = "done"


@dataclass(frozen=True)
class AgyStep:
    title: str
    status: str  # "done" | "in_progress" | "pending" | "failed" | "skipped"


@dataclass(frozen=True)
class AgyActivityEntry:
    badge: str
    text: str
    ts_short: str
    is_error: bool = False


@dataclass(frozen=True)
class AgySnapshot:
    state: AgyState
    process_running: bool
    conversation_id: str = ""
    user_task: str = ""
    focus_text: str = ""
    active_tool_badge: str = "THINK"
    active_tool_label: str = "THINKING"
    active_detail: str = ""
    steps: Tuple[AgyStep, ...] = ()
    feed: Tuple[AgyActivityEntry, ...] = ()
    final_summary: str = ""
    task_started_ts: float = 0.0
    task_finished_ts: float = 0.0
    last_event_ts: float = 0.0
    elapsed_s: float = 0.0
    done_remaining_s: float = 0.0
    tool_calls_in_turn: int = 0
    done_seq: int = 0  # increments every time a new task completes


def _decode_arg(val: Any) -> Any:
    """Antigravity transcript.jsonl often stores tool_call arg values as JSON-encoded strings."""
    if not isinstance(val, str):
        return val
    s = val.strip()
    if not s:
        return ""
    if (s[0] == '"' and s[-1] == '"') or (s[0] in "[{" and s[-1] in "]}"):
        try:
            return json.loads(s)
        except Exception:  # noqa: BLE001
            return s.strip('"')
    return s


def _clean_markdown(text: str, max_len: int = 240) -> str:
    if not text:
        return ""
    s = _TAG_CLEAN_RE.sub("", text)
    s = _MD_CLEAN_RE.sub(r"\1", s)
    # Strip markdown formatting chars while preserving readable prose
    s = re.sub(r"```[\s\S]*?```", " [code] ", s)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    lines = []
    for raw_line in s.splitlines():
        ln = raw_line.strip().lstrip("#>-•* ").strip()
        if ln and not ln.startswith("|---"):
            lines.append(ln)
    joined = " ".join(lines)
    joined = _WS_RE.sub(" ", joined).strip()
    if len(joined) > max_len:
        joined = joined[: max_len - 1].rstrip() + "…"
    return joined


def _parse_iso_ts(raw: Optional[str]) -> float:
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def _short_local_time(epoch_ts: float) -> str:
    if epoch_ts <= 0:
        return time.strftime("%H:%M:%S")
    try:
        return datetime.fromtimestamp(epoch_ts).strftime("%H:%M:%S")
    except Exception:  # noqa: BLE001
        return time.strftime("%H:%M:%S")


def default_brain_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity" / "brain"


class AntigravityWatcher:
    """Lightweight watcher that auto-detects Antigravity and parses live background snippets."""

    def __init__(
        self,
        brain_dir: Optional[Path] = None,
        *,
        done_hold_s: float = 18.0,
        stale_working_s: float = 180.0,
    ) -> None:
        self.brain_dir = brain_dir if brain_dir is not None else default_brain_dir()
        self.done_hold_s = max(4.0, float(done_hold_s))
        self.stale_working_s = max(30.0, float(stale_working_s))

        self._last_proc_check: float = 0.0
        self._proc_running: bool = False
        self._last_scan_check: float = 0.0
        self._active_file: Optional[Path] = None
        self._active_mtime: float = 0.0
        self._active_size: int = 0
        self._parsed_snapshot: Optional[AgySnapshot] = None
        self._last_done_step_key: Tuple[str, int] = ("", -1)
        self._done_detected_mono: float = 0.0
        self._done_seq: int = 0
        self._boot_wall_ts: float = time.time()

    def set_done_hold_s(self, seconds: float) -> None:
        self.done_hold_s = max(4.0, float(seconds))

    def _check_process_running(self, now_mono: float) -> bool:
        if (now_mono - self._last_proc_check) < 2.5:
            return self._proc_running
        self._last_proc_check = now_mono
        found = False
        try:
            for proc in psutil.process_iter(attrs=["name"]):
                name = (proc.info.get("name") or "").lower()
                if name in _ANTIGRAVITY_PROC_NAMES:
                    found = True
                    break
        except Exception as exc:  # noqa: BLE001
            logger.debug("Process check warning: %s", exc)
        self._proc_running = found
        return found

    def _find_latest_transcript(self, now_mono: float) -> Optional[Path]:
        if self._active_file is not None and (now_mono - self._last_scan_check) < 2.0:
            if self._active_file.exists():
                return self._active_file
        self._last_scan_check = now_mono
        if not self.brain_dir.exists():
            return None
        best_path: Optional[Path] = None
        best_mtime = -1.0
        try:
            for conv_dir in self.brain_dir.iterdir():
                if not conv_dir.is_dir():
                    continue
                tx = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
                if tx.exists():
                    mt = tx.stat().st_mtime
                    if mt > best_mtime:
                        best_mtime = mt
                        best_path = tx
        except OSError:
            pass
        self._active_file = best_path
        return best_path

    def _read_tail_records(self, path: Path, max_bytes: int = 196608) -> List[Dict[str, Any]]:
        """Read only the tail of transcript.jsonl so huge conversations parse in <3 ms."""
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                if size > max_bytes:
                    fh.seek(size - max_bytes)
                    fh.readline()  # discard partial first line
                raw = fh.read().decode("utf-8", errors="ignore")
        except OSError:
            return []

        records: List[Dict[str, Any]] = []
        for line in raw.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                records.append(json.loads(s))
            except json.JSONDecodeError:
                continue
        return records

    def _parse_transcript(self, path: Path, proc_running: bool, now_mono: float) -> AgySnapshot:
        records = self._read_tail_records(path)
        conv_id = path.parent.parent.parent.name if len(path.parents) >= 3 else ""

        if not records:
            return AgySnapshot(
                state=AgyState.READY if proc_running else AgyState.OFFLINE,
                process_running=proc_running,
                conversation_id=conv_id,
            )

        # Find start of the latest user turn (last USER_INPUT)
        turn_start_idx = 0
        for i in range(len(records) - 1, -1, -1):
            if records[i].get("type") == "USER_INPUT":
                turn_start_idx = i
                break

        turn = records[turn_start_idx:]
        user_task = ""
        task_started_ts = 0.0
        task_finished_ts = 0.0
        last_event_ts = 0.0
        focus_text = ""
        active_badge = "THINK"
        active_label = "THINKING"
        active_detail = ""
        steps: List[AgyStep] = []
        feed: List[AgyActivityEntry] = []
        final_summary = ""
        tool_calls_in_turn = 0

        last_meaningful_type = ""
        last_planner_had_tools = False
        last_planner_step_idx = -1
        last_planner_status = ""

        for rec in turn:
            rtype = str(rec.get("type") or "")
            status = str(rec.get("status") or "")
            ts = _parse_iso_ts(rec.get("created_at"))
            if ts > 0:
                last_event_ts = ts

            if rtype == "USER_INPUT":
                task_started_ts = ts or time.time()
                user_task = _clean_markdown(str(rec.get("content") or ""), max_len=140)
                last_meaningful_type = "USER_INPUT"
                continue

            if rtype == "SYSTEM_MESSAGE":
                continue

            if rtype == "PLANNER_RESPONSE":
                last_meaningful_type = "PLANNER_RESPONSE"
                last_planner_status = status
                last_planner_step_idx = int(rec.get("step_index") or -1)
                tcs = rec.get("tool_calls") or []
                content = str(rec.get("content") or "").strip()
                thinking = str(rec.get("thinking") or "").strip()

                if tcs:
                    last_planner_had_tools = True
                    for tc in tcs:
                        name = str(tc.get("name") or tc.get("tool_name") or "tool")
                        args = tc.get("args") or tc.get("arguments") or {}
                        if not isinstance(args, dict):
                            args = {}

                        if name == "update_steps":
                            raw_steps = _decode_arg(args.get("steps"))
                            if isinstance(raw_steps, list):
                                parsed_steps: List[AgyStep] = []
                                for st in raw_steps:
                                    if isinstance(st, dict) and st.get("title"):
                                        parsed_steps.append(
                                            AgyStep(
                                                title=str(st["title"]),
                                                status=str(st.get("status", "pending")),
                                            )
                                        )
                                if parsed_steps:
                                    steps = parsed_steps
                            continue

                        if name == "update_focus":
                            f_val = _decode_arg(args.get("focus"))
                            if f_val:
                                focus_text = str(f_val).strip()
                            continue

                        tool_calls_in_turn += 1
                        badge, label = _TOOL_META.get(name, (name[:5].upper(), name.upper()))
                        detail = self._summarize_tool_call(name, args)
                        active_badge = badge
                        active_label = label
                        active_detail = detail
                        feed.append(
                            AgyActivityEntry(
                                badge=badge,
                                text=detail,
                                ts_short=_short_local_time(ts),
                            )
                        )
                else:
                    last_planner_had_tools = False
                    if content:
                        final_summary = _clean_markdown(content, max_len=240)
                        task_finished_ts = ts or time.time()
                    elif thinking:
                        active_badge = "THINK"
                        active_label = "REASONING"
                        active_detail = _clean_markdown(thinking, max_len=110)

            elif rtype == "GENERIC":
                last_meaningful_type = "GENERIC"
                c = str(rec.get("content") or "")
                # Surface concise errors or command exits in feed if noteworthy
                if "Command exited with code 0" in c:
                    pass
                elif "Command exited with code" in c or "Error:" in c[:120]:
                    err_line = _clean_markdown(c.splitlines()[-1] if c.splitlines() else c, max_len=56)
                    feed.append(
                        AgyActivityEntry(
                            badge="ERR",
                            text=err_line or "Command error",
                            ts_short=_short_local_time(ts),
                            is_error=True,
                        )
                    )

        # Determine live state machine: OFFLINE -> WORKING -> DONE -> READY
        wall_now = time.time()
        file_age_s = max(0.0, wall_now - path.stat().st_mtime)
        is_turn_complete = (
            last_meaningful_type == "PLANNER_RESPONSE"
            and not last_planner_had_tools
            and bool(final_summary)
            and last_planner_status in ("DONE", "")
        )

        if not proc_running:
            state = AgyState.OFFLINE
            elapsed_s = max(0.0, (task_finished_ts or last_event_ts) - task_started_ts) if task_started_ts else 0.0
            done_remaining = 0.0
        elif not is_turn_complete and file_age_s <= self.stale_working_s:
            state = AgyState.WORKING
            elapsed_s = max(0.0, wall_now - task_started_ts) if task_started_ts else 0.0
            done_remaining = 0.0
        elif is_turn_complete:
            done_key = (conv_id, last_planner_step_idx)
            # Only trigger a fresh DONE celebration if this completion happened recently
            # or while the watcher has been running!
            if done_key != self._last_done_step_key:
                self._last_done_step_key = done_key
                finish_age = max(0.0, wall_now - (task_finished_ts or path.stat().st_mtime))
                if finish_age <= self.done_hold_s:
                    self._done_detected_mono = now_mono - finish_age
                    self._done_seq += 1
                else:
                    # Old completed turn from before app launch -> stay READY, don't flash stale DONE
                    self._done_detected_mono = 0.0

            done_age = (now_mono - self._done_detected_mono) if self._done_detected_mono > 0 else 9999.0
            if done_age < self.done_hold_s:
                state = AgyState.DONE
                done_remaining = max(0.0, self.done_hold_s - done_age)
            else:
                state = AgyState.READY
                done_remaining = 0.0
            elapsed_s = max(0.0, (task_finished_ts - task_started_ts)) if (task_finished_ts and task_started_ts) else 0.0
        else:
            state = AgyState.READY
            elapsed_s = max(0.0, (last_event_ts - task_started_ts)) if (last_event_ts and task_started_ts) else 0.0
            done_remaining = 0.0

        # If steps has an in-progress title and focus is empty, use it!
        if not focus_text and steps:
            in_prog = next((st.title for st in steps if st.status == "in_progress"), "")
            if in_prog:
                focus_text = in_prog

        # Collapse consecutive identical feed entries into "detail (xN)" for richer live feed
        collapsed_feed: List[AgyActivityEntry] = []
        repeat_count = 1
        for entry in feed:
            if (
                collapsed_feed
                and collapsed_feed[-1].badge == entry.badge
                and collapsed_feed[-1].is_error == entry.is_error
                and collapsed_feed[-1].text.split(" (x")[0] == entry.text
            ):
                repeat_count += 1
                base_txt = entry.text
                collapsed_feed[-1] = AgyActivityEntry(
                    badge=entry.badge,
                    text=f"{base_txt} (x{repeat_count})",
                    ts_short=entry.ts_short,
                    is_error=entry.is_error,
                )
            else:
                repeat_count = 1
                collapsed_feed.append(entry)

        return AgySnapshot(
            state=state,
            process_running=proc_running,
            conversation_id=conv_id,
            user_task=user_task or "Active session",
            focus_text=focus_text or active_detail or "Processing request…",
            active_tool_badge=active_badge,
            active_tool_label=active_label,
            active_detail=active_detail or focus_text or "Working in background…",
            steps=tuple(steps),
            feed=tuple(collapsed_feed[-5:]),
            final_summary=final_summary,
            task_started_ts=task_started_ts,
            task_finished_ts=task_finished_ts,
            last_event_ts=last_event_ts,
            elapsed_s=elapsed_s,
            done_remaining_s=done_remaining,
            tool_calls_in_turn=tool_calls_in_turn,
            done_seq=self._done_seq,
        )

    @staticmethod
    def _summarize_tool_call(name: str, args: Dict[str, Any]) -> str:
        summary = _decode_arg(args.get("toolSummary"))
        if summary:
            return str(summary).strip()[:64]
        if name in ("edit_file", "write_file", "read_file"):
            p = _decode_arg(args.get("Path"))
            if p:
                return Path(str(p)).name
        if name == "run_command":
            cmd = str(_decode_arg(args.get("CommandLine")) or "").strip()
            first = cmd.splitlines()[0] if cmd else "Shell command"
            return first[:56]
        if name == "search_web":
            q = _decode_arg(args.get("query"))
            if q:
                return str(q)[:56]
        if name == "invoke_subagent":
            role = _decode_arg(args.get("Role"))
            if role:
                return f"Subagent: {role}"[:56]
        if name == "ask_question":
            return "Waiting for your answer"
        return name.replace("_", " ").title()

    def poll(self) -> AgySnapshot:
        """Poll Antigravity state with minimal I/O (re-parses only when transcript changes)."""
        now_mono = time.monotonic()
        proc_running = self._check_process_running(now_mono)
        tx_path = self._find_latest_transcript(now_mono)

        if tx_path is None or not tx_path.exists():
            return AgySnapshot(
                state=AgyState.READY if proc_running else AgyState.OFFLINE,
                process_running=proc_running,
            )

        try:
            st = tx_path.stat()
            mtime, size = st.st_mtime, st.st_size
        except OSError:
            return AgySnapshot(
                state=AgyState.READY if proc_running else AgyState.OFFLINE,
                process_running=proc_running,
            )

        need_reparse = (
            self._parsed_snapshot is None
            or mtime != self._active_mtime
            or size != self._active_size
            or self._parsed_snapshot.process_running != proc_running
            or self._parsed_snapshot.state in (AgyState.WORKING, AgyState.DONE)
        )
        if need_reparse:
            self._active_mtime = mtime
            self._active_size = size
            self._parsed_snapshot = self._parse_transcript(tx_path, proc_running, now_mono)

        return self._parsed_snapshot
