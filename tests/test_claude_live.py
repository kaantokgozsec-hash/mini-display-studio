"""The Claude screen: only chats that are really working, and exactly what they are doing."""

import json
import os
import time
from datetime import datetime, timezone

import numpy as np
import pytest
from conftest import to565
from PIL import Image

from core.antigravity_watcher import AgyState
from core.claude_watcher import DONE_SHOW_S, ClaudeLiveWatcher, LiveView, Resting, redact, to_snapshot
from renderer.dirty_rect import DirtyRectRenderer
from scenes.claude_live import BG, ClaudeLiveRenderer

NOW = time.time()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class Home:
    """A fake ~/.claude"""

    def __init__(self, root):
        self.root = root
        (root / "sessions").mkdir()
        (root / "projects" / "demo").mkdir(parents=True)

    def status(self, sid, status, since=NOW, pid=1, name=None):
        (self.root / "sessions" / f"{sid}.json").write_text(json.dumps({
            "pid": pid, "sessionId": sid, "name": name or sid, "cwd": "/work/demo", "status": status,
            "statusUpdatedAt": since * 1000, "promptedAt": (since - 5) * 1000}), encoding="utf-8")

    def log(self, sid, *records):
        with open(self.root / "projects" / "demo" / f"{sid}.jsonl", "a", encoding="utf-8", newline="\n") as f:
            for r in records:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")


def prompt(t=NOW - 60, text="please do it"):
    return {"type": "user", "turnOrigin": "human", "timestamp": iso(t), "message": {"role": "user", "content": text}}


