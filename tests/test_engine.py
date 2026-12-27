import time

from core.mode_menu import MODES


def wait_for(cond, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.03)
    return False


def press(eng, *names):
    for n in names:
        eng._on_nav(n, False, time.monotonic())


def test_wheel_locks_and_checklist(engine):
    eng, panel = engine
    assert wait_for(lambda: panel.bitmaps)
    press(eng, "open")
    assert wait_for(lambda: eng._scene == "menu")
    press(eng, "down", "right", "right")
    assert wait_for(lambda: eng.checklist_open and eng._scene == "checklist")
    press(eng, "close")
    assert wait_for(lambda: not eng.checklist_open)
    for mode in MODES:
        eng.set_screen_mode(mode)
        want = {"media": "playlist", "auto": None}.get(mode, mode)
        assert wait_for(lambda: want is None or eng._scene == want), (mode, eng._scene)
    assert eng.is_alive()


def test_idle_wheel_keeps_the_mode(engine):
    eng, _panel = engine
    eng.set_screen_mode("tokens")
    press(eng, "open", "down")
    with eng._lock:
        eng._menu.last_input -= 999
    assert wait_for(lambda: not eng._menu.is_open)
    assert eng.screen_mode == "tokens"
