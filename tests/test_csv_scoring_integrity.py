"""CSV hand-class averages must not hide missing source evidence."""

import pytest

from preflop_advisor.csv_format import parse_frequency
from preflop_advisor.sampler import difficulty
from preflop_advisor.scoring import score_choice
from preflop_advisor.strategy import Node
from preflop_advisor.trainer import gradable, grade

from .test_csv_strategy import provider_for, write_table

NODE = Node("SB", [])
HAND = "AhKs4h3s"
OTHER_COMBO = "3hKh4sAs"


def _row(hand, action, frequency, ev):
    return ("", "SB", hand, action, frequency, ev, "1")


def _score(folder, rows):
    write_table(folder, rows=rows)
    provider = provider_for(folder)
    results = provider.strategy(NODE, HAND)
    return results, score_choice(results, "Call", 100, legal_actions=provider.legal_actions(NODE))


def test_missing_ev_in_one_combo_is_not_averaged_away(tmp_path):
    results, score = _score(
        tmp_path,
        [
            _row(HAND, "call", "60", "1"),
            _row(HAND, "fold", "40", "0"),
            _row(OTHER_COMBO, "call", "40", ""),
            _row(OTHER_COMBO, "fold", "60", "0"),
        ],
    )
    assert next(r for r in results if r.action == "Call").ev is None
    assert not score.eligible and score.reason == "incomplete_or_nonfinite_ev"


@pytest.mark.parametrize(
    "rows",
    [
        [
            _row(HAND, "call", "100", "1"),
            _row(OTHER_COMBO, "call", "0", "1"),
            _row(OTHER_COMBO, "fold", "50", "0"),
        ],
        [
            _row(HAND, "call", "60", "1"),
            _row(HAND, "call", "60", "1"),
            _row(HAND, "fold", "40", "0"),
        ],
    ],
)
def test_missing_or_duplicate_source_actions_cannot_be_graded(tmp_path, rows):
    results, score = _score(tmp_path, rows)
    assert not score.eligible
    assert score.reason.startswith("csv_source_hand_")
    assert not gradable(results, 100, ("Call", "Fold"))
    assert difficulty(results, 100, legal_actions=("Call", "Fold")).gap is None
    with pytest.raises(ValueError, match="csv_source_hand_"):
        grade(results, "Call", 100, legal_actions=("Call", "Fold"))


def test_complete_source_combos_remain_scoreable(tmp_path):
    _, score = _score(
        tmp_path,
        [
            _row(HAND, "call", "60", "1"),
            _row(HAND, "fold", "40", "0"),
            _row(OTHER_COMBO, "call", "40", "2"),
            _row(OTHER_COMBO, "fold", "60", "0"),
        ],
    )
    assert score.eligible and score.chosen_ev_bb == pytest.approx(1.5)


@pytest.mark.parametrize(("value", "expected"), [("0%", 0), ("0.5%", 0.005), ("1%", 0.01), ("100%", 1)])
def test_explicit_percentage_frequencies_use_percent_units(value, expected):
    assert parse_frequency(value) == pytest.approx(expected)


@pytest.mark.parametrize("value", ["101%", "1%%", "-1%"])
def test_invalid_percentage_frequencies_are_refused(value):
    with pytest.raises(ValueError):
        parse_frequency(value)


def test_one_percent_is_not_a_complete_single_action_distribution(tmp_path):
    _, score = _score(tmp_path, [_row(HAND, "call", "1%", "1")])
    assert not score.eligible
    assert score.reason == "incomplete_frequency_distribution"


def test_small_explicit_percentages_remain_scoreable_when_complete(tmp_path):
    results, score = _score(tmp_path, [_row(HAND, "call", "0.5%", "1"), _row(HAND, "fold", "99.5%", "0")])
    assert score.eligible
    assert {result.action: result.frequency for result in results} == pytest.approx({"Call": 0.005, "Fold": 0.995})
