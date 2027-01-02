"""Verify the documented two-combo native river reference game only.

This checks a fixed policy and its best-response values. It cannot certify
arbitrary solves or establish a binding to a strategy-analysis row.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path
from typing import Any

from .native_pilot import _cards, _omaha

BOARD = "2c7dThJsQc"
HANDS = ("2dJh2s8s", "Ac6d9h3s")
MAX_BYTES = 64 * 1024


def _values(strategy: str) -> tuple[float, float, float]:
    ranks = [_omaha(_cards(hand), _cards(BOARD)) for hand in HANDS]

    def evaluate(overrides: dict[tuple[int, int], int]) -> float:
        def action_zero(node: int, combo: int) -> float:
            if (node, combo) in overrides:
                return float(overrides[node, combo] == 0)
            return 0.5 if strategy == "uniform" else 0.15 + 0.7 * ((node * 13 + combo * 5) % 7) / 6

        total = 0.0
        for first, second in ((0, 1), (1, 0)):
            share = 0.5 if ranks[first] == ranks[second] else float(ranks[first] > ranks[second])
            small, called = 10 * share - 5, 20 * share - 10
            check = action_zero(0, first)
            after_check = action_zero(2, second)
            facing_first = action_zero(1, first)
            facing_second = action_zero(3, second)
            check_bet = facing_first * -5 + (1 - facing_first) * called
            bet = facing_second * 5 + (1 - facing_second) * called
            total += check * (after_check * small + (1 - after_check) * check_bet) + (1 - check) * bet
        return total / 2

    policy = evaluate({})
    responses = []
    for nodes in ((0, 1), (2, 3)):
        keys = tuple(itertools.product(nodes, range(2)))
        values = (
            evaluate(dict(zip(keys, actions, strict=True))) for actions in itertools.product(range(2), repeat=len(keys))
        )
        responses.append(max(values) if nodes[0] == 0 else -min(values))
    return policy, responses[0], responses[1]


def _match_mapping(actual: Any, expected: dict[str, Any], location: str) -> None:
    if not isinstance(actual, dict) or set(actual) != set(expected):
        raise ValueError(f"{location}: unexpected fields")
    for key, value in expected.items():
        _match(actual[key], value, f"{location}.{key}")


def _match_vector(actual: Any, expected: list[Any], location: str) -> None:
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError(f"{location}: unexpected vector")
    for index, value in enumerate(expected):
        _match(actual[index], value, f"{location}[{index}]")


def _match(actual: Any, expected: Any, location: str) -> None:
    if isinstance(expected, dict):
        _match_mapping(actual, expected, location)
    elif isinstance(expected, list):
        _match_vector(actual, expected, location)
    elif isinstance(expected, float):
        if (
            type(actual) not in (int, float)
            or abs(actual) > 1e12
            or not math.isfinite(actual)
            or not math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-9)
        ):
            raise ValueError(f"{location}: value differs from independent reference")
    elif type(actual) is not type(expected) or actual != expected:
        raise ValueError(f"{location}: unexpected value")


def _units(chips: float | list[float]) -> dict[str, Any]:
    def scale(factor: float) -> float | list[float]:
        return [v * factor for v in chips] if isinstance(chips, list) else chips * factor

    return {"chips": chips, "bb": scale(0.5), "mbb_per_game": scale(500)}


def _expected_certificate(strategy: str, policy: float, br0: float, br1: float) -> dict[str, Any]:
    nashconv = br0 + br1
    return {
        "schema": "pe-plo4-certification/v1",
        "generated_by": "pe-plo4-certify",
        "issue": 283,
        "board": BOARD,
        "game_scope": "heads-up PLO4 river, one fixed bet size, no rake, declared private ranges",
        "mode": "exact",
        "guarantee": "nash",
        "verdict": "certified",
        "reason": "none",
        "converged": True,
        "sampled": False,
        "showdown_path": "pairwise",
        "rake": 0.0,
        "pot_reference": 10.0,
        "big_blind": 2.0,
        "combos": {"declared": [2, 2], "width": 2, "live": [2, 2], "joint_mass": 2.0},
        "policy_value": _units([policy, -policy]),
        "br_value": _units([br0, br1]),
        "br_gap": _units([br0 - policy, br1 + policy]),
        "nashconv": _units(nashconv),
        "exploitability": {**_units(nashconv / 2), "percent_of_reference_pot": nashconv * 5},
        "input": {
            "pot": 10.0,
            "invested": [5.0, 5.0],
            "stacks": [5.0, 5.0],
            "bet_size": 5.0,
            "strategy": strategy,
            "weighted": False,
            "max_iterations": 64,
        },
    }


def _check_iterations(iterations: Any) -> None:
    if not isinstance(iterations, list) or len(iterations) != 2:
        raise ValueError("certificate.br_iterations: invalid iteration count")
    if any(type(value) is not int or not 1 <= value <= 64 for value in iterations):
        raise ValueError("certificate.br_iterations: invalid iteration count")


def _check_certificate_fields(certificate: dict[str, Any], expected: dict[str, Any]) -> None:
    fields = {key: value for key, value in certificate.items() if key != "br_iterations"}
    _match(fields, expected, "certificate")


def verify_river_certificate(certificate: dict[str, Any]) -> dict[str, float]:
    """Return independently checked values or reject an unsupported certificate."""
    if not isinstance(certificate, dict) or not isinstance(certificate.get("input"), dict):
        raise ValueError("certificate.input: missing")  # noqa: TRY004
    strategy = certificate["input"].get("strategy")
    if strategy not in ("uniform", "mixed"):
        raise ValueError("certificate.input.strategy: unsupported policy")
    policy, br0, br1 = _values(strategy)
    nashconv = br0 + br1
    expected = _expected_certificate(strategy, policy, br0, br1)
    _check_iterations(certificate.get("br_iterations"))
    _check_certificate_fields(certificate, expected)
    return {"policy_value_chips": policy, "br0_chips": br0, "br1_chips": br1, "nashconv_chips": nashconv}


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("certificate", type=Path)
    args = parser.parse_args()
    try:
        with args.certificate.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("certificate exceeds size limit")
        result = verify_river_certificate(json.loads(raw, object_pairs_hook=_unique_pairs))
    except (OSError, ValueError, UnicodeError) as error:
        parser.error(str(error))
    print(json.dumps({"scope": "two-combo fixed-policy reference", **result}, sort_keys=True))


if __name__ == "__main__":
    main()
