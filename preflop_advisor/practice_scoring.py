"""Independent frequency and repeated-choice scores for trainer practice."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite


def _distribution(values: Mapping[str, float], name: str) -> dict[str, float]:
    if not values:
        raise ValueError(f"{name} must name at least one action")
    result: dict[str, float] = {}
    for action, value in values.items():
        if not isinstance(action, str) or not action:
            raise ValueError(f"{name} must name legal actions")
        result[action] = _probability(value, name)
    if abs(sum(result.values()) - 1.0) > 1e-9:
        raise ValueError(f"{name} must sum to 1")
    return result


def _probability(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} values must be finite probabilities")
    probability = float(value)
    if not isfinite(probability):
        raise ValueError(f"{name} values must be finite probabilities in [0, 1]")
    if not 0 <= probability <= 1:
        raise ValueError(f"{name} values must be finite probabilities in [0, 1]")
    return probability


def brier_loss(estimate: Mapping[str, float], target: Mapping[str, float]) -> float:
    """Return multiclass Brier loss, without normalizing either distribution."""
    observed = _distribution(estimate, "frequency estimate")
    expected = _distribution(target, "target frequencies")
    if observed.keys() != expected.keys():
        raise ValueError("frequency estimate must name exactly the legal actions")
    return sum((observed[action] - expected[action]) ** 2 for action in expected)


def mix_total_variation(target: Mapping[str, float], played: Mapping[str, int]) -> float | None:
    """Compare repeated choices with the target mix; require at least two attempts."""
    expected = _distribution(target, "target frequencies")
    if played.keys() != expected.keys():
        raise ValueError("played counts must name exactly the legal actions")
    counts: dict[str, int] = {}
    for action, count in played.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("played counts must be nonnegative integers")
        counts[action] = count
    total = sum(counts.values())
    if total < 2:
        return None
    return 0.5 * sum(abs(counts[action] / total - expected[action]) for action in expected)
