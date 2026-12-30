"""Independent, fixture-scoped check of the public native PLO4 test profile.

This check never upgrades source identity, reach coverage or grading eligibility.
The scenario is the synthetic poker-eval test fixture documented in the fixture
README. Its explicit opponent policy is independent of the exported EV values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations

from .poker_eval_analysis import AnalysisAction, AnalysisInspection, AnalysisRow

ARTIFACT_SHA256 = "8676eb8dce9656895b052e8647a6de719be2c3ff90e4be816a7f5cfa539e3cd7"
ORACLE_SOURCE_SHA256 = "af0d0ef871319f21c86a5a4f9035fe0969ae1d88fca5a85d9c9af3d56b5d5d8f"
RANKS = "23456789TJQKA"
SUITS = "cdhs"


def _cards(text: str) -> tuple[str, ...]:
    return tuple(text[i : i + 2] for i in range(0, len(text), 2))


def _five(cards: tuple[str, ...]) -> tuple[int, ...]:
    ranks = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    counts = {rank: ranks.count(rank) for rank in set(ranks)}
    groups = sorted(((count, rank) for rank, count in counts.items()), reverse=True)
    flush = len({c[1] for c in cards}) == 1
    unique = set(ranks)
    if 14 in unique:
        unique.add(1)
    straight = next((high for high in range(14, 4, -1) if set(range(high - 4, high + 1)) <= unique), 0)
    made = _made_five(groups, ranks, flush, straight)
    return made if made is not None else _pair_or_high(groups, ranks)


def _made_five(groups: list[tuple[int, int]], ranks: list[int], flush: bool, straight: int) -> tuple[int, ...] | None:
    if flush and straight:
        return (8, straight)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if [g[0] for g in groups] == [3, 2]:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *ranks)
    if straight:
        return (4, straight)
    return None


def _pair_or_high(groups: list[tuple[int, int]], ranks: list[int]) -> tuple[int, ...]:
    if groups[0][0] == 3:
        return (3, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
    if groups[0][0] == groups[1][0] == 2:
        return (2, groups[0][1], groups[1][1], groups[2][1])
    if groups[0][0] == 2:
        return (1, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
    return (0, *ranks)


def _omaha(hand: tuple[str, ...], board: tuple[str, ...]) -> tuple[int, ...]:
    return max(_five((*hole, *public)) for hole in combinations(hand, 2) for public in combinations(board, 3))


def _reference() -> dict[str, tuple[float, float]]:
    """Calculate P0 root probabilities and conditional net-chip EVs from the test game."""
    board = _cards("2c7dThJsQc")
    hero = _cards("AsKsQhJh")
    opponents = (
        (_cards("AdKdQdJd"), 0.5, 0.6),
        (_cards("7s7h6s6h"), 1.5, 0.1),
    )
    hero_value = _omaha(hero, board)
    check_ev = bet_ev = mass = 0.0
    for opponent, weight, opponent_check in opponents:
        if len({*board, *hero, *opponent}) != 13:
            raise ValueError("pilot contains overlapping cards")
        other_value = _omaha(opponent, board)
        share = 1.0 if hero_value > other_value else 0.5 if hero_value == other_value else 0.0
        showdown_small = 10 * share - 5
        showdown_bet = 20 * share - 10
        # Both facing-bet policies call with probability 0.5 in the fixture.
        check_ev += weight * (opponent_check * showdown_small + (1 - opponent_check) * (0.5 * -5 + 0.5 * showdown_bet))
        bet_ev += weight * (0.5 * 5 + 0.5 * showdown_bet)
        mass += weight
    return {"check": (1.0, check_ev / mass), "bet:5chips": (0.0, bet_ev / mass)}


@dataclass(frozen=True)
class PilotEvidence:
    display: str
    weighted_aggregation: str
    economic_grading: str
    full_tree_navigation: str
    reference: tuple[tuple[str, float, float], ...]
    oracle_source_sha256: str = ORACLE_SOURCE_SHA256


def compare_pilot_row(row: AnalysisRow) -> tuple[tuple[str, float, float], ...]:
    """Compare the exported row with the independently enumerated fixture game."""
    reference = _reference()
    if row.hand_id != "0x000c001800000000" or row.hand_mapping != "concrete_mask":
        raise ValueError("pilot hand identity differs")
    if row.conditional_ev_units != "chips" or len(row.actions) != len(reference):
        raise ValueError("pilot action units or count differ")
    if {a.descriptor for a in row.actions} != set(reference):
        raise ValueError("pilot action descriptors differ")
    for action in row.actions:
        _check_pilot_action(action, *reference[action.descriptor])
    return tuple((name, probability, ev) for name, (probability, ev) in reference.items())


def _check_pilot_action(action: AnalysisAction, probability: float, ev: float) -> None:
    if not math.isclose(action.probability, probability, abs_tol=1e-12):
        raise ValueError(f"pilot mismatch for {action.descriptor}")
    if action.conditional_ev is None or not math.isclose(action.conditional_ev, ev, abs_tol=1e-9):
        raise ValueError(f"pilot mismatch for {action.descriptor}")


def native_pilot_evidence(inspection: AnalysisInspection) -> PilotEvidence | None:
    """Return evidence only for the byte-identical public synthetic native fixture."""
    if inspection.artifact_sha256 != ARTIFACT_SHA256:
        return None
    if inspection.row_count != 1 or inspection.decision_context_hash != "sha256:" + f"{100:064x}":
        raise ValueError("pilot context differs")
    reference = compare_pilot_row(next(inspection.iter_rows()))
    return PilotEvidence(
        display="native fixture matches independent PLO4 enumeration",
        weighted_aggregation="unsupported: reach is unverified",
        economic_grading="unsupported: source context and EV provenance are unverified",
        full_tree_navigation="unsupported: a single row does not establish a tree",
        reference=reference,
    )
