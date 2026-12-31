import math

import pytest

from preflop_advisor.scoring import score_choice, strategy_issue
from preflop_advisor.strategy import StrategyResult


@pytest.mark.parametrize(
    "values,scale,reason",
    [
        ((1e308, 0.0), 1e-308, "nonfinite_normalized_ev"),
        ((-1e308, 0.0), 1e-308, "nonfinite_normalized_ev"),
        ((1e308, -1e308), 1.0, "nonfinite_ev_loss"),
    ],
)
def test_finite_inputs_cannot_produce_nonfinite_economic_scores(values, scale, reason):
    results = tuple(StrategyResult(action, 0.5, value) for action, value in zip(("Call", "Fold"), values, strict=True))

    assert strategy_issue(results, chips_per_bb=scale) == reason
    for action in ("Call", "Fold"):
        score = score_choice(results, action, scale)
        assert not score.eligible
        assert score.reason == reason
        assert score.loss_bb is None


def test_large_representable_economic_scores_remain_available():
    results = (StrategyResult("Call", 0.5, 1e300), StrategyResult("Fold", 0.5, -1e300))

    score = score_choice(results, "Fold", 2.0)

    assert score.eligible
    assert score.loss_bb == 1e300
    assert math.isfinite(score.loss_bb)
