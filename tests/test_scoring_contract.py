"""Observable scoring and refusal details used by review and training."""

import pytest

from preflop_advisor.scoring import Score, distribution_issue, score_choice, strategy_issue
from preflop_advisor.strategy import StrategyResult

MIX = (
    StrategyResult("Fold", 0.0, -20.0),
    StrategyResult("Raise", 0.6, 10.0),
    StrategyResult("Call", 0.4, 50.0),
)


def test_score_reports_the_best_ev_and_the_chosen_value():
    # The best action sorts before Raise alphabetically.
    assert score_choice(MIX, "Raise", 10.0) == Score(4.0, "Call", 1.0, 5.0)


@pytest.mark.parametrize(
    "results,chosen,chips,reason",
    [
        ((), "Call", 10.0, "no_actions"),
        (MIX, "Call", 0.0, "invalid_chips_per_bb"),
        (MIX, "Check", 10.0, "chosen_action_unavailable"),
        ((StrategyResult("Call", 1.0),), "Call", 10.0, "incomplete_or_nonfinite_ev"),
    ],
)
def test_unavailable_scores_keep_their_reason(results, chosen, chips, reason):
    assert score_choice(results, chosen, chips) == Score(None, None, None, None, reason)


def test_empty_distribution_has_an_explicit_reason():
    assert distribution_issue(()) == "no_actions"
    assert strategy_issue(()) == "no_actions"
