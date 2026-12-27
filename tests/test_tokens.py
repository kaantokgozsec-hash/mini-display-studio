import json
import tracemalloc
from datetime import datetime, timezone

import pytest

from core.token_usage import AntigravityLedger, CodexLedger, TokenLedger

NOW = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def claude(mid, req, model="claude-opus-5-5", **extra):
    u = {"input_tokens": 10, "output_tokens": 1000, "cache_creation_input_tokens": 2000,
         "cache_read_input_tokens": 100_000, "cache_creation": {"ephemeral_1h_input_tokens": 2000}, **extra}
    return json.dumps({"type": "assistant", "timestamp": NOW, "requestId": req, "cwd": "C:\\x\\Demo",
                       "message": {"id": mid, "model": model, "usage": u}}) + "\n"


ONE = (10 * 4 + 1000 * 20 + 2000 * 8 + 100_000 * 0.2) / 1e6


def test_claude_counts_each_reply_once_and_resumes(tmp_path):
    f = tmp_path / "p" / "s.jsonl"
    f.parent.mkdir()
    f.write_text(claude("m1", "r1") * 3 + claude("m2", "r2") + claude("m3", "r3", model="<synthetic>"), encoding="utf-8")
    led = TokenLedger(tmp_path)
    led.scan()
    assert led.summary().usage.replies == 2
    assert led.summary().usage.cost == pytest.approx(2 * ONE)
    half = claude("m4", "r4", speed="fast")
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(half[:50])
    assert not led.scan()  # a half-written line waits
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(half[50:])
    assert led.scan()
    assert led.summary().usage.cost == pytest.approx(4 * ONE)  # fast mode bills double
    assert led.summary().top_project == "Demo"


def test_big_transcript_is_streamed(tmp_path):
    f = tmp_path / "p" / "big.jsonl"
    f.parent.mkdir()
    filler = json.dumps({"type": "user", "text": "x" * 100_000}) + "\n"
    with open(f, "w", encoding="utf-8", newline="\n") as fh:
        for i in range(400):
            fh.write(filler)
        fh.write(claude("m1", "r1"))
    led = TokenLedger(tmp_path)
    tracemalloc.start()
    led.scan()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert led.summary().usage.replies == 1
    assert peak < 5_000_000  # the file is 40 MB


def test_codex_model_cache_and_limits(tmp_path):
    f = tmp_path / "sessions" / "rollout-x.jsonl"
    f.parent.mkdir()
    rows = [
        {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "cwd": "/x/Demo"}},
        {"type": "token_usage_record", "timestamp": NOW, "payload": {"response_id": "a", "usage": {
            "input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 100}}},
        {"type": "event_msg", "timestamp": NOW, "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": 7.0, "window_minutes": 300, "resets_at": 4e9},
            "secondary": {"used_percent": 50.0, "window_minutes": 10080, "resets_at": 1}}}},
    ]
    f.write_text("".join(json.dumps(r) + "\n" for r in rows * 2), encoding="utf-8")
    led = CodexLedger(tmp_path)
    led.scan()
    s = led.summary()
    assert s.usage.replies == 1
    assert s.usage.cost == pytest.approx((600 * 8 + 400 * 0.4 + 100 * 40) / 1e6)
    assert s.limits == (("5H", 7.0), ("WEEK", 0.0))  # a window past its reset shows 0


def test_antigravity(tmp_path):
    f = tmp_path / "conv" / ".system_generated" / "logs" / "transcript.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"step_index": 1, "created_at": NOW, "model": "gemini-4-hydrogen-high",
                             "input_tokens": 1000, "cache_read_tokens": 200, "output_tokens": 10}) + "\n", encoding="utf-8")
    led = AntigravityLedger(tmp_path)
    led.scan()
    assert led.summary().usage.cost == pytest.approx((800 * 1.5 + 200 * 0.075 + 10 * 7.5) / 1e6)
