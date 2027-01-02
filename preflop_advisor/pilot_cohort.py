"""Seeded scenario coverage and family isolation for the optional PLO4 pilot."""

from __future__ import annotations

import random

PILOT_SCENARIOS = frozenset({"BTN_FIRST_IN", "BTN_VS_LIMPERS", "BB_VS_BTN_OPEN"})


def pilot_holdout_families(candidates: tuple[tuple[str, str, str | None], ...], seed: int, share: float) -> set[str]:
    """Find a family split covering every scenario on both sides, or refuse."""
    if any(scenario not in PILOT_SCENARIOS for _, _, scenario in candidates):
        raise ValueError("Every pilot candidate must have a supported scenario")
    families = sorted({family for _, family, _ in candidates})
    if len(families) < 2:
        raise ValueError("The pilot requires distinct hand families")
    preferred = min(len(families) - 1, max(1, round(len(families) * share)))
    sizes = list(dict.fromkeys(size for size in (preferred, 3, 2, 1) if size < len(families)))
    source = random.Random(seed)  # nosec B311
    for attempt in range(512):
        held = set(source.sample(families, sizes[attempt % len(sizes)]))
        if _covers_scenarios(candidates, held):
            return held
    raise ValueError("Cannot isolate hand families with all three scenarios in practice and holdout")


def _covers_scenarios(candidates: tuple[tuple[str, str, str | None], ...], held: set[str]) -> bool:
    practice = {scenario for _, family, scenario in candidates if family not in held}
    holdout = {scenario for _, family, scenario in candidates if family in held}
    return practice == PILOT_SCENARIOS and holdout == PILOT_SCENARIOS


def pilot_practice_pool(
    scenarios: tuple[tuple[str, str], ...], practice: tuple[str, ...], seed: int, attempt: int
) -> tuple[str, ...]:
    """Cycle seeded scenario order so every three training slots cover the pilot."""
    order = sorted(PILOT_SCENARIOS)
    random.Random(seed).shuffle(order)  # nosec B311
    scenario = order[attempt % len(order)]
    by_item = dict(scenarios)
    return tuple(item for item in practice if by_item[item] == scenario)


def validate_pilot_splits(
    scenarios: tuple[tuple[str, str], ...], practice: tuple[str, ...], holdout: tuple[str, ...]
) -> None:
    by_item = dict(scenarios)
    if len(by_item) != len(scenarios) or set(by_item) != set(practice) | set(holdout):
        raise ValueError("Pilot scenarios must identify every assigned item exactly once")
    if any({by_item[item] for item in side} != PILOT_SCENARIOS for side in (practice, holdout)):
        raise ValueError("Every pilot scenario needs practice and holdout items")
