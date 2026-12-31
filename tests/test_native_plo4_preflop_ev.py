"""Verify the scope and independently known values of a native PLO4 report."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-plo4-ev-v1/plo4-seed42.jsonl"
DIGEST = "4f356cdd58973e75004cd9dc6f353786b35fdec167ff7f7b23c2a70ce93b6907"
OPTIONS = [
    "--game",
    "plo4",
    "--range0",
    "AsAhKdQd",
    "--range1",
    "QcQhJsJh",
    "--iterations",
    "2",
    "--samples",
    "2",
    "--ev-samples",
    "2",
    "--report-rows",
    "0",
    "--sb",
    "1",
    "--bb",
    "2",
    "--seed",
    "42",
    "--backend",
    "cpu_ref",
    "--br-samples",
    "2",
]


def _cards(hand):
    return {hand[i : i + 2] for i in range(0, len(hand), 2)}


def test_native_plo4_preflop_remains_diagnostic():
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == DIGEST
    report = inspect_preflop_ev(FIXTURE)
    assert report.manifest["game"] == "plo4"
    assert report.manifest["trainer_compatible"] is False
    assert report.manifest["context_identity_complete"] is False
    assert report.row_count == report.rows_with_ev == 2
    assert report.summary["scope_complete"] is True
    expected = [
        ("AsAhKdQd", ("fold", "all-in"), 0.5),
        ("QcQhJsJh", ("fold", "call"), 1.0),
    ]
    for row, (hand, actions, posted_blind) in zip(report.preview, expected, strict=True):
        assert _cards(row["hand"]) == _cards(hand)
        assert row["context_identity"] is None
        assert tuple(a["descriptor"] for a in row["actions"]) == actions
        assert sum(a["probability"] for a in row["actions"]) == pytest.approx(1)
        # Net fold value is the negative of the player's already posted blind.
        assert row["pot_bb"] - row["to_call_bb"] == posted_blind
        assert row["actions"][0]["ev_bb"] == -posted_blind
        assert all(a["samples"] == 2 and a["standard_error_bb"] >= 0 for a in row["actions"])


def test_regenerate_native_plo4_preflop(tmp_path):
    executable = os.environ.get("POKER_EVAL_PREFLOP_SOLVE")
    if not executable:
        pytest.skip("Set POKER_EVAL_PREFLOP_SOLVE to the pinned poker-eval executable")
    output = tmp_path / "report.jsonl"
    subprocess.run(
        [executable, *OPTIONS, "--ev-output", str(output)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env={key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))},
    )
    assert output.read_bytes() == FIXTURE.read_bytes()


def test_native_plo4_preview_shows_decision_context(qtbot):
    from preflop_advisor.preflop_ev_dialog import PreflopEVDialog

    dialog = PreflopEVDialog(inspect_preflop_ev(FIXTURE), None)
    qtbot.addWidget(dialog)
    assert dialog.decisions.item(0, 5).text() == "1.5"
    assert dialog.decisions.item(0, 6).text() == "1"
    assert dialog.decisions.item(0, 7).text() == "Generated"
    dialog.decisions.selectRow(1)
    assert dialog.decisions.item(1, 5).text() == "51"
    assert dialog.decisions.item(1, 6).text() == "50"
    assert dialog.decisions.item(1, 7).text() == "0"
