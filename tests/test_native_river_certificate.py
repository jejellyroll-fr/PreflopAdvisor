"""Independent checks of a native, fixed-policy PLO4 river certificate."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.native_pilot import _cards, _omaha

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/native-river-certificate/uniform.json"
BOARD = "2c7dThJsQc"
COMMAND = [
    "--board", BOARD, "--pot", "10", "--invested", "5", "--stack", "5",
    "--bet-size", "5", "--big-blind", "2", "--combos", "2", "--strategy", "uniform",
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


def test_native_certificate_matches_independent_omaha_and_betting_oracle():
    certificate = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert certificate["schema"] == "pe-plo4-certification/v1"
    assert certificate["board"] == BOARD
    assert certificate["verdict"] == "certified"
    assert certificate["mode"] == "exact" and not certificate["sampled"]
    assert certificate["input"]["strategy"] == "uniform"
    assert certificate["input"]["pot"] == 10
    assert certificate["input"]["invested"] == [5, 5]
    assert certificate["input"]["stacks"] == [5, 5]
    assert certificate["input"]["bet_size"] == 5
    assert certificate["combos"]["joint_mass"] == 2
    policy, br0, br1 = _independent_values()
    assert certificate["policy_value"]["chips"] == pytest.approx([policy, -policy])
    assert certificate["br_value"]["chips"] == pytest.approx([br0, br1])
    assert certificate["nashconv"]["chips"] == pytest.approx(br0 + br1)
    assert certificate["exploitability"]["chips"] == pytest.approx((br0 + br1) / 2)


def test_regenerates_native_certificate_when_tool_is_available():
    tool = os.environ.get("POKER_EVAL_PLO4_CERTIFY")
    if not tool:
        pytest.skip("set POKER_EVAL_PLO4_CERTIFY to the pinned native tool")
    output = subprocess.check_output([tool, *COMMAND], text=True)
    assert json.loads(output) == json.loads(FIXTURE.read_text(encoding="utf-8"))