def tool(tid, name, t=NOW - 30, **inp):
    return {"type": "assistant", "timestamp": iso(t), "message": {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(tid, t=NOW - 10, error=False, **extra):
    return {"type": "user", "timestamp": iso(t), "toolUseResult": extra, "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "is_error": error, "content": "x"}]}}


def final(text, t=NOW):
    return {"type": "assistant", "timestamp": iso(t), "message": {"stop_reason": "end_turn", "content": [
        {"type": "text", "text": text}]}}


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


@pytest.fixture
def watcher(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeLiveWatcher, "_alive", lambda self, pid, now: pid > 0)
    return ClaudeLiveWatcher(tmp_path)


def test_idle_chat_is_not_shown_even_if_its_file_was_just_touched(home, watcher):
    home.log("old", prompt(NOW - 9000), final("done long ago", NOW - 8900))  # the file's time is right now
    home.status("old", "idle", NOW - 8900)
    v = watcher.poll(NOW)
    assert v.sessions == () and [r.name for r in v.resting] == ["old"]


def test_long_command_keeps_the_chat_working(home, watcher):
    home.log("a", prompt(NOW - 1000), tool("t1", "Bash", NOW - 900, command="make all\nmake test", description="Build everything"))
    os.utime(home.root / "projects" / "demo" / "a.jsonl", (NOW - 900, NOW - 900))
    home.status("a", "busy", NOW - 1000)
    (s,) = watcher.poll(NOW).sessions
    assert (s.state, s.act, s.headline, s.ok) == ("working", "run", "Build everything", None)
    assert s.lines == (("cmd", "make all"), ("code", "make test"))
    assert 890 < NOW - s.act_since < 910


def test_follows_a_turn_from_edit_to_done(home, watcher):
    home.status("a", "busy")
    home.log("a", prompt(), tool("p", "TodoWrite", todos=[{"content": "one", "status": "completed"}, {"content": "two", "status": "in_progress"}]),
             tool("t1", "Edit", file_path="/work/demo/app.py", old_string="a = 1\nb = 2", new_string="a = 1\nb = 3\nc = 4"))
    (s,) = watcher.poll(NOW).sessions
    assert s.headline == "Editing app.py" and s.step == (2, 2, "two")
    assert s.lines == (("del", "b = 2"), ("add", "b = 3"), ("add", "c = 4"))
    home.log("a", result("t1"))
    (s,) = watcher.poll(NOW + 1).sessions
    assert (s.act, s.headline, s.added, s.removed) == ("think", "Just did: Editing app.py", 2, 1)
    home.log("a", tool("t2", "Bash", command="pytest"), result("t2", error=True, stdout="1 failed", stderr="boom"))
    (s,) = watcher.poll(NOW + 2).sessions
    assert s.ok is False and ("err", "boom") in s.lines and [r[2] for r in s.recent] == [False, True]
    home.log("a", final("All finished."))
    home.status("a", "idle", NOW + 3)
    v = watcher.poll(NOW + 3)
    assert v.done_seq == 1 and v.sessions[0].state == "done" and v.sessions[0].headline == "All finished."
    assert to_snapshot(v, 18, NOW + 4).state == AgyState.DONE
    assert to_snapshot(v, 18, NOW + 40).state == AgyState.READY
    v = watcher.poll(NOW + 4 + DONE_SHOW_S)
    assert v.sessions == () and v.done_seq == 1 and len(v.resting) == 1


def test_a_question_means_it_needs_you(home, watcher):
    home.status("a", "busy")
    home.log("a", prompt(), tool("q", "AskUserQuestion", questions=[{"question": "Which one?", "options": [{"label": "Red"}]}]))
    (s,) = watcher.poll(NOW).sessions
    assert s.state == "needs" and ("cmd", "Which one?") in s.lines


def test_closed_chats_disappear_and_slots_stay(home, watcher):
    for sid in "abc":
        home.log(sid, prompt())
        home.status(sid, "busy")
    before = {s.key: s.slot for s in watcher.poll(NOW).sessions}
    home.status("b", "busy", pid=-1)  # its process is gone
    after = {s.key: s.slot for s in watcher.poll(NOW + 1).sessions}
    assert set(after) == {"a", "c"} and all(after[k] == before[k] for k in after)


def test_never_more_than_six_and_works_without_status_files(home, watcher):
    for i in range(8):
        home.log(f"s{i}", prompt())
    (home.root / "sessions").rmdir()
    v = watcher.poll(NOW)
    assert sorted(s.slot for s in v.sessions) == [1, 2, 3, 4, 5, 6]


def test_secrets_and_home_folder_are_masked():
    fake = "sk-" + "a1b2c3d4" * 4
    assert fake not in redact(f"curl -H 'x-api-key: {fake}'")
    assert "hunter2x" not in redact('DB_PASSWORD="hunter2x" run')
    assert "abcdefghijkl" not in redact("Authorization: Bearer abcdefghijkl")
    assert redact(r"cd C:\Users\Someone\code") == r"cd ~\code"
    assert redact("tokens = count(password_field)") == "tokens = count(password_field)"


@pytest.mark.parametrize("size", ((320, 480), (480, 320)))
def test_every_layout_draws_inside_the_screen(home, watcher, size):
    calls = [("Bash", {"command": "x" * 300, "description": "A very long description " * 6}), ("Read", {"file_path": "a.py"}),
             ("Grep", {"pattern": "def"}), ("WebFetch", {"url": "https://example.com/a"}), ("Agent", {"description": "d", "prompt": "p"}),
             ("AskUserQuestion", {"questions": [{"question": "Q?", "options": []}]})]
    for i, (name, inp) in enumerate(calls):
        home.log(f"s{i}", prompt(), tool("w", "Write", file_path="b.py", content="print(1)\n" * 30), result("w"), tool("t", name, **inp))
        home.status(f"s{i}", "busy")
        v = watcher.poll(NOW + i)
        assert len(v.sessions) == i + 1
        r = ClaudeLiveRenderer()
        for f in range(12):
            for (x, y, w, h), _ in r.draw(Image.new("RGB", size), v, 50 + f / 2, NOW):
                assert x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= size[0] and y + h <= size[1]
    for quiet in (LiveView(), LiveView(resting=tuple(Resting(f"chat {i}", NOW) for i in range(9)), running=True)):
        ClaudeLiveRenderer().draw(Image.new("RGB", size), quiet, 1.0, NOW)


def test_panel_shows_exactly_what_was_drawn(home, watcher, panel):
    for sid in "ab":
        home.status(sid, "busy")
        home.log(sid, prompt(), tool("t", "Write", file_path="b.py", content="value = 'text'  # note\n" * 20))
    v = watcher.poll(NOW)
    r, live, img = DirtyRectRenderer(panel), ClaudeLiveRenderer(), Image.new("RGB", (320, 480), BG)
    r.present(img, force_full=True)
    for f in range(40):
        r.present(img, prefill=live.draw(img, v, 10 + f / 4, NOW + f / 4))
        assert np.array_equal(panel.screen, to565(img))
