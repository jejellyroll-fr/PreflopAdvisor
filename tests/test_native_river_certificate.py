"""Independent checks of a native, fixed-policy PLO4 river certificate."""

import itertools
import json
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.native_pilot import _cards, _omaha

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/native-river-certificate/uniform.json"
BOARD = "2c7dThJsQc"
COMMAND = [
    "--board",
    BOARD,
    "--pot",
    "10",
    "--invested",
    "5",
    "--stack",
    "5",
    "--bet-size",
    "5",
    "--big-blind",
    "2",
    "--combos",
    "2",
    "--strategy",
    "uniform",
]


def _generated_hands():
    """Reproduce the two legal range entries from the pinned native sampler."""
    deck = tuple(rank + suit for suit in "cdhs" for rank in "23456789TJQKA")
    live = tuple(card for card in deck if card not in _cards(BOARD))
    state = 0x5EED2026
    hands = []
    while len(hands) < 2:
        hand = set()
        while len(hand) < 4:
            state = (state * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
            hand.add(live[(state >> 33) % len(live)])
        if hand not in hands:
            hands.append(hand)
    return tuple(tuple(card for card in deck if card in hand) for hand in hands)


def _independent_values():
    """Evaluate the uniform policy and information-set best responses by hand.

    Each holding has exactly one compatible opponent holding in this game.
    The oracle uses the Python five-card evaluator and Omaha's two-hole,
    three-board rule, independently of the native certificate implementation.
    """
    board = _cards(BOARD)
    hands = _generated_hands()
    assert len(set(hands[0]) & set(hands[1])) == 0
    ranks = [_omaha(hand, board) for hand in hands]
    policy = []
    best0 = []
    best1 = []
    for own, other in ((0, 1), (1, 0)):
        share = 1.0 if ranks[own] > ranks[other] else 0.5 if ranks[own] == ranks[other] else 0.0
        small = 10 * share - 5
        called = 20 * share - 10
        check = 0.5 * small + 0.5 * (0.5 * -5 + 0.5 * called)
        bet = 0.5 * 5 + 0.5 * called
        policy.append(0.5 * check + 0.5 * bet)
        best0.append(max(0.5 * small + 0.5 * max(-5, called), bet))
        best1.append(0.5 * max(-small, 0.5 * 5 - 0.5 * called) + 0.5 * max(-5, -called))
    return sum(policy) / 2, sum(best0) / 2, sum(best1) / 2


def _mixed_values(reverse_showdown=False):
    """Enumerate both deals and all legal pure responses to the mixed policy."""
    hands = _generated_hands()
    ranks = [_omaha(hand, _cards(BOARD)) for hand in hands]
    assert ranks[0][0] == 3 and ranks[1][0] == 0
    assert ranks[0] > ranks[1]

    def evaluate(overrides):
        total = 0.0
        for first, second in ((0, 1), (1, 0)):
            share = 0.5 if ranks[first] == ranks[second] else float(ranks[first] > ranks[second])
            if reverse_showdown:
                share = 1 - share
            small = 10 * share - 5
            called = 20 * share - 10

            def action_zero(infoset, combo):
                key = (infoset, combo)
                if key in overrides:
                    return float(overrides[key] == 0)
                return 0.15 + 0.7 * ((infoset * 13 + combo * 5) % 7) / 6

            root_check = action_zero(0, first)
            after_check = action_zero(2, second)
            facing_p0 = action_zero(1, first)
            facing_p1 = action_zero(3, second)
            check_check = small
            check_bet = facing_p0 * -5 + (1 - facing_p0) * called
            bet = facing_p1 * 5 + (1 - facing_p1) * called
            total += root_check * (after_check * check_check + (1 - after_check) * check_bet)
            total += (1 - root_check) * bet
        return total / 2

    policy = evaluate({})
    best = []
    for infosets in ((0, 1), (2, 3)):
        keys = tuple(itertools.product(infosets, range(2)))
        values = (
            evaluate(dict(zip(keys, actions, strict=True))) for actions in itertools.product(range(2), repeat=len(keys))
        )
        best.append(max(values) if infosets[0] == 0 else -min(values))
    return policy, *best


def _assert_certificate(certificate, strategy, values):
    assert certificate["schema"] == "pe-plo4-certification/v1"
    assert certificate["generated_by"] == "pe-plo4-certify"
    assert certificate["issue"] == 283
    assert certificate["board"] == BOARD
    assert certificate["game_scope"] == "heads-up PLO4 river, one fixed bet size, no rake, declared private ranges"
    assert certificate["verdict"] == "certified"
    assert certificate["guarantee"] == "nash"
    assert certificate["reason"] == "none"
    assert certificate["converged"] is True
    assert certificate["mode"] == "exact" and certificate["sampled"] is False
    assert certificate["showdown_path"] == "pairwise"
    assert certificate["rake"] == 0
    assert certificate["pot_reference"] == 10
    assert certificate["big_blind"] == 2
    assert certificate["combos"] == {"declared": [2, 2], "width": 2, "live": [2, 2], "joint_mass": 2}
    assert certificate["input"] == {
        "pot": 10,
        "invested": [5, 5],
        "stacks": [5, 5],
        "bet_size": 5,
        "strategy": strategy,
        "weighted": False,
        "max_iterations": 64,
    }
    policy, br0, br1 = values
    assert certificate["policy_value"]["chips"] == pytest.approx([policy, -policy])
    assert certificate["br_value"]["chips"] == pytest.approx([br0, br1])
    assert certificate["nashconv"]["chips"] == pytest.approx(br0 + br1)
    assert certificate["exploitability"]["chips"] == pytest.approx((br0 + br1) / 2)
    gap = [br0 - policy, br1 + policy]
    expected = {
        "policy_value": [policy, -policy],
        "br_value": [br0, br1],
        "br_gap": gap,
        "nashconv": br0 + br1,
        "exploitability": (br0 + br1) / 2,
    }
    for field, chips in expected.items():
        values = certificate[field]
        if isinstance(chips, list):
            assert values["chips"] == pytest.approx(chips)
            assert values["bb"] == pytest.approx([v / 2 for v in chips])
            assert values["mbb_per_game"] == pytest.approx([v * 500 for v in chips])
        else:
            assert values["chips"] == pytest.approx(chips)
            assert values["bb"] == pytest.approx(chips / 2)
            assert values["mbb_per_game"] == pytest.approx(chips * 500)
    assert certificate["exploitability"]["percent_of_reference_pot"] == pytest.approx((br0 + br1) * 5)


def test_native_certificate_matches_independent_omaha_and_betting_oracle():
    certificate = json.loads(FIXTURE.read_text(encoding="utf-8"))
    _assert_certificate(certificate, "uniform", _independent_values())


def test_mixed_policy_detects_reversed_showdown_winners():
    certificate = json.loads(FIXTURE.with_name("mixed.json").read_text(encoding="utf-8"))
    _assert_certificate(certificate, "mixed", _mixed_values())
    with pytest.raises(AssertionError):
        _assert_certificate(certificate, "mixed", _mixed_values(reverse_showdown=True))


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        (None, "rake", 1),
        (None, "big_blind", 1),
        (None, "converged", False),
        ("input", "weighted", True),
        ("input", "strategy", "mixed"),
        ("combos", "declared", [3, 2]),
        ("combos", "live", [1, 2]),
        ("br_gap", "chips", [0, 0]),
        ("nashconv", "bb", 0),
    ],
)
def test_rejects_mislabeled_game(section, key, value):
    certificate = json.loads(FIXTURE.read_text(encoding="utf-8"))
    (certificate[section] if section else certificate)[key] = value
    with pytest.raises(AssertionError):
        _assert_certificate(certificate, "uniform", _independent_values())


@pytest.mark.parametrize("strategy", ["uniform", "mixed"])
def test_regenerates_native_certificate_when_tool_is_available(strategy):
    tool = os.environ.get("POKER_EVAL_PLO4_CERTIFY")
    if not tool:
        pytest.skip("set POKER_EVAL_PLO4_CERTIFY to the pinned native tool")
    command = [*COMMAND[:-1], strategy]
    output = subprocess.check_output([tool, *command], text=True)
    fixture = FIXTURE.with_name(f"{strategy}.json")
    assert json.loads(output) == json.loads(fixture.read_text(encoding="utf-8"))
