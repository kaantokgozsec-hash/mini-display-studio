"""Keeps private files out of the repository."""

import subprocess

import pytest
from conftest import ROOT

ALLOWED_MEDIA = {"assets/default_anim.gif", "assets/demo_horizontal_wave.gif", "assets/mini_display_studio.ico"}
MEDIA = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".ico", ".bmp")


def test_only_the_program_is_tracked():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    files = out.split("\n")
    assert not [f for f in files if f.startswith("data/") or "backup" in f]
    assert not [f for f in files if f.lower().endswith(MEDIA) and f not in ALLOWED_MEDIA]
