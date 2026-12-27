from core.hotkeys import VK_DOWN, VK_RIGHT, VK_UP, NavKeys, parse_hotkey
from core.mode_menu import ITEMS, MODES, ModeMenu
from core.planner import PlannerConfig


def test_hotkeys_need_ctrl_alt_or_win():
    assert parse_hotkey("p") is None
    assert parse_hotkey("<shift>+p") is None
    assert parse_hotkey("<ctrl>+<alt>+p").label == "Ctrl+Alt+P"


def test_up_down_chord_captures_and_releases():
    n = NavKeys()
    assert n.feed(VK_RIGHT, False, 0.0, False) == (False, None)  # closed: the focused app gets the key
    n.feed(VK_RIGHT, True, 0.05, False)
    n.feed(VK_UP, False, 1.0, False)
    assert n.feed(VK_DOWN, False, 1.1, False) == (True, ("open", False))
    n.feed(VK_UP, True, 1.2, False)
    n.feed(VK_DOWN, True, 1.2, False)
    assert n.feed(VK_RIGHT, False, 1.5, False) == (True, ("right", False))
    assert n.feed(VK_RIGHT, False, 1.8, False) == (True, ("right", True))  # held key = repeat


def test_wheel_double_press_back_and_idle():
    m = ModeMenu()
    m.open(0.0, "auto")
    m.handle("down", False, 0.1)
    assert m.handle("right", False, 0.2) == ("armed", None)
    assert m.handle("right", True, 0.3) == ("ignored", None)  # holding never confirms
    assert m.handle("right", False, 0.4) == ("pick", ITEMS[1].key)
    m.open(0.0, "claude")
    m.handle("left", False, 0.1)
    assert m.handle("left", False, 0.2) == ("back", None)
    m.open(0.0, "claude")
    m.handle("down", False, 1.0)
    assert m.tick(5.0) is None
    assert m.tick(8.1) == "timeout" and not m.is_open


def test_every_wheel_mode_survives_saving():
    # the planner keeps its own list of valid modes; a mode missing there silently resets to auto
    for mode in MODES:
        assert PlannerConfig.from_dict({"screen_mode": mode}).screen_mode == mode
