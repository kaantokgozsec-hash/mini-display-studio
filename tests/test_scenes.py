from datetime import date, datetime

import pytest
from conftest import to565
from PIL import Image, ImageDraw

from core.mode_menu import ITEMS, ModeMenu
from core.token_usage import AntigravityLedger, CodexLedger, TokenLedger
from renderer.dirty_rect import DirtyRectRenderer
from scenes import token_war as war
from scenes.mode_wheel import ModeWheelRenderer
from scenes.token_screen import PROVIDERS, TokenScreenRenderer

SIZES = ((320, 480), (480, 320))


def stats():
    f = [war.Fighter(k, n, c, h, cost, 10**6, (cost / 7,) * 7, True, 1000, 5, 1.0)
         for (k, n, c, h), cost in zip(war.FIGHTER_DEFS, (155.0, 19.0, 17.0))]
    return war.WarStats(tuple(f), date(2026, 1, 1), date(2026, 1, 7), (1, 1, 1), (("Demo Model", 155.0, 10**6, (1, 2, 3)),))


def inside(hints, size):
    for (x, y, w, h), _ in hints:
        assert x >= 0 and y >= 0 and x + w <= size[0] and y + h <= size[1], (x, y, w, h)


@pytest.mark.parametrize("size", SIZES)
def test_war_draws_every_frame(size):
    r = war.TokenWarRenderer()
    for f in range(war.CYCLE + 1):
        inside(r.draw(Image.new("RGB", size), stats(), datetime(2026, 1, 7, 12), f / war.FPS + 0.01), size)


def test_burst_words_fit_their_star():
    for word, r in [(w, 27) for w in war.WORDS] + [("MAYHEM!", 38), ("K.O.!", 38)]:
        radius, _font, (l, t, rgt, b) = war._burst_fit(r, word)
        a, c = war.INNER * radius, war.INNER * radius * war.SQUASH
        assert ((rgt - l) / (2 * a)) ** 2 + ((b - t) / (2 * c)) ** 2 <= 1.0, word


def test_war_on_the_panel(panel):
    r, w = DirtyRectRenderer(panel), war.TokenWarRenderer()
    img = Image.new("RGB", (320, 480))
    r.present(img, force_full=True)
    for f in range(20):
        r.present(img, prefill=w.draw(img, stats(), datetime(2026, 1, 7, 12), f / war.FPS + 0.01))
        assert (panel.screen == to565(img)).all()


@pytest.mark.parametrize("size", SIZES)
def test_wheel_and_token_screens(size, tmp_path):
    m = ModeMenu()
    m.open(0.0, "auto")
    for _ in ITEMS:
        inside(ModeWheelRenderer().draw(Image.new("RGB", size), m, 1.0), size)
        m.handle("down", False, 0.5)
    for key, cls in zip(PROVIDERS, (TokenLedger, AntigravityLedger, CodexLedger)):
        led = cls(tmp_path)
        led.scan()
        inside(TokenScreenRenderer(key).draw(Image.new("RGB", size), led.summary(), datetime(2026, 1, 7, 12), 1.0), size)
