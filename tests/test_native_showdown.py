"""Independent fixed-holding showdown checks for the native PLO4 pilot."""

import json
import math
from itertools import combinations

import pytest

from preflop_advisor.native_pilot import _omaha
from preflop_advisor.native_showdown import DECK, exact_showdowns
from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev

from .test_native_plo4_preflop_ev import FIXTURE, _cards

HERO = tuple(sorted(_cards("AsAhKdQd")))
VILLAIN = tuple(sorted(_cards("QcQhJsJh")))


def test_reduced_deck_matches_direct_omaha_enumeration():
    board = ("2c", "3d", "4h")
    remaining = ("5s", "6c", "7d", "8h")
    dead = tuple(card for card in DECK if card not in (*HERO, *VILLAIN, *board, *remaining))
    result = exact_showdowns(HERO, VILLAIN, board=board, dead=dead)
    comparisons = [
        (_omaha(HERO, (*board, *runout)), _omaha(VILLAIN, (*board, *runout))) for runout in combinations(remaining, 2)
    ]
    assert result.wins == sum(a > b for a, b in comparisons)
    assert result.ties == sum(a == b for a, b in comparisons)
    assert result.losses == sum(a < b for a, b in comparisons)
    reverse = exact_showdowns(VILLAIN, HERO, board=board, dead=dead)
    assert (reverse.wins, reverse.ties, reverse.losses) == (result.losses, result.ties, result.wins)
    assert reverse.equity == pytest.approx(1 - result.equity)


@pytest.mark.parametrize("board,dead", [(("As",), ()), (("2c", "2c"), ()), (("bad",), ()), ((), ("Qc",))])
def test_showdown_rejects_invalid_cards(board, dead):
    with pytest.raises(ValueError, match="physical cards"):
        exact_showdowns(HERO, VILLAIN, board=board, dead=dead)


def test_complete_board_and_cli(monkeypatch, capsys):
    import sys

    from preflop_advisor.native_showdown import main

    board = ("2c", "3d", "4h", "5s", "6c")
    monkeypatch.setattr(sys, "argv", ["showdown", "AsAhKdQd", "QcQhJsJh", "--board", "".join(board)])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["boards"] == 1
    assert result["equity"] == exact_showdowns(HERO, VILLAIN, board=board).equity


def test_showdown_rejects_impossible_board():
    with pytest.raises(ValueError, match="four-card"):
        exact_showdowns(HERO[:3], VILLAIN)
    dead = tuple(card for card in DECK if card not in (*HERO, *VILLAIN))
    with pytest.raises(ValueError, match="Not enough"):
        exact_showdowns(HERO, VILLAIN, dead=dead)


@pytest.mark.slow
def test_native_pilot_against_exact_fixed_holding_equity():
    counts = exact_showdowns(HERO, VILLAIN)
    assert (counts.wins, counts.ties, counts.losses) == (735418, 1333, 349257)
    assert counts.boards == math.comb(44, 5)
    root, facing = inspect_preflop_ev(FIXTURE).preview
    # The producer's fixed 4096-board equity estimate and continuation
    # sampling still introduce uncertainty even when the oracle is exact.
    expected = (
        (root["actions"][1], (1 + 100 * counts.equity - 50) / 2, 50),
        (facing["actions"][1], 100 * (1 - counts.equity) - 50, 100),
    )
    for action, value, scale in expected:
        error = math.sqrt(scale**2 * 0.25 / 4096 + action["standard_error_bb"] ** 2)
        assert abs(action["ev_bb"] - value) < 4 * error
