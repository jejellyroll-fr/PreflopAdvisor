"""Shared eligibility and arithmetic for economic EV scoring."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .strategy import DISTRIBUTION_TOLERANCE, StrategyResult

PRACTICE_THRESHOLD_BB = 0.02
MISTAKE_THRESHOLD_BB = 0.25
EV_LOSS_DECIMALS = 6
SCORING_VERSION = 1
DEFAULT_THRESHOLDS = ((0.05, "Correct"), (0.25, "Inaccuracy"), (0.75, "Mistake"))
BLUNDER = "Blunder"


@dataclass(frozen=True)
class Score:
    """An exact EV comparison, or a reason it must abstain."""

    loss_bb: float | None
    best_action: str | None
    chosen_ev_bb: float | None
    best_ev_bb: float | None
    reason: str = ""

    @property
    def eligible(self) -> bool:
        return self.loss_bb is not None


def strategy_issue(
    results: Sequence[StrategyResult],
    legal_actions: Sequence[str] | None = None,
    chips_per_bb: float | None = None,
) -> str:
    """The reason a strategy vector is unsuitable for exact economic grading, if any."""
    if chips_per_bb is not None and (not math.isfinite(chips_per_bb) or chips_per_bb <= 0):
        return "invalid_chips_per_bb"
    if not results:
        return "no_actions"
    distribution = distribution_issue(results, legal_actions)
    if distribution:
        return distribution
    for result in results:
        if result.economic_refusal:
            return result.economic_refusal
    if any(result.ev is None or not math.isfinite(result.ev) for result in results):
        return "incomplete_or_nonfinite_ev"
    uncertainty = _bound_declaration_issue(results, chips_per_bb)
    if uncertainty:
        return uncertainty
    if chips_per_bb is not None:
        values = [result.ev / chips_per_bb for result in results if result.ev is not None]
        if not all(math.isfinite(value) for value in values):
            return "nonfinite_normalized_ev"
        if not math.isfinite(max(values) - min(values)):
            return "nonfinite_ev_loss"
        issue = _uncertainty_issue(results, chips_per_bb)
        if issue:
            return issue
    return ""


def _bound_declaration_issue(results: Sequence[StrategyResult], chips_per_bb: float | None) -> str:
    bounds = [result.ev_uncertainty for result in results]
    if not all(_valid_bound(bound) for bound in bounds):
        return "invalid_ev_uncertainty"
    supplied = sum(bound is not None for bound in bounds)
    if 0 < supplied < len(bounds):
        return "incomplete_ev_uncertainty"
    if supplied and chips_per_bb is None:
        return "ev_uncertainty_unit_unverified"
    return ""


def _valid_bound(bound: float | None) -> bool:
    return bound is None or (math.isfinite(bound) and bound >= 0)


def _ev_intervals(results: Sequence[StrategyResult], chips_per_bb: float) -> list[tuple[float, float, float]] | str:
    intervals = []
    for result in results:
        if result.ev is None:
            return "incomplete_or_nonfinite_ev"
        center = result.ev / chips_per_bb
        radius = (result.ev_uncertainty or 0) / chips_per_bb
        low, high = center - radius, center + radius
        if not math.isfinite(low) or not math.isfinite(high):
            return "nonfinite_ev_uncertainty"
        intervals.append((center, low, high))
    return intervals


def _uncertainty_issue(results: Sequence[StrategyResult], chips_per_bb: float) -> str:
    """Abstain when declared absolute EV bounds cannot support a stable grade."""
    if not any(result.ev_uncertainty for result in results):
        return ""
    intervals = _ev_intervals(results, chips_per_bb)
    if isinstance(intervals, str):
        return intervals
    best = max(range(len(intervals)), key=lambda index: intervals[index][0])
    _, best_low, best_high = intervals[best]
    for index, (_, low, high) in enumerate(intervals):
        if index != best:
            issue = _comparison_interval_issue(results, best, index, best_low, best_high, low, high)
            if issue:
                return issue
    return ""


def _comparison_interval_issue(
    results: Sequence[StrategyResult], best: int, index: int, best_low: float, best_high: float, low: float, high: float
) -> str:
    if best_low <= high and (results[best].ev_uncertainty or results[index].ev_uncertainty):
        return "uncertain_ev_ordering"
    return _grade_interval_issue(best_low - high, best_high - low)


def _grade_interval_issue(low: float, high: float) -> str:
    if not math.isfinite(low) or not math.isfinite(high):
        return "nonfinite_ev_uncertainty"
    lower = round(max(0.0, low), EV_LOSS_DECIMALS)
    upper = round(max(0.0, high), EV_LOSS_DECIMALS)
    return "uncertain_ev_grade" if any(lower <= limit < upper for limit, _ in DEFAULT_THRESHOLDS) else ""


def distribution_issue(results: Sequence[StrategyResult], legal_actions: Sequence[str] | None = None) -> str:
    """Check a complete frequency vector independently of EV availability."""
    if not results:
        return "no_actions"
    # An aggregate may sum to one even when an underlying source hand was
    # incomplete. Preserve the source's refusal before inspecting the average.
    for result in results:
        if result.source_issue:
            return result.source_issue
    return _action_set_issue(results, legal_actions) or _frequency_issue(results)


def _frequency_issue(results: Sequence[StrategyResult]) -> str:
    """Reject partial distributions and invalid shares without renormalizing them."""
    if any(not math.isfinite(result.frequency) or not 0 <= result.frequency <= 1 for result in results):
        return "invalid_frequency"
    total = math.fsum(result.frequency for result in results)
    if not 1 - DISTRIBUTION_TOLERANCE <= total <= 1 + DISTRIBUTION_TOLERANCE:
        return "incomplete_frequency_distribution"
    return ""


def _action_set_issue(results: Sequence[StrategyResult], legal_actions: Sequence[str] | None) -> str:
    """Check uniqueness and completeness separately from EV validity."""
    actions = [result.action for result in results]
    if len(set(actions)) != len(actions):
        return "duplicate_actions"
    if legal_actions is not None and set(actions) != set(legal_actions):
        return "incomplete_legal_actions"
    return ""


def score_choice(
    results: Sequence[StrategyResult],
    chosen: str,
    chips_per_bb: float,
    *,
    legal_actions: Sequence[str] | None = None,
) -> Score:
    """Price a choice only with a complete, finite, comparable EV vector."""
    issue = strategy_issue(results, legal_actions, chips_per_bb)
    if issue:
        return Score(None, None, None, None, issue)
    actions = [result.action for result in results]
    if chosen not in actions:
        return Score(None, None, None, None, "chosen_action_unavailable")

    scored = [(result.action, result.ev / chips_per_bb) for result in results if result.ev is not None]
    best_action, best_ev = max(scored, key=lambda item: item[1])
    chosen_ev = next(value for action, value in scored if action == chosen)
    loss = round(max(0.0, best_ev - chosen_ev), EV_LOSS_DECIMALS)
    return Score(loss, best_action, chosen_ev, best_ev)
