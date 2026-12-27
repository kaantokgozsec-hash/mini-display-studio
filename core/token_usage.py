"""Daily Claude token ledger, read from Claude Code's local transcripts (~/.claude/projects/**/*.jsonl).

Every assistant reply in a transcript carries the API `usage` block (input, output, cache writes, cache
reads). This module adds them up per local day and prices them at Anthropic's first-party API rates, so
the screen can show "what today's work would have cost on the API". Nothing is sent anywhere: it is a
local file tail, like the Claude watcher.

Run it as a script for a table of the last days:

    python -m core.token_usage                    # Claude Code, today + the last 7 days
    python -m core.token_usage --app codex        # OpenAI Codex (ChatGPT)
    python -m core.token_usage --app antigravity  # Google Antigravity

Details:
* Claude Code writes one transcript line per content block, each repeating the same usage, so replies
  are counted once by (message id, request id).
* Files are read incrementally (we remember the byte offset), only lines that contain a usage block are
  parsed, and files untouched for longer than the history window are skipped.
* Sub-agent transcripts (<session>/subagents/*.jsonl) are included: they spend tokens too.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger("mini_display.tokens")

# USD per million tokens: (input, output, 5-minute cache write, 1-hour cache write, cache read).
# First-party API list prices (Nov 2026). Longest prefix wins.
PRICES: Dict[str, Tuple[float, float, float, float, float]] = {
    "claude-fable-5-2": (8.0, 40.0, 10.0, 16.0, 0.20),
    "claude-mythos-5-2": (8.0, 40.0, 10.0, 16.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 12.5, 20.0, 0.25),
    "claude-mythos-5-1": (10.0, 50.0, 12.5, 20.0, 0.25),
    "claude-fable-5": (10.0, 50.0, 12.5, 20.0, 1.00),
    "claude-mythos-5": (10.0, 50.0, 12.5, 20.0, 1.00),
    "claude-opus-5-5": (4.0, 20.0, 5.0, 8.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4": (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 2.5, 4.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 2.5, 4.0, 0.20),
    "claude-sonnet-4": (3.0, 15.0, 3.75, 6.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.20, 0.01),
    "claude-haiku-4": (1.0, 5.0, 1.25, 2.0, 0.10),
    # OpenAI (Codex / ChatGPT), standard tier; cached input is part of input_tokens
    "gpt-6.2-astra": (8.0, 40.0, 8.0, 8.0, 0.40),
    "gpt-6.2-sol": (2.0, 10.0, 2.0, 2.0, 0.10),
    "gpt-6.1-sol": (2.0, 10.0, 2.0, 2.0, 0.10),
    "gpt-6.1-terra": (1.0, 5.0, 1.0, 1.0, 0.05),
    "gpt-6-astra": (10.0, 50.0, 10.0, 10.0, 1.00),
    "gpt-6-sol": (2.0, 10.0, 2.0, 2.0, 0.20),
    "codex-auto-review": (2.0, 10.0, 2.0, 2.0, 0.10),  # unpublished; priced like Sol
    # Google Gemini (Antigravity), standard paid tier; cached input is part of input
    "gemini-4-neon": (3.0, 15.0, 3.0, 3.0, 0.15),
    "gemini-4-hydrogen": (1.5, 7.5, 1.5, 1.5, 0.075),
}
DEFAULT_PRICE = PRICES["claude-opus-5-5"]
FAST_MULTIPLIER = 2.0  # fast mode bills twice the standard rate
_PREFIXES = sorted(PRICES, key=len, reverse=True)


def price_for(model: str, default: Optional[Tuple[float, float, float, float, float]] = None
              ) -> Tuple[float, float, float, float, float]:
    m = (model or "").lower()
    for p in _PREFIXES:
        if m.startswith(p):
            return PRICES[p]
    return default or DEFAULT_PRICE


def short_model(model: str) -> str:
    """'claude-opus-5-5' -> 'Opus 5.5', 'gpt-6.2-sol' -> 'GPT-6.2 Sol', 'gemini-4-neon-high' -> 'Gemini 4 Neon'."""
    m = (model or "")
    if m.startswith("gpt-"):
        bits = m.split("-")
        return " ".join(["GPT-" + bits[1]] + [b.title() for b in bits[2:]]) if len(bits) > 1 else m
    if m.startswith("gemini-"):
        bits = m.split("-")
        return " ".join(["Gemini"] + [b.title() for b in bits[1:3]])
    parts = m.replace("claude-", "").split("-")
    if not parts or not parts[0]:
        return model or "?"
    name = parts[0].title()
    nums = [p for p in parts[1:] if p.isdigit() and len(p) <= 2]
    return f"{name} {'.'.join(nums)}" if nums else name


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_write: int = 0
    cache_read: int = 0
    cost: float = 0.0
    replies: int = 0

    @property
    def tokens(self) -> int:
        return self.input + self.output + self.cache_write + self.cache_read

    def add(self, o: "Usage") -> None:
        self.input += o.input
        self.output += o.output
        self.cache_write += o.cache_write
        self.cache_read += o.cache_read
        self.cost += o.cost
        self.replies += o.replies


@dataclass
class DayUsage:
    day: date
    total: Usage = field(default_factory=Usage)
    hours: List[float] = field(default_factory=lambda: [0.0] * 24)  # dollars per local hour
    models: Dict[str, Usage] = field(default_factory=dict)
    projects: Dict[str, float] = field(default_factory=dict)  # project name -> dollars
    sessions: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class TokenSummary:
    """What the screen needs, computed once per scan."""

    today: date
    usage: Usage
    hours: Tuple[float, ...]
    top_model: str
    top_project: str
    sessions: int
    week_cost: float
    best_cost: float  # best day in the window, excluding today
    best_day: Optional[date]
    yesterday_cost: float
    active_days: int  # days in the window (incl. today) with any usage
    streak: int  # consecutive days up to today with usage
    ready: bool  # the first full scan has finished
    version: int
    limits: Tuple[Tuple[str, float], ...] = ()  # plan usage windows, e.g. (("5H", 3.0), ("WEEK", 10.0))


def _project_name(cwd: str) -> str:
    cwd = (cwd or "").rstrip("\\/")
    return os.path.basename(cwd) or "?"


def _parse_ts(s: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
    except Exception:  # noqa: BLE001
        return None


def reply_usage(rec: dict) -> Optional[Tuple[str, datetime, str, Usage]]:
    """One transcript record -> (dedupe key, local time, model, priced Usage), or None."""
    if rec.get("type") != "assistant":
        return None
    msg = rec.get("message") or {}
    u = msg.get("usage")
    model = msg.get("model") or ""
    if not isinstance(u, dict) or not model or model.startswith("<"):
        return None
    ts = _parse_ts(rec.get("timestamp") or "")
    if ts is None:
        return None
    key = f"{msg.get('id', '')}:{rec.get('requestId', '')}"
    inp = int(u.get("input_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    cw = int(u.get("cache_creation_input_tokens") or 0)
    cr = int(u.get("cache_read_input_tokens") or 0)
    cc = u.get("cache_creation") or {}
    cw1h = int(cc.get("ephemeral_1h_input_tokens") or 0) if isinstance(cc, dict) else 0
    cw1h = min(cw1h, cw)
    cw5m = cw - cw1h
    p_in, p_out, p_w5, p_w1h, p_r = price_for(model)
    cost = (inp * p_in + out * p_out + cw5m * p_w5 + cw1h * p_w1h + cr * p_r) / 1_000_000
    if str(u.get("speed") or "") == "fast":
        cost *= FAST_MULTIPLIER
    return key, ts, model, Usage(inp, out, cw, cr, cost, 1)


Record = Tuple[str, datetime, str, Usage, str, str]  # key, local time, model, usage, project, session


class TokenLedger:
    """Thread-safe daily totals. scan() is incremental; start() runs it on a background thread.

    This base class reads Claude Code; CodexLedger and AntigravityLedger override where the files are
    and how one line turns into a priced reply (`_records`)."""

    name = "Claude"
    MARKERS: Tuple[bytes, ...] = (b'"usage"', b'"assistant"')

    def __init__(self, root: Optional[Path] = None, history_days: int = 8, interval_s: float = 15.0) -> None:
        self.root = Path(root) if root else self.default_root()
        self.history_days = history_days
        self.interval_s = interval_s
        self._days: Dict[date, DayUsage] = {}
        self._seen: Dict[str, date] = {}
        self._offsets: Dict[Path, int] = {}
        self._lock = threading.Lock()
        self._version = 0
        self._ready = False
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._summary: Optional[TokenSummary] = None
        self._file_state: Dict[Path, Dict[str, str]] = {}
        self._limits: Tuple[Tuple[str, float, float], ...] = ()  # (label, used %, resets at epoch)
        self._limits_ts = 0.0
        self._summary_min = 0

    @staticmethod
    def default_root() -> Path:
        return Path.home() / ".claude" / "projects"

    def _session_of(self, path: Path) -> str:
        return path.stem if path.parent.name != "subagents" else path.parent.parent.name

    def _wanted(self, line: bytes) -> bool:
        return all(m in line for m in self.MARKERS) or b'"cwd"' in line

    def _records(self, path: Path, rec: dict, state: Dict[str, str]) -> Iterable[Record]:
        if rec.get("cwd") and not state.get("project"):
            state["project"] = _project_name(rec.get("cwd", ""))
        got = reply_usage(rec)
        if got is not None:
            key, ts, model, u = got
            yield key, ts, model, u, state.get("project", ""), self._session_of(path)

    # ---- scanning ----

    def _files(self, since_ts: float) -> Iterable[Path]:
        if not self.root.is_dir():
            return []
        out = []
        for p in self.root.rglob("*.jsonl"):
            try:
                if p.stat().st_mtime >= since_ts:
                    out.append(p)
            except OSError:
                continue
        return out

    def scan(self) -> bool:
        """Read new transcript lines. Returns True if any totals changed."""
        first = self._oldest_day()
        since = datetime.combine(first, datetime.min.time()).timestamp()
        changed = False
        for path in self._files(since):
            changed |= self._scan_file(path, first)
        with self._lock:
            # forget days (and their dedupe keys) that left the window
            for d in [d for d in self._days if d < first]:
                del self._days[d]
            if len(self._seen) > 200_000 or changed:
                self._seen = {k: d for k, d in self._seen.items() if d >= first}
            if changed or not self._ready:
                self._version += 1
            self._ready = True
            self._summary = None
        return changed

    def _oldest_day(self) -> date:
        return date.today() - timedelta(days=self.history_days - 1)

    def _scan_file(self, path: Path, first: date) -> bool:
        try:
            size = path.stat().st_size
        except OSError:
            return False
        off = self._offsets.get(path, 0)
        if size < off:  # rewritten: read again (dedupe keys stop double counting)
            off = 0
        if size == off:
            return False
        changed = False
        state = self._file_state.setdefault(path, {})
        try:
            with open(path, "rb") as f:  # line by line: transcripts reach hundreds of MB
                f.seek(off)
                for line in f:
                    if not line.endswith(b"\n"):
                        break  # still being written: read it again next time
                    off += len(line)
                    if self._wanted(line):
                        changed |= self._read_line(path, line, state, first)
        except OSError:
            pass  # keep what was read; the offset below says where to go on
        self._offsets[path] = off
        return changed

    def _read_line(self, path: Path, line: bytes, state: Dict[str, str], first: date) -> bool:
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            return False
        changed = False
        for key, ts, model, u, project, session in self._records(path, rec, state):
            changed |= self._add(key, ts, model, u, project, session, first)
        return changed

    def _add(self, key: str, ts: datetime, model: str, u: Usage, project: str, session: str, first: date) -> bool:
        d = ts.date()
        if d < first:
            return False
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = d
            day = self._days.get(d)
            if day is None:
                day = self._days[d] = DayUsage(d)
            day.total.add(u)
            day.hours[ts.hour] += u.cost
            day.models.setdefault(model, Usage()).add(u)
            pname = project or "?"
            day.projects[pname] = day.projects.get(pname, 0.0) + u.cost
            day.sessions.add(session)
        return True

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()

        def _run() -> None:
            t0 = time.perf_counter()
            try:
                self.scan()
                logger.info("%s token ledger ready in %.1f s (today $%.2f)", self.name, time.perf_counter() - t0,
                            self.summary().usage.cost)
            except Exception:  # noqa: BLE001
                logger.exception("Token ledger scan failed")
            while not self._stop.wait(self.interval_s):
                try:
                    self.scan()
                except Exception:  # noqa: BLE001
                    logger.exception("Token ledger scan failed")

        self._thread = threading.Thread(target=_run, name=f"token-ledger-{self.name.lower()}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---- reading ----

    @property
    def version(self) -> int:
        return self._version

    def day(self, d: date) -> Optional[DayUsage]:
        with self._lock:
            return self._days.get(d)

    def week_models(self, today: Optional[date] = None, n: int = 7) -> Dict[str, Usage]:
        """Totals per model over the last n days."""
        today = today or date.today()
        out: Dict[str, Usage] = {}
        with self._lock:
            for i in range(n):
                du = self._days.get(today - timedelta(days=i))
                if du is None:
                    continue
                for m, u in du.models.items():
                    out.setdefault(m, Usage()).add(u)
        return out

    def week(self, today: Optional[date] = None, n: int = 7) -> List[Tuple[date, Usage]]:
        """The last n days (oldest first, today last), each day's totals (empty Usage for idle days)."""
        today = today or date.today()
        with self._lock:
            out = []
            for i in range(n - 1, -1, -1):
                d = today - timedelta(days=i)
                du = self._days.get(d)
                out.append((d, Usage(**vars(du.total)) if du else Usage()))
            return out

    def summary(self, today: Optional[date] = None) -> TokenSummary:
        today = today or date.today()
        with self._lock:
            s = self._summary
            minute = int(time.time() // 60)
            if s is not None and s.today == today and s.version == self._version and self._summary_min == minute:
                return s
            days = dict(self._days)
            cur = days.get(today) or DayUsage(today)
            past = [(d, u.total.cost) for d, u in days.items() if d < today]
            best = max(past, key=lambda x: x[1], default=(None, 0.0))
            week = sum(u.total.cost for d, u in days.items() if (today - d).days < 7)
            yday = days.get(today - timedelta(days=1))
            streak, d = 0, today
            while d in days and days[d].total.replies:
                streak += 1
                d -= timedelta(days=1)
            top_model = max(cur.models.items(), key=lambda kv: kv[1].cost, default=("", None))[0]
            top_project = max(cur.projects.items(), key=lambda kv: kv[1], default=("", 0.0))[0]
            s = TokenSummary(
                today=today,
                usage=Usage(**vars(cur.total)),
                hours=tuple(cur.hours),
                top_model=short_model(top_model) if top_model else "",
                top_project=top_project,
                sessions=len(cur.sessions),
                week_cost=week,
                best_cost=best[1],
                best_day=best[0],
                yesterday_cost=yday.total.cost if yday else 0.0,
                active_days=sum(1 for u in days.values() if u.total.replies),
                streak=streak,
                ready=self._ready,
                version=self._version,
                limits=tuple((k, v if not r or time.time() < r else 0.0) for k, v, r in self._limits),
            )
            self._summary = s
            self._summary_min = minute
            return s


OPENAI_DEFAULT = PRICES["gpt-6.2-sol"]
GEMINI_DEFAULT = PRICES["gemini-4-neon"]


def _cached_cost(model: str, inp: int, cached: int, out: int, default) -> Tuple[Usage, float]:
    """OpenAI / Gemini style: cached tokens are a part of the input count."""
    cached = max(0, min(cached, inp))
    p_in, p_out, _w5, _w1h, p_r = price_for(model, default)
    cost = ((inp - cached) * p_in + cached * p_r + out * p_out) / 1_000_000
    return Usage(inp - cached, out, 0, cached, cost, 1), cost


class CodexLedger(TokenLedger):
    """OpenAI Codex (the ChatGPT coding app/CLI): ~/.codex/sessions/**/rollout-*.jsonl.

    One `token_usage_record` per model response (deduped by response id); the model comes from the
    latest `turn_context`. `token_count` events also carry the plan's usage windows (5-hour, weekly)."""

    name = "Codex"

    @staticmethod
    def default_root() -> Path:
        return Path.home() / ".codex"

    def _files(self, since_ts: float) -> Iterable[Path]:
        out = []
        for sub in ("sessions", "archived_sessions"):
            base = self.root / sub
            if not base.is_dir():
                continue
            for p in base.rglob("rollout-*.jsonl"):
                try:
                    if p.stat().st_mtime >= since_ts:
                        out.append(p)
                except OSError:
                    continue
        return out

    def _session_of(self, path: Path) -> str:
        return path.stem[-36:]

    def _wanted(self, line: bytes) -> bool:
        return b'"token_usage_record"' in line or b'"turn_context"' in line or b'"rate_limits"' in line

    def _records(self, path: Path, rec: dict, state: Dict[str, str]) -> Iterable[Record]:
        typ = rec.get("type")
        pl = rec.get("payload") or {}
        if typ == "turn_context":
            if pl.get("model"):
                state["model"] = str(pl["model"])
            if pl.get("cwd"):
                state["project"] = _project_name(str(pl["cwd"]))
            return
        if typ == "event_msg" and pl.get("type") == "token_count":
            rl = pl.get("rate_limits") or {}
            lim = []
            for k in ("primary", "secondary"):
                w = rl.get(k) or {}
                if "used_percent" in w:
                    mins = int(w.get("window_minutes") or 0)
                    label = "WEEK" if mins >= 7 * 1440 else (f"{mins // 60}H" if mins >= 60 else f"{mins}M")
                    lim.append((label, float(w["used_percent"]), float(w.get("resets_at") or 0)))
            ts = _parse_ts(rec.get("timestamp") or "")
            if lim and ts is not None:
                with self._lock:
                    if ts.timestamp() >= self._limits_ts:
                        self._limits_ts = ts.timestamp()
                        self._limits = tuple(lim)
                        self._summary = None
            return
        if typ != "token_usage_record":
            return
        u = pl.get("usage") or {}
        ts = _parse_ts(rec.get("timestamp") or "")
        if ts is None or not isinstance(u, dict):
            return
        model = state.get("model", "gpt-6.2-sol")
        usage, _ = _cached_cost(model, int(u.get("input_tokens") or 0), int(u.get("cached_input_tokens") or 0),
                                int(u.get("output_tokens") or 0), OPENAI_DEFAULT)
        key = str(pl.get("response_id") or f"{path.name}:{rec.get('ordinal')}")
        yield key, ts, model, usage, state.get("project", ""), str(pl.get("session_id") or self._session_of(path))


class AntigravityLedger(TokenLedger):
    """Google Antigravity: ~/.gemini/antigravity/brain/<conversation>/.system_generated/logs/transcript.jsonl.

    Each PLANNER_RESPONSE step carries model, input_tokens (cache reads included), cache_read_tokens and
    output_tokens. Effort suffixes (-high, -medium) are priced as the base model."""

    name = "Antigravity"

    @staticmethod
    def default_root() -> Path:
        return Path.home() / ".gemini" / "antigravity" / "brain"

    def _files(self, since_ts: float) -> Iterable[Path]:
        out = []
        if not self.root.is_dir():
            return out
        for conv in self.root.iterdir():
            p = conv / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                if p.stat().st_mtime >= since_ts:
                    out.append(p)
            except OSError:
                continue
        return out

    def _session_of(self, path: Path) -> str:
        return path.parents[2].name

    def _wanted(self, line: bytes) -> bool:
        return b'"input_tokens"' in line

    def _records(self, path: Path, rec: dict, state: Dict[str, str]) -> Iterable[Record]:
        if "input_tokens" not in rec:
            return
        ts = _parse_ts(str(rec.get("created_at") or rec.get("timestamp") or ""))
        if ts is None:
            return
        model = str(rec.get("model") or "gemini-4-neon")
        usage, _ = _cached_cost(model, int(rec.get("input_tokens") or 0), int(rec.get("cache_read_tokens") or 0),
                                int(rec.get("output_tokens") or 0), GEMINI_DEFAULT)
        conv = self._session_of(path)
        yield f"{conv}:{rec.get('step_index')}", ts, model, usage, "", conv


LEDGERS = {"claude": TokenLedger, "codex": CodexLedger, "antigravity": AntigravityLedger}


def fmt_tokens(n: float) -> str:
    n = float(n)
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e3:
        return f"{n / 1e3:.0f}K"
    return f"{int(n)}"


def fmt_money(v: float) -> str:
    if v >= 1000:
        return f"${v:,.0f}"
    if v >= 100:
        return f"${v:.0f}"
    return f"${v:.2f}"


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Daily Claude Code token usage and API-equal dollar value.")
    ap.add_argument("--days", type=int, default=8, help="how many days to show (default 8)")
    ap.add_argument("--app", choices=sorted(LEDGERS), default="claude", help="claude (default), codex or antigravity")
    ap.add_argument("--root", default=None, help="transcripts folder (default: the app's own)")
    a = ap.parse_args(argv)
    led = LEDGERS[a.app](Path(a.root) if a.root else None, history_days=max(1, a.days))
    t0 = time.perf_counter()
    led.scan()
    print(f"{led.name} usage, API-equal value (scanned in {time.perf_counter() - t0:.1f} s)\n")
    print(f"{'day':<12}{'replies':>8}{'input':>9}{'output':>9}{'cache wr':>10}{'cache rd':>10}{'tokens':>9}{'USD':>10}")
    total = Usage()
    for i in range(a.days - 1, -1, -1):
        d = date.today() - timedelta(days=i)
        du = led.day(d)
        u = du.total if du else Usage()
        total.add(u)
        print(f"{d.isoformat():<12}{u.replies:>8}{fmt_tokens(u.input):>9}{fmt_tokens(u.output):>9}"
              f"{fmt_tokens(u.cache_write):>10}{fmt_tokens(u.cache_read):>10}{fmt_tokens(u.tokens):>9}{u.cost:>10.2f}")
    print(f"{'total':<12}{total.replies:>8}{fmt_tokens(total.input):>9}{fmt_tokens(total.output):>9}"
          f"{fmt_tokens(total.cache_write):>10}{fmt_tokens(total.cache_read):>10}{fmt_tokens(total.tokens):>9}{total.cost:>10.2f}")
    today = led.day(date.today())
    if today and today.models:
        print("\nToday by model:")
        for m, u in sorted(today.models.items(), key=lambda kv: -kv[1].cost):
            print(f"  {short_model(m):<14}{fmt_tokens(u.tokens):>9} tokens  ${u.cost:,.2f}")
        if any(p != "?" for p in today.projects):
            print("Today by project:")
            for p, c in sorted(today.projects.items(), key=lambda kv: -kv[1])[:8]:
                print(f"  {p[:28]:<30}${c:,.2f}")
    lim = led.summary().limits
    if lim:
        print("Plan usage: " + " · ".join(f"{k} {v:.0f}%" for k, v in lim))
    print("\nPrices: the provider's standard API list rates per million tokens; a subscription bills differently.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
