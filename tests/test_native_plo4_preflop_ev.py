"""Verify the scope and independently known values of a native PLO4 report."""

import hashlib
import math
import os
import random
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.native_pilot import RANKS, SUITS, _omaha
from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-plo4-ev-v1/plo4-seed42.jsonl"
DIGEST = "509c742aac96a6837738db77fe9ddd34c31baf07d6579c8000fff12187735ef9"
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
    "4096",
    "--ev-samples",
    "128",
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
        assert all(a["samples"] == 128 and a["standard_error_bb"] >= 0 for a in row["actions"])


@pytest.mark.slow
def test_native_plo4_action_estimates_against_independent_showdowns():
    hero = tuple(sorted(_cards("AsAhKdQd")))
    villain = tuple(sorted(_cards("QcQhJsJh")))
    deck = [rank + suit for rank in RANKS for suit in SUITS if rank + suit not in (*hero, *villain)]
    rng = random.Random(1729)
    wins = ties = 0
    oracle_samples = 8192
    for _ in range(oracle_samples):
        board = tuple(rng.sample(deck, 5))
        first, second = _omaha(hero, board), _omaha(villain, board)
        wins += first > second
        ties += first == second
    equity = (wins + ties / 2) / oracle_samples
    report = inspect_preflop_ev(FIXTURE)
    root, facing = report.preview
    assert [a["probability"] for a in facing["actions"]] == [0.5, 0.5]
    # The all-in is 50 bb per player. Facing a shove, calling returns
    # 100 * equity - 50; at the root the opponent folds half the time for +1 bb.
    expected = (
        (root["actions"][1], (1 + 100 * equity - 50) / 2, 50),
        (facing["actions"][1], 100 * (1 - equity) - 50, 100),
    )
    for action, value, scale in expected:
        # Include the producer's shared 4096-board equity estimate, independent
        # oracle sampling and its reported continuation standard error.
        error = math.sqrt(scale**2 * 0.25 * (1 / 4096 + 1 / oracle_samples) + action["standard_error_bb"] ** 2)
        assert abs(action["ev_bb"] - value) < 4 * error


@pytest.mark.parametrize("variable", ["POKER_EVAL_PREFLOP_SOLVE", "POKER_EVAL_COMPAT_PREFLOP_SOLVE"])
def test_regenerate_native_plo4_preflop(tmp_path, variable):
    executable = os.environ.get(variable)
    if not executable:
        pytest.skip(f"Set {variable} to a poker-eval executable")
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
