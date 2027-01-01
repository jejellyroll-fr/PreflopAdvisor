"""Economic grades respect explicitly supplied absolute EV bounds."""

import math
from dataclasses import replace

import pytest

from preflop_advisor.scoring import score_choice, strategy_issue
from preflop_advisor.strategy import StrategyResult
from preflop_advisor.trainer import gradable, grade


def test_rare_action_is_priced_by_ev_not_frequency():
    results = (StrategyResult("Check", 0.95, 4.51), StrategyResult("Bet", 0.05, 4.50))
    assert grade(results, "Bet", 1).label == "Correct"
    assert score_choice(results, "Bet", 1).loss_bb == pytest.approx(0.01)


def test_overlapping_ev_bounds_do_not_produce_a_confident_grade():
    results = (
        StrategyResult("Check", 0.95, 4.51, ev_uncertainty=0.01),
        StrategyResult("Bet", 0.05, 4.50, ev_uncertainty=0.01),
    )
    assert strategy_issue(results, chips_per_bb=1) == "uncertain_ev_ordering"
    assert not gradable(results, 1)
    assert not score_choice(results, "Bet", 1).eligible
    with pytest.raises(ValueError, match="uncertain_ev_ordering"):
        grade(results, "Bet", 1)


def test_uncertainty_crossing_grade_threshold_abstains_in_converted_units():
    results = (StrategyResult("Check", 0.5, 100, ev_uncertainty=1), StrategyResult("Bet", 0.5, 95, ev_uncertainty=1))
    assert strategy_issue(results, chips_per_bb=100) == "uncertain_ev_grade"
    assert strategy_issue(results, chips_per_bb=10) == ""
    assert score_choice(results, "Bet", 10).loss_bb == pytest.approx(0.5)


@pytest.mark.parametrize("bound", [-1.0, math.nan, math.inf])
def test_invalid_bounds_cannot_be_scored(bound):
    results = (replace(StrategyResult("Check", 1, 1), ev_uncertainty=bound),)
    assert strategy_issue(results, chips_per_bb=1) == "invalid_ev_uncertainty"


def test_missing_bounds_are_not_assumed_to_be_zero():
    results = (StrategyResult("Check", 0.5, 2, ev_uncertainty=0.01), StrategyResult("Bet", 0.5, 1))
    assert strategy_issue(results, chips_per_bb=1) == "incomplete_ev_uncertainty"
    complete = (results[0], replace(results[1], ev_uncertainty=0))
    assert strategy_issue(complete) == "ev_uncertainty_unit_unverified"
