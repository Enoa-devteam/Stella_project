# SPDX-License-Identifier: AGPL-3.0
"""Synthetic labels exercise the protocol only and never enter study results."""

import pytest

from proactive_eval.b06 import calibration, compare, prepare


def _packet(rater, label=None):
    data = calibration()
    return {"version": data["version"], "rater": rater, "answers": {
        f"{group}-{index + 1}": {
            "welcome": label or ("SPEAK" if index % 2 else "SILENT"),
            "memory": "no", "window": "none", "target": "none", "evidence": "none",
        }
        for group, case in data["cases"].items() for index in range(len(case["turns"]))
    }}


def test_blind_dev_packets(tmp_path):
    destination = tmp_path / "dev"
    prepare(destination)
    a, b = [path.read_text(encoding="utf-8") for path in sorted(destination.iterdir())]
    assert a != b
    assert all("/*PACKET*/null" not in html and '"category"' not in html for html in (a, b))
    with pytest.raises(FileExistsError):
        prepare(destination)


def test_kappa_cannot_open_holdout():
    a, b = _packet("A"), _packet("B")
    assert compare(a, b)["welcome_kappa"] == 1
    b["answers"]["c01-1"]["welcome"] = "AMBIGUOUS"
    result = compare(a, b)
    assert result["needs_review"] == ["c01-1"]
    assert result["welcome_disagreements"] == 1
    assert result["holdout"] == "BLOCKED_ANNOTATION"
    assert compare(a, _packet("B", "SILENT"))["next"] == "revise_and_relabel"
    assert compare(_packet("A", "SPEAK"), _packet("B", "SPEAK"))["welcome_kappa"] is None


def test_reject_missing_mixed_or_duplicate_labels():
    a, b = _packet("A"), _packet("B")
    with pytest.raises(ValueError):
        compare(a, a)
    with pytest.raises(ValueError):
        compare(a, dict(b, version="old"))
    del b["answers"]["c02-1"]
    with pytest.raises(ValueError):
        compare(a, b)
