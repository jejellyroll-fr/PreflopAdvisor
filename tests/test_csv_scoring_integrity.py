"""CSV hand-class averages must not hide missing source evidence."""

import pytest

from preflop_advisor import trainer_panel
from preflop_advisor.analytics import StrategySurvey
from preflop_advisor.csv_format import parse_frequency
from preflop_advisor.node_explorer import NodeExplorer
from preflop_advisor.sampler import difficulty
from preflop_advisor.scoring import distribution_issue, score_choice
from preflop_advisor.strategy import Node, read_strategy
from preflop_advisor.trainer import Question, Spot, gradable, grade
from preflop_advisor.tree_reader import TreeReader

from .test_csv_strategy import READER, provider_for, tree_of, write_table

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


def test_rejected_only_hand_reports_refusal_without_inventing_rows(tmp_path):
    write_table(tmp_path, rows=[_row(HAND, "call", "100%", "1"), _row(OTHER_COMBO, "fold", "101%", "0")])
    provider = provider_for(tmp_path)
    refused = read_strategy(provider, NODE, OTHER_COMBO)
    assert not refused.results and refused.diagnostic.startswith("csv_source_row_unreadable:")
    absent = read_strategy(provider, NODE, "2c3c4c5c")
    assert not absent.results and absent.diagnostic is None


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


def test_complete_average_cannot_be_used_as_a_frequency_reference_when_source_is_incomplete(tmp_path):
    results, score = _score(
        tmp_path,
        [
            _row(HAND, "call", "100%", "1"),
            _row(HAND, "fold", "0%", "0"),
            _row(OTHER_COMBO, "call", "100%", "1"),
        ],
    )
    assert sum(result.frequency for result in results) == 1
    assert not score.eligible
    reason = distribution_issue(results, ("Call", "Fold"))
    assert reason == "csv_source_hand_incomplete_legal_actions"
    question = Question(Spot("SB", "SB", []), HAND, results, legal_actions=("Call", "Fold"))
    assert trainer_panel.TrainerPanel.target_frequencies(question) is None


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
    assert score.reason == "csv_source_hand_incomplete_frequency_distribution"


def test_small_explicit_percentages_remain_scoreable_when_complete(tmp_path):
    results, score = _score(tmp_path, [_row(HAND, "call", "0.5%", "1"), _row(HAND, "fold", "99.5%", "0")])
    assert score.eligible
    assert {result.action: result.frequency for result in results} == pytest.approx({"Call": 0.005, "Fold": 0.995})


@pytest.mark.parametrize("invalid", [_row(HAND, "fold", "101%", "0"), _row(HAND, "fold", "0%", "inf")])
def test_rejected_csv_row_cannot_make_remaining_action_scoreable(tmp_path, invalid):
    _, score = _score(tmp_path, [_row(HAND, "call", "100%", "1"), invalid])
    assert not score.eligible
    assert score.reason.startswith("csv_source_row_unreadable:")
    reopened = provider_for(tmp_path)
    assert not score_choice(
        reopened.strategy(NODE, HAND), "Call", 100, legal_actions=reopened.legal_actions(NODE)
    ).eligible


def test_rejected_csv_row_does_not_block_an_unrelated_node(tmp_path):
    write_table(
        tmp_path,
        rows=[_row(HAND, "call", "100%", "1"), ("SB:raise 2.5bb", "BB", "AcAdKhKs", "fold", "101%", "0", "1")],
    )
    provider = provider_for(tmp_path)
    results = provider.strategy(NODE, HAND)
    assert score_choice(results, "Call", 100, legal_actions=provider.legal_actions(NODE)).eligible


def test_unidentifiable_rejected_row_blocks_scoring_when_its_node_is_unknown(tmp_path):
    _, score = _score(tmp_path, [_row(HAND, "call", "100%", "1"), ("", "", HAND, "fold", "0%", "0", "1")])
    assert not score.eligible and score.reason.startswith("csv_source_row_unreadable:")


def test_rejected_row_is_scoped_to_its_nonroot_node(tmp_path):
    write_table(
        tmp_path,
        rows=[
            ("SB:raise 2.5bb", "BB", HAND, "call", "100%", "1", "1"),
            ("SB:raise 2.5bb", "BB", HAND, "fold", "101%", "0", "1"),
        ],
    )
    provider = provider_for(tmp_path)
    node = Node("BB", [("SB", "Raise2.5bb")])
    results = provider.strategy(node, HAND)
    assert results and results[0].economic_refusal.startswith("csv_source_row_unreadable:")


