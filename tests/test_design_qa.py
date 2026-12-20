"""Unit tests for pixelbrowse_design_qa (WCAG 2.2 AA rendered audit engine & CLI)."""

from __future__ import annotations

import json

import pytest

import pixelbrowse_design_qa as dqa


def test_contrast_black_white_and_threshold():
    assert dqa.contrast((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0, rel=1e-3)
    assert dqa.contrast((118, 118, 118), (255, 255, 255)) > 4.5
    assert dqa.contrast((156, 163, 175), (255, 255, 255)) < 4.5
    assert dqa.is_large(24, 400) is True
    assert dqa.is_large(18.67, 700) is True
    assert dqa.is_large(16, 700) is False


def test_sample_audit_detects_all_expected_wcag_findings():
    out = dqa.analyse(dqa.SAMPLE)
    assert out["verdict"] == "BLOCKED"
    codes = {f["code"] for f in out["findings"]}
    assert {
        "REFLOW_SCROLL",
        "TEXT_CONTRAST",
        "NO_FOCUS_INDICATOR",
        "NO_ACCESSIBLE_NAME",
        "TARGET_TOO_SMALL",
        "FOCUS_OBSCURED",
        "NOT_KEYBOARD_REACHED",
        "TEXT_CLIPPED",
        "CONTRAST_UNVERIFIED",
    }.issubset(codes)
    rendered = dqa.render(out)
    assert "design-qa rendered audit: BLOCKED" in rendered
    assert "[BLOCKER] TEXT_CONTRAST" in rendered


def test_clean_snapshot_returns_clean_exit_zero():
    snap = {
        "url": "http://localhost:8000/ok",
        "viewport": {"width": 1280, "height": 800},
        "page": {"scrollWidth": 1280, "clientWidth": 1280},
        "keyboard_pass": {"reached": 1, "wrapped": True},
        "elements": [
            {
                "id": "h1",
                "tag": "h1",
                "interactive": False,
                "text": "Dashboard",
                "rect": {"x": 20, "y": 20, "w": 200, "h": 36},
                "color": "rgb(17, 24, 39)",
                "bg": "rgb(255, 255, 255)",
                "fontSize": 28,
                "fontWeight": 700,
            },
            {
                "id": "button#save",
                "tag": "button",
                "interactive": True,
                "name": "Save",
                "text": "Save",
                "rect": {"x": 20, "y": 80, "w": 96, "h": 36},
                "color": "rgb(255, 255, 255)",
                "bg": "rgb(29, 78, 216)",
                "fontSize": 14,
                "fontWeight": 600,
                "focus": {"indicator": True, "obscured": False, "how": "keyboard"},
            },
        ],
    }
    out = dqa.analyse(snap)
    assert out["verdict"] == "CLEAN"
    assert out["counts"] == {"BLOCKER": 0, "HIGH": 0, "WARN": 0}


def test_waivers_require_reason_and_suppress_matching_finding(tmp_path):
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("id,code,reason\np.hint,TEXT_CONTRAST,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="needs a reason"):
        dqa.load_waivers(str(bad_csv))

    good_csv = tmp_path / "waivers.csv"
    good_csv.write_text(
        "id,code,reason\n"
        "p.hint,TEXT_CONTRAST,Incidental placeholder hint\n"
        "nonexistent,TEXT_CLIPPED,Stale waiver test\n",
        encoding="utf-8",
    )
    waivers = dqa.load_waivers(str(good_csv))
    out = dqa.analyse(dqa.SAMPLE, waivers=waivers)
    assert out["waived"] == 1
    assert not any(f["id"] == "p.hint" and f["code"] == "TEXT_CONTRAST" for f in out["findings"])
    assert "nonexistent:TEXT_CLIPPED" in out["unused_waivers"]


def test_cli_sample_and_snapshot_json(tmp_path, capsys):
    rc = dqa.main(["--sample", "--json"])
    assert rc == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["verdict"] == "BLOCKED"

    snap_file = tmp_path / "snap.json"
    snap_file.write_text(json.dumps(dqa.SAMPLE), encoding="utf-8")
    rc2 = dqa.main(["--snapshot", str(snap_file)])
    assert rc2 == 4
    assert "BLOCKED" in capsys.readouterr().out


def test_collector_js_exists_and_exposes_globals():
    js = dqa.COLLECTOR_PATH.read_text(encoding="utf-8")
    assert "global.designQaSnapshot" in js
    assert "global.designQaFocusProbe" in js
