"""Zero-token Claude Code watcher: which chats are really working, and on what, right now.

Everything comes from two kinds of local file that Claude Code writes anyway. Nothing here calls Claude
or any API, so watching costs no tokens.

* ~/.claude/sessions/<pid>.json: one per open chat, with its name and an exact "busy" / "idle" status.
  Only these decide which chats are shown. (Transcript file times are no guide: Claude Code also touches
  the files of idle chats, and a long command or a long think leaves a busy chat's file untouched.)
* ~/.claude/projects/<project>/<session>.jsonl: the transcript, read incrementally (only new lines), for
  the current tool, the real command or edited code, its result, and the plan checklist.

A background thread does the reading and publishes an immutable `LiveView`, so the render loop never waits.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from .antigravity_watcher import AgySnapshot, AgyState, AgyStep, _clean_markdown, _parse_iso_ts

logger = logging.getLogger("mini_display.claude")

MAX_SESSIONS = 6
DONE_SHOW_S = 90.0  # a finished chat stays on screen this long
NO_REGISTRY_FRESH_S = 90.0  # without status files: a transcript must have moved this recently
MAX_LINES = 60  # code lines kept per tool call

# Record types that never matter here and can be huge (request blobs embed images)
_SKIP = (b'"type":"api-request', b'"type":"data-flow', b'"type":"file-history', b'"type":"atis-latch"',
         b'"type":"attachment"')
_KEEP = (b'"assistant"', b'"user"', b'"call-started"', b'"custom-title"')
_PLAN_TOOLS = {"mcp__ccd_turn__update_plan", "TodoWrite"}
_ASK_TOOLS = {"AskUserQuestion", "ExitPlanMode"}

Line = Tuple[str, str]  # (kind, text); kind: cmd | code | add | del | out | err

ACTS = {
    "Bash": "run", "PowerShell": "run", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Write": "write",
    "Read": "read", "Grep": "search", "Glob": "search", "ToolSearch": "search", "WebSearch": "web", "WebFetch": "web",
    "Agent": "agent", "Task": "agent", "AskUserQuestion": "ask", "ExitPlanMode": "ask",
}

_SECRETS = (
    re.compile(r"\b(?:sk-[\w-]{12,}|gh[pousr]_\w{16,}|github_pat_\w{16,}|AKIA\w{12,}|xox[bap]-[\w-]{10,}|eyJ[\w-]{12,}\.[\w.-]+)"),
    re.compile(r"(?i)(\bbearer\s+)[\w.~+/-]{8,}=*"),
    re.compile(r"(?i)(\b[\w-]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)[\w-]*[\"']?\s*[=:]\s*[\"']?)[^\s\"',;]{4,}"),
)


_HOME = re.compile(r"(?i)(?:[a-z]:|/[a-z])?[\\/]+Users[\\/]+[^\\/\s\"']+")


def redact(text: str) -> str:
    """The panel sits on a desk: never show keys or passwords that appear in commands or code.
    Home folders become ~, which also saves room."""
    text = _HOME.sub("~", text)
    for i, rx in enumerate(_SECRETS):
        text = rx.sub("•••" if i == 0 else r"\1•••", text)
    return text


def default_claude_dir() -> Path:
    return Path.home() / ".claude"


@dataclass(frozen=True)
class LiveSession:
    slot: int  # 1..6, stable while the chat stays on screen
    key: str  # session id
    name: str
    project: str
    state: str  # working | needs | done
    act: str  # run edit write read search web agent ask tool think reply done
    headline: str  # plain words: what it is doing
    act_since: float  # epoch: when this activity began
    turn_since: float  # epoch: when you sent the message
    ended: float = 0.0  # epoch: when it finished (state done)
    lines_id: str = ""  # changes when `lines` belongs to another tool call
    lines: Tuple[Line, ...] = ()  # the real command / code / output
    ok: Optional[bool] = None  # result of that call; None while it runs
    steps: Tuple[AgyStep, ...] = ()
    tools: int = 0  # tool calls this turn
    added: int = 0  # code lines this turn
    removed: int = 0
    agents: int = 0  # subagents writing right now
    more: int = 0  # other tools running in parallel
    recent: Tuple[Tuple[str, str, bool, float], ...] = ()  # finished calls, newest first: (act, headline, ok, seconds)

    @property
    def step(self) -> Tuple[int, int, str]:
        """(current step number, total, title)"""
        n = len(self.steps)
        for i, s in enumerate(self.steps):
            if s.status == "in_progress":
                return i + 1, n, s.title
        return sum(1 for s in self.steps if s.status == "done"), n, ""


@dataclass(frozen=True)
class Resting:
    name: str
    since: float  # epoch: idle since


@dataclass(frozen=True)
class LiveView:
    sessions: Tuple[LiveSession, ...] = ()
    resting: Tuple[Resting, ...] = ()  # open but idle chats, most recent first
    done_seq: int = 0  # +1 each time a chat finishes a turn
    running: bool = False  # any Claude Code chat open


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




# ---------------------------------------------------------------------------
# One tool call in plain words + its real code
# ---------------------------------------------------------------------------


def _split(text: Any, limit: int = MAX_LINES) -> List[str]:
    out = []
    for ln in str(text or "").replace("\r", "").split("\n"):
        ln = redact(ln.replace("\t", "    ").rstrip())
        if ln.strip():
            out.append(ln[:200])
        if len(out) >= limit:
            break
    return out


def _dedent(lines: List[str]) -> List[str]:
    pad = min((len(x) - len(x.lstrip()) for x in lines), default=0)
    return [x[pad:] for x in lines]


def diff_lines(old: str, new: str) -> List[Line]:
    a, b = str(old or "").splitlines(), str(new or "").splitlines()
    out: List[Line] = []
    for ln in difflib.unified_diff(a, b, n=0, lineterm=""):
        if ln[:3] in ("---", "+++") or ln.startswith("@@") or not ln[1:].strip():
            continue
        out.append(("add" if ln[0] == "+" else "del", redact(ln[1:].replace("\t", "    "))[:200]))
        if len(out) >= MAX_LINES:
            break
    pad = min((len(t) - len(t.lstrip()) for _, t in out), default=0)
    return [(k, t[pad:]) for k, t in out]


@dataclass
class _Call:
    id: str
    name: str
    inp: Dict[str, Any]
    ts: float
    ok: Optional[bool] = None
    ended: float = 0.0
    lines: List[Line] = field(default_factory=list)
    added: int = 0
    removed: int = 0

    def __post_init__(self) -> None:
        i = self.inp
        if self.name in ("Bash", "PowerShell"):
            src = _split(i.get("command"))
            self.lines = [("cmd" if n == 0 else "code", x) for n, x in enumerate(src)]
        elif self.name in ("Edit", "MultiEdit"):
            for e in i.get("edits") if isinstance(i.get("edits"), list) else [i]:
                if isinstance(e, dict):
                    self.lines += diff_lines(e.get("old_string", ""), e.get("new_string", ""))
            self.lines = self.lines[:MAX_LINES]
            self.added = sum(k == "add" for k, _ in self.lines)
            self.removed = sum(k == "del" for k, _ in self.lines)
        elif self.name in ("Write", "NotebookEdit"):
            body = i.get("content") or i.get("new_source") or ""
            self.lines = [("add", x) for x in _split(body)]
            self.added = str(body).count("\n") + 1
        elif self.name in ("Grep", "Glob"):
            self.lines = [("cmd", redact(f"{self.name.lower()} {i.get('pattern', '')}")[:200])]
        elif self.name == "WebFetch":
            self.lines = [("cmd", redact(f"GET {i.get('url', '')}")[:200])]
        elif self.name == "WebSearch":
            self.lines = [("cmd", redact(f"search {i.get('query', '')}")[:200])]
        elif self.name in ("Agent", "Task"):
            self.lines = [("out", x) for x in _split(i.get("prompt"), 8)]
        elif self.name == "AskUserQuestion":
            qs = [q for q in i.get("questions") or [] if isinstance(q, dict)]
            for q in qs[:2]:
                self.lines.append(("cmd", redact(str(q.get("question", "")))[:200]))
                self.lines += [("out", redact("· " + str(o.get("label", "")))[:80]) for o in q.get("options") or []
                               if isinstance(o, dict)][:4]
        elif self.name != "Read":
            args = ", ".join(f"{k}={str(v)[:40]}" for k, v in list(i.items())[:4] if isinstance(v, (str, int, float)))
            self.lines = [("cmd", redact(f"{self.short}({args})")[:200])]

    @property
    def short(self) -> str:
        return self.name.split("__")[-1] if self.name.startswith("mcp__") else self.name

    @property
    def act(self) -> str:
        return ACTS.get(self.name, "tool")

    @property
    def headline(self) -> str:
        i = self.inp
        fname = Path(str(i.get("file_path") or i.get("notebook_path") or "")).name
        if self.name in ("Bash", "PowerShell"):
            text = str(i.get("description") or "").strip() or (self.lines[0][1] if self.lines else "Running a command")
        elif self.act == "edit":
            text = f"Editing {fname}"
        elif self.act == "write":
            text = f"Writing {fname}"
        elif self.name == "Read":
            text = f"Reading {fname}"
        elif self.name in ("Grep", "Glob"):
            text = f"Searching for {i.get('pattern', '')}"
        elif self.name == "ToolSearch":
            text = "Loading tools"
        elif self.name == "WebSearch":
            text = f"Searching the web: {i.get('query', '')}"
        elif self.name == "WebFetch":
            url = str(i.get("url", ""))
            text = f"Reading {url.split('/')[2] if url.count('/') >= 2 else 'a web page'}"
        elif self.name in ("Agent", "Task"):
            text = f"Subagent: {i.get('description') or 'working'}"
        elif self.name == "AskUserQuestion":
            text = "Asking you a question"
        elif self.name == "ExitPlanMode":
            text = "Plan ready for your OK"
        elif self.name == "Skill":
            text = f"Loading skill {i.get('skill', '')}"
        else:
            text = self.short.replace("_", " ").strip().capitalize()
        return _clean_markdown(redact(text), max_len=110)

    def finish(self, block: Dict[str, Any], result: Any, ts: float) -> None:
        self.ended = ts
        self.ok = not block.get("is_error")
        r = result if isinstance(result, dict) else {}
        if self.name == "Read":
            f = r.get("file") if isinstance(r.get("file"), dict) else {}
            self.lines = [("code", x) for x in _dedent(_split(f.get("content"), 30))]
            if not self.lines:  # an image, a PDF or an empty file has no text to type out
                self.lines = [("out" if self.ok else "err", Path(str(self.inp.get("file_path") or "file")).name)]
            return
        if self.act in ("edit", "write") and self.ok:
            return
        if "stdout" in r or "stderr" in r:
            err = str(r.get("stderr") or "")
            text = str(r.get("stdout") or "") + ("\n" + err if not self.ok else "")
        elif self.act == "search":
            text = r.get("content") or "\n".join(map(str, r.get("filenames") or []))
        else:
            c = block.get("content")
            text = c if isinstance(c, str) else "\n".join(
                str(b.get("text", "")) for b in c or [] if isinstance(b, dict) and b.get("type") == "text")
        out = [ln for ln in str(text).replace("\r", "").split("\n") if ln.strip() and not ln.startswith("Shell cwd was reset")]
        self.lines = self.lines[: MAX_LINES - 8] + [("out" if self.ok else "err", redact(x.replace("\t", "  "))[:200]) for x in out[-8:]]


# ---------------------------------------------------------------------------
# One transcript, read incrementally
# ---------------------------------------------------------------------------


class Transcript:
    """Follows one session file. update() reads only what was appended since the last call."""

    FIRST_WINDOW = 512 * 1024
    MAX_WINDOW = 8 * 1024 * 1024

    def __init__(self, path: Path) -> None:
        self.path = path
        self._off = -1
        self._reset()

    def _reset(self) -> None:
        self.title = ""
        self.cwd = ""
        self.steps: List[AgyStep] = []
        self.turn_ts = 0.0
        self.last_ts = 0.0
        self.pending: "OrderedDict[str, _Call]" = OrderedDict()
        self.last: Optional[_Call] = None
        self.recent: List[Tuple[str, str, bool, float]] = []
        self.finished_ts = 0.0
        self.text = ""
        self.text_ts = 0.0
        self.tools = self.added = self.removed = 0

    def update(self) -> bool:
        try:
            size = self.path.stat().st_size
            if self._off < 0 or size < self._off:
                self._prime(size)
                return True
            if size == self._off:
                return False
            return self._read(self._off)
        except OSError:
            return False

    def _prime(self, size: int) -> None:
        """First look: go back just far enough to see where the current turn began."""
        window = self.FIRST_WINDOW
        while True:
            self._reset()
            self._read(max(0, size - window), partial=size > window)
            if self.turn_ts or window >= min(size, self.MAX_WINDOW):
                return
            window *= 4

    def _read(self, off: int, partial: bool = False) -> bool:
        with open(self.path, "rb") as f:
            f.seek(off)
            if partial:
                off += len(f.readline())
            for line in f:
                if not line.endswith(b"\n"):
                    break  # still being written
                off += len(line)
                head = line[:90]
                if any(m in head for m in _SKIP) or not any(m in line for m in _KEEP):
                    continue
                try:
                    self._record(json.loads(line))
                except Exception:  # noqa: BLE001
                    logger.debug("Skipped an unreadable transcript line", exc_info=True)
        self._off = off
        return True

    def _new_turn(self, ts: float) -> None:
        self.turn_ts = ts
        self.pending.clear()
        self.last = None
        self.recent = []
        self.finished_ts = 0.0
        self.text = ""
        self.tools = self.added = self.removed = 0

    def _record(self, r: Dict[str, Any]) -> None:
        t = r.get("type")
        if t == "custom-title":
            self.title = str(r.get("customTitle") or self.title)
            return
        if r.get("isSidechain"):
            return
        ts = _parse_iso_ts(r.get("timestamp")) or self.last_ts
        if t == "call-started":  # written the moment a tool really starts (after any permission prompt)
            c = self.pending.get(str(r.get("toolUseId")))
            if c is not None:
                c.ts = ts
            return
        if t not in ("user", "assistant"):
            return
        self.last_ts = ts
        if r.get("cwd"):
            self.cwd = str(r["cwd"])
        msg = r.get("message") or {}
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if t == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for b in results:
                c = self.pending.pop(str(b.get("tool_use_id")), None)
                if c is not None:
                    c.finish(b, r.get("toolUseResult"), ts)
                    if c.ok and c.act in ("edit", "write"):
                        self.added += c.added
                        self.removed += c.removed
                    self.last = c
                    self.recent = [(c.act, c.headline, bool(c.ok), max(0.0, ts - c.ts))] + self.recent[:7]
            if not results and not r.get("isMeta") and (r.get("turnOrigin") in (None, "human")):
                self._new_turn(ts)
            return
        self.finished_ts = 0.0
        for b in blocks:
            bt = b.get("type")
            if bt == "text" and str(b.get("text", "")).strip():
                self.text, self.text_ts = str(b["text"]), ts
            elif bt == "tool_use":
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                name = str(b.get("name") or "tool")
                if name in _PLAN_TOOLS:
                    self.steps = _apply_plan_update(self.steps, name, inp)
                    continue
                self.tools += 1
                self.pending[str(b.get("id"))] = _Call(str(b.get("id")), name, inp, ts)
        if msg.get("stop_reason") == "end_turn":
            self.finished_ts = ts
            self.pending.clear()

    def agents(self, now: float) -> int:
        n = 0
        try:
            for f in (self.path.with_suffix("") / "subagents").glob("*.jsonl"):
                n += now - f.stat().st_mtime < 20
        except OSError:
            pass
        return n


# ---------------------------------------------------------------------------
# All open chats
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    sid: str
    name: str
    cwd: str
    status: str  # busy | idle | waiting... | "" when unknown
    since: float
    prompted: float


class ClaudeLiveWatcher:
    """Publishes the chats that are working, need you, or just finished. Idle chats are never shown as active."""

    def __init__(self, claude_dir: Optional[Path] = None, *, interval_s: float = 0.35) -> None:
        self.dir = Path(claude_dir) if claude_dir is not None else default_claude_dir()
        self.interval_s = interval_s
        self._view = LiveView()
        self._files: Dict[str, Transcript] = {}
        self._slots: Dict[str, int] = {}
        self._state: Dict[str, str] = {}
        self._ended: Dict[str, float] = {}
        self._done_seq = 0
        self._pids: Dict[int, Tuple[float, bool]] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ---- thread ----

    @property
    def view(self) -> LiveView:
        return self._view

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()

        def _run() -> None:
            while True:
                try:
                    self.poll()
                except Exception:  # noqa: BLE001
                    logger.exception("Claude watcher failed")
                if self._stop.wait(self.interval_s):
                    return

        self._thread = threading.Thread(target=_run, name="claude-live", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---- which chats are open ----

    def _alive(self, pid: int, now: float) -> bool:
        ts, ok = self._pids.get(pid, (0.0, False))
        if now - ts < 3.0:
            return ok
        try:
            ok = "claude" in psutil.Process(pid).name().lower() or "node" in psutil.Process(pid).name().lower()
        except (psutil.Error, ValueError):
            ok = False
        self._pids[pid] = (now, ok)
        return ok

    def _registry(self, now: float) -> Optional[List[_Entry]]:
        folder = self.dir / "sessions"
        if not folder.is_dir():
            return None
        out: Dict[str, _Entry] = {}
        for f in folder.glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                pid, sid = int(d["pid"]), str(d["sessionId"])
            except (OSError, ValueError, KeyError, TypeError):
                continue  # being rewritten, or not a session file
            if not self._alive(pid, now):
                continue
            e = _Entry(sid, str(d.get("name") or ""), str(d.get("cwd") or ""), str(d.get("status") or ""),
                       float(d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000, float(d.get("promptedAt") or 0) / 1000)
            if sid not in out or e.since > out[sid].since:
                out[sid] = e
        return list(out.values())

    def _guess(self, now: float) -> List[_Entry]:
        """Older Claude Code without status files: a chat counts as busy while its transcript keeps moving."""
        out = []
        for f in (self.dir / "projects").glob("*/*.jsonl"):
            try:
                age = now - f.stat().st_mtime
            except OSError:
                continue
            if age < NO_REGISTRY_FRESH_S:
                out.append(_Entry(f.stem, "", "", "", now - age, 0.0))
        return out

    def _transcript(self, sid: str) -> Optional[Transcript]:
        t = self._files.get(sid)
        if t is None:
            path = next(iter((self.dir / "projects").glob(f"*/{sid}.jsonl")), None)
            if path is None:
                return None
            t = self._files[sid] = Transcript(path)
        return t

    # ---- poll ----

    def poll(self, now: Optional[float] = None) -> LiveView:
        now = time.time() if now is None else now
        entries = self._registry(now)
        if entries is None:
            entries = self._guess(now)
        shown: List[Tuple[_Entry, Transcript, str]] = []
        resting: List[Resting] = []
        for e in entries:
            t = self._transcript(e.sid)
            busy = e.status not in ("idle", "") if e.status else None
            if t is None:
                continue
            if busy is False and self._state.get(e.sid) is None and now - e.since > DONE_SHOW_S:
                resting.append(Resting(e.name or Path(e.cwd).name or "Chat", e.since))  # idle: not even read
                continue
            t.update()
            if busy is None:
                busy = not t.finished_ts
            prev = self._state.get(e.sid)
            if busy:
                asking = e.status.startswith("wait") or any(c.name in _ASK_TOOLS for c in t.pending.values())
                state = "needs" if asking else "working"
            else:
                if prev in ("working", "needs"):
                    self._ended[e.sid] = e.since or now
                    self._done_seq += 1
                ended = self._ended.setdefault(e.sid, t.finished_ts or e.since)
                state = "done" if t.finished_ts and now - ended <= DONE_SHOW_S else "idle"
            if busy:
                self._ended.pop(e.sid, None)
            self._state[e.sid] = state
            if state == "idle":
                self._state.pop(e.sid)
                self._ended.pop(e.sid, None)
                self._files.pop(e.sid, None)
                resting.append(Resting(e.name or t.title or Path(e.cwd or t.cwd).name or "Chat", e.since))
            else:
                shown.append((e, t, state))
        live = {e.sid for e, _, _ in shown}
        for gone in [s for s in self._state if s not in live]:  # chat closed
            self._state.pop(gone, None)
            self._ended.pop(gone, None)
            self._files.pop(gone, None)
        rank = {"needs": 0, "working": 1, "done": 2}
        shown.sort(key=lambda x: (rank[x[2]], -max(x[0].since, x[1].last_ts)))
        shown = shown[:MAX_SESSIONS]
        live = {e.sid for e, _, _ in shown}
        self._slots = {k: v for k, v in self._slots.items() if k in live}
        for e, _, _ in shown:
            if e.sid not in self._slots:
                used = set(self._slots.values())
                self._slots[e.sid] = next(i for i in range(1, MAX_SESSIONS + 1) if i not in used)
        cards = tuple(sorted((self._card(e, t, st, now) for e, t, st in shown), key=lambda c: c.slot))
        resting.sort(key=lambda r: -r.since)
        self._view = LiveView(cards, tuple(resting), self._done_seq, bool(entries))
        return self._view

    def _card(self, e: _Entry, t: Transcript, state: str, now: float) -> LiveSession:
        cwd = e.cwd or t.cwd
        call = next(reversed(t.pending.values()), None) if t.pending else None
        shown = call or t.last
        turn = e.prompted or t.turn_ts or e.since
        steps = tuple(AgyStep(redact(s.title), "done" if s.status == "completed" else s.status) for s in t.steps)
        if state == "done":
            act, head, since = "done", _clean_markdown(redact(t.text), max_len=150) or "Finished", self._ended.get(e.sid, now)
            steps = tuple(AgyStep(s.title, "done" if s.status == "in_progress" else s.status) for s in steps)
        elif state == "needs":
            act, head, since = "ask", call.headline if call else "Waiting for your OK", call.ts if call else e.since
        elif call is not None:
            act, head, since = call.act, call.headline, call.ts
        else:
            act, head = "think", f"Just did: {t.last.headline}" if t.last else "Reading your message"
            since = max(t.last_ts, turn)
            if t.text and t.text_ts >= t.last_ts:
                head = _clean_markdown(redact(t.text), max_len=110)  # its own words about what comes next
        return LiveSession(
            slot=self._slots[e.sid], key=e.sid, name=redact(e.name or t.title or Path(cwd).name or "Chat"),
            project=Path(cwd).name or cwd, state=state, act=act, headline=head, act_since=since, turn_since=turn,
            ended=self._ended.get(e.sid, 0.0) if state == "done" else 0.0,
            lines_id=shown.id if shown else "", lines=tuple(shown.lines) if shown else (), ok=shown.ok if shown else None,
            steps=steps, tools=t.tools, added=t.added, removed=t.removed, agents=t.agents(now) if state != "done" else 0,
            more=max(0, len(t.pending) - 1), recent=tuple(t.recent),
        )


def to_snapshot(view: LiveView, done_hold_s: float, now: Optional[float] = None) -> AgySnapshot:
    """The most relevant chat in the shape the engine and Studio use to decide about takeovers."""
    now = time.time() if now is None else now
    s = next((c for c in view.sessions if c.state == "needs"), None) or next(
        (c for c in view.sessions if c.state == "working"), None)
    state = AgyState.WORKING
    if s is None:
        s = max((c for c in view.sessions if now - c.ended <= done_hold_s), key=lambda c: c.ended, default=None)
        state = AgyState.DONE
    if s is None:
        return AgySnapshot(state=AgyState.READY if view.running else AgyState.OFFLINE, process_running=view.running,
                           done_seq=view.done_seq)
    return AgySnapshot(
        state=state, process_running=True, conversation_id=s.name, user_task=s.name, focus_text=s.headline,
        active_tool_badge=s.act.upper()[:5], active_tool_label=s.act.upper(), active_detail=s.headline, steps=s.steps,
        task_started_ts=s.turn_since, last_event_ts=s.act_since, elapsed_s=max(0.0, (s.ended or now) - s.turn_since),
        done_remaining_s=max(0.0, done_hold_s - (now - s.ended)) if s.ended else 0.0, tool_calls_in_turn=s.tools,
        done_seq=view.done_seq,
    )