@pytest.mark.parametrize("bad", ["missing", "duplicate", "unreadable"])
def test_advisor_hides_refused_csv_distributions(tmp_path, bad):
    rows = [_row(HAND, "call", "60", "1"), _row(HAND, "fold", "40", "0")]
    if bad == "missing":
        rows += [_row(OTHER_COMBO, "call", "100", "1")]
    elif bad == "duplicate":
        rows += [_row(OTHER_COMBO, "call", "60", "1"), _row(OTHER_COMBO, "call", "40", "1")]
    else:
        rows += [_row(OTHER_COMBO, "call", "bad", "1")]
    write_table(tmp_path, rows=rows)
    reader = TreeReader(HAND, "SB", tree_of(tmp_path), READER)
    result = reader.node_results([], "SB")
    assert not result
    assert result.diagnostic and result.diagnostic.startswith("csv_source_")
    grid = reader.get_results()
    assert grid[1][0]["Diagnostic"] == result.diagnostic
    explorer = NodeExplorer(reader.provider)
    view = explorer.describe(NODE, HAND)
    assert not view.gradable
    assert all(action.frequency is None and action.ev_bb is None for action in view.actions)
    assert any(result.diagnostic in note for note in view.notes)
    reading = StrategySurvey(explorer).read(NODE)
    assert not reading.graded and not reading.mix and reading.diagnostic


def test_advisor_keeps_complete_csv_distributions_visible(tmp_path):
    write_table(tmp_path, rows=[_row(HAND, "call", "60", "1"), _row(HAND, "fold", "40", "0")])
    result = TreeReader(HAND, "SB", tree_of(tmp_path), READER).node_results([], "SB")
    assert len(result) == 2
    assert not result.diagnostic


def test_trainer_does_not_deal_a_refused_csv_distribution(tmp_path, qtbot, output_configs, monkeypatch):
    write_table(tmp_path, rows=[_row(HAND, "call", "60", "1"), _row(HAND, "fold", "20", "0")])
    tree = tree_of(tmp_path)
    panel = trainer_panel.TrainerPanel(lambda: tree, READER, output_configs)
    qtbot.addWidget(panel)
    panel.pinned_spot = Spot("SB first in", "SB", [])
    monkeypatch.setattr(trainer_panel, "deal", lambda *_: HAND)
    panel.next_hand()
    assert panel.question is None
    assert panel.session.hands == 0
    assert "csv_source_" in panel.spot_label.text()


def test_reordered_physical_combo_is_not_counted_twice(tmp_path):
    results, score = _score(
        tmp_path,
        [
            _row(HAND, "call", "60", "1"),
            _row(HAND, "fold", "40", "0"),
            _row("3s4hKsAh", "call", "40", "2"),
            _row("3s4hKsAh", "fold", "60", "0"),
        ],
    )
    assert not score.eligible
    assert distribution_issue(results, ("Call", "Fold")) == "csv_source_hand_duplicate_actions"


def test_class_and_physical_rows_cannot_be_averaged_together(tmp_path):
    results, score = _score(
        tmp_path,
        [
            _row(HAND, "call", "60", "1"),
            _row(HAND, "fold", "40", "0"),
            _row("(3K)(4A)", "call", "40", "2"),
            _row("(3K)(4A)", "fold", "60", "0"),
        ],
    )
    assert not score.eligible
    assert distribution_issue(results, ("Call", "Fold")) == "csv_source_hand_mixed_identity"


def test_impossible_physical_combo_is_not_scored(tmp_path):
    write_table(tmp_path, rows=[_row("AhAh4h3s", "call", "60", "1"), _row("AhAh4h3s", "fold", "40", "0")])
    provider = provider_for(tmp_path)
    results = provider.strategy(NODE, "AhAh4h3s")
    score = score_choice(results, "Call", 100, legal_actions=provider.legal_actions(NODE))
    assert results and not score.eligible
    assert score.reason == "csv_source_hand_duplicate_cards"


def test_refusal_identifies_index_node_file_and_actions(tmp_path):
    write_table(tmp_path, rows=[_row(HAND, "call", "100%", "1"), _row(OTHER_COMBO, "fold", "100%", "0")])
    provider = provider_for(tmp_path)
    refusal = read_strategy(provider, NODE, HAND)
    assert not refusal.results
    assert refusal.diagnostic.startswith("csv_source_hand_incomplete_legal_actions")
    assert "index=" in refusal.diagnostic
    assert "node=SB:" in refusal.diagnostic
    assert ".csv" in refusal.diagnostic
    assert "actions=" in refusal.diagnostic and "Fold" in refusal.diagnostic
