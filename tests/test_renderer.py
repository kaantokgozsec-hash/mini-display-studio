import random

import numpy as np
from conftest import to565
from PIL import Image, ImageDraw

from renderer.dirty_rect import DirtyRectRenderer


def test_panel_always_matches_the_frame(panel):
    rng = random.Random(1)
    r = DirtyRectRenderer(panel)
    img = Image.new("RGB", (320, 480), (10, 9, 14))
    r.present(img, force_full=True)
    d = ImageDraw.Draw(img)
    for _ in range(60):
        for _ in range(rng.randint(1, 6)):
            x, y = rng.randint(0, 300), rng.randint(0, 460)
            col = tuple(rng.randint(0, 255) for _ in range(3))
            shape = rng.choice((d.rectangle, d.ellipse))
            shape((x, y, min(319, x + rng.randint(1, 120)), min(479, y + rng.randint(1, 90))), fill=col)
        box = (rng.randint(0, 150), rng.randint(0, 200), rng.randint(10, 160), rng.randint(10, 200))
        r.present(img, prefill=[(box, (10, 9, 14))])
        assert np.array_equal(panel.screen, to565(img))


def test_separate_changes_stay_separate(panel):
    r = DirtyRectRenderer(panel)
    img = Image.new("RGB", (320, 480))
    r.present(img, force_full=True)
    d = ImageDraw.Draw(img)
    # an L-shaped arrangement: one shared bounding box would send far more than it needs
    for box in ((10, 10, 60, 60), (200, 40, 250, 90), (90, 70, 190, 260)):
        d.rectangle(box, fill=(200, 80, 40))
    assert r.present(img).pixels_sent < 45_000 // 1.5


def test_nothing_changed_sends_nothing(panel):
    r = DirtyRectRenderer(panel)
    img = Image.new("RGB", (320, 480), (1, 2, 3))
    r.present(img, force_full=True)
    assert r.present(img).bytes_sent == 0
