"""The native PLO4 comparison is bound to the exact diagnostic artifact."""

import copy
import math
from dataclasses import replace
from pathlib import Path

import pytest

from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev
from preflop_advisor.preflop_ev_dialog import PreflopEVDialog
from preflop_advisor.preflop_ev_pilot import EQUITY, LOSSES, TIES, WINS, preflop_pilot_evidence
from preflop_advisor.saved_analysis_catalog import saved_from_preflop_ev

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-plo4-ev-v1/plo4-seed42.jsonl"


def test_native_pilot_compares_both_decisions_without_enabling_grading(qtbot):
    report = inspect_preflop_ev(FIXTURE)
    evidence = preflop_pilot_evidence(report)
    assert evidence is not None
    assert WINS + TIES + LOSSES == math.comb(44, 5)
    first, second = evidence.comparisons
    assert first.expected_bb == pytest.approx((1 + 100 * EQUITY - 50) / 2)
    assert second.expected_bb == pytest.approx(100 * (1 - EQUITY) - 50)
    assert all(abs(item.observed_bb - item.expected_bb) < item.tolerance_bb for item in evidence.comparisons)
    entry = saved_from_preflop_ev(FIXTURE, report)
    assert entry.evidence["Independent pilot"] == evidence.description
    assert entry.evidence["Economic grading"] == entry.evidence["Practice"] == "Unavailable"
    dialog = PreflopEVDialog(report, None)
    qtbot.addWidget(dialog)
    assert "all-in: reference" in dialog.pilot_label.text()
    assert f"Actor 0 AsAhKdQd {EQUITY:.4%}" in dialog.pilot_label.text()
    assert f"Actor 1 QcQhJsJh {1 - EQUITY:.4%}" in dialog.pilot_label.text()
    assert dialog.action_table.item(0, 4).text() == "-0.5"
    assert dialog.action_table.item(1, 4).text() == f"{first.expected_bb:.6g}"
    dialog.decisions.selectRow(1)
    assert "call: reference" in dialog.pilot_label.text()
    assert "Actor 1 QcQhJsJh" in dialog.pilot_label.text()
    assert "Grading remains unavailable" in dialog.pilot_label.text()
    assert dialog.action_table.item(0, 4).text() == "-1"
    assert dialog.action_table.item(1, 4).text() == f"{second.expected_bb:.6g}"


@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "game",
        "hand",
        "probability",
        "ev",
        "nan",
        "error",
        "fold",
        "trainer",
        "identity",
        "row_identity",
        "actor",
    ],
)
def test_pilot_refuses_changed_identity_or_inconsistent_evidence(change):
    report = inspect_preflop_ev(FIXTURE)
    rows = copy.deepcopy(report.preview)
    manifest = dict(report.manifest)
    if change == "digest":
        report = replace(report, sha256="0" * 64)
    elif change == "game":
        manifest["game"] = "holdem"
    elif change == "trainer":
        manifest["trainer_compatible"] = True
    elif change == "identity":
        manifest["context_identity_complete"] = True
    elif change == "row_identity":
        rows[0]["context_identity"] = "invented"
    elif change == "actor":
        rows[0]["actor"] = 1
    elif change == "hand":
        rows[0]["hand"] = "AsAhKdQc"
    elif change == "probability":
        rows[0]["actions"][0]["probability"] = 0.6
    elif change == "fold":
        rows[0]["actions"][0]["ev_bb"] = 0
    else:
        action = rows[0]["actions"][1]
        if change == "error":
            action["standard_error_bb"] = -1
        else:
            action["ev_bb"] = float("nan") if change == "nan" else 1000
    assert preflop_pilot_evidence(replace(report, manifest=manifest, preview=rows)) is None


def test_reformatted_native_report_is_not_the_pinned_artifact(tmp_path):
    path = tmp_path / "report.jsonl"
    # Even a whitespace-only change requires independent evidence for the new bytes.
    path.write_bytes(FIXTURE.read_bytes().replace(b'"record":', b'"record": ', 1))
    report = inspect_preflop_ev(path)
    assert preflop_pilot_evidence(report) is None
    assert "Independent pilot" not in saved_from_preflop_ev(path, report).evidence
