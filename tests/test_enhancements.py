"""Unit tests for verified_loop.py and cdp-screenshot-tab.py stitching."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from PIL import Image

from verified_loop import VerifiedLoop, main as loop_main

ROOT = Path(__file__).resolve().parent.parent


def _load_screenshot_mod():
    spec = importlib.util.spec_from_file_location("cdp_screenshot_tab", ROOT / "cdp-screenshot-tab.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_stitch_tiles_combines_images_vertically(tmp_path):
    mod = _load_screenshot_mod()
    t1 = tmp_path / "tile_0000.png"
    t2 = tmp_path / "tile_0001.png"
    Image.new("RGB", (200, 120), color=(255, 0, 0)).save(t1)
    Image.new("RGB", (200, 80), color=(0, 0, 255)).save(t2)

    out = mod.stitch_tiles([str(t1), str(t2)], str(tmp_path / "full.png"))
    with Image.open(out) as im:
        assert im.size == (200, 200)
        assert im.getpixel((10, 10)) == (255, 0, 0)
        assert im.getpixel((10, 150)) == (0, 0, 255)


def test_verified_loop_enforces_evidence_and_retry_cap(tmp_path):
    state = tmp_path / "loop.json"
    loop = VerifiedLoop.init(
        state,
        goal="Update two records",
        steps=[
            {"id": "s1", "title": "Update A", "verify": "GET /a == ok", "max_attempts": 2},
            {"id": "s2", "title": "Update B", "verify": "GET /b == ok", "max_attempts": 2},
        ],
    )
    assert loop.next_directive()["directive"] == "execute"
    assert loop.next_directive()["step"]["id"] == "s1"

    # Refuses verified=True with empty evidence
    with pytest.raises(ValueError, match="evidence"):
        loop.record_attempt("s1", approach="click", verified=True, evidence="   ")

    # Verified success advances to s2
    d1 = loop.record_attempt("s1", approach="cdp click", verified=True, evidence="GET /a -> 200 ok")
    assert d1["directive"] == "execute"
    assert d1["step"]["id"] == "s2"

    # Two failed attempts exhaust max_attempts=2 and escalate
    d2 = loop.record_attempt("s2", approach="cdp click", verified=False, evidence="422 field missing")
    assert d2["directive"] == "execute"
    assert d2["step"]["attempt_number"] == 2
    assert d2["step"]["previous_approaches"] == ["cdp click"]

    d3 = loop.record_attempt("s2", approach="blur commit", verified=False, evidence="still 422")
    assert d3["directive"] == "escalate"
    assert d3["reason"] == "steps_escalated"

    # Reload from disk in a fresh instance to verify persistence
    reloaded = VerifiedLoop(state)
    assert reloaded.summary()["counts"] == {"pending": 0, "done": 1, "skipped": 0, "escalated": 1}


def test_verified_loop_cli_happy_path_closes(tmp_path, capsys):
    steps_file = tmp_path / "steps.json"
    steps_file.write_text(json.dumps([{"id": "a", "title": "Check A"}]), encoding="utf-8")
    state_file = tmp_path / "state.json"

    assert loop_main(["init", "--state", str(state_file), "--goal", "Smoke", "--steps", str(steps_file)]) == 0
    capsys.readouterr()
    assert loop_main([
        "record", "--state", str(state_file), "--step", "a",
        "--approach", "api check", "--verified", "--evidence", "200 OK",
    ]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["directive"] == "close"
