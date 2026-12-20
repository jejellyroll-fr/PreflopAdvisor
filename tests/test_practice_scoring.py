import pytest

from preflop_advisor.practice_scoring import brier_loss, mix_total_variation


def test_brier_loss_scores_frequency_recall_independently_of_action_choice():
    target = {"Fold": 0.2, "Call": 0.3, "Raise": 0.5}
    estimate = {"Fold": 0.1, "Call": 0.4, "Raise": 0.5}

    assert brier_loss(estimate, target) == pytest.approx(0.02)


@pytest.mark.parametrize(
    ("estimate", "target"),
    [
        ({"Call": 1.0}, {"Call": 0.5, "Raise": 0.5}),
        ({"Call": 0.8, "Raise": 0.3}, {"Call": 0.5, "Raise": 0.5}),
        ({"Call": float("nan"), "Raise": 0.0}, {"Call": 1.0, "Raise": 0.0}),
        ({"Call": 1.0, "Check": 0.0}, {"Call": 0.5, "Raise": 0.5}),
    ],
)
def test_brier_loss_refuses_incomplete_or_invalid_distributions(estimate, target):
    with pytest.raises(ValueError):
        brier_loss(estimate, target)


def test_mix_total_variation_is_unavailable_until_choices_repeat():
    target = {"Call": 0.5, "Raise": 0.5}

    assert mix_total_variation(target, {"Call": 1, "Raise": 0}) is None


def test_mix_total_variation_compares_empirical_choices_to_the_target():
    target = {"Call": 0.5, "Raise": 0.5}

    assert mix_total_variation(target, {"Call": 3, "Raise": 1}) == pytest.approx(0.25)


@pytest.mark.parametrize(
    "played",
    [
        {"Call": 1},
        {"Call": 1, "Raise": -1},
        {"Call": 1.5, "Raise": 1},
    ],
)
def test_mix_total_variation_refuses_unmatched_or_invalid_counts(played):
    with pytest.raises(ValueError):
        mix_total_variation({"Call": 0.5, "Raise": 0.5}, played)
