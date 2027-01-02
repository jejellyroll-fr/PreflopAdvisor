"""Observed-error practice stays within verified generations and separates attempts."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from preflop_advisor.history import HistoryFilter, TrainingAnswer, TrainingHistory
from preflop_advisor.observed_practice import error_kind, observed_nodes
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.scoring import SCORING_VERSION
from preflop_advisor.strategy import StrategyResult, provider_for
from preflop_advisor.strategy_generation import (
    pin_current_generation,
    pin_monker_tree,
    verified_publication_identity,
    verify_generation,
)
from preflop_advisor.trainer import Spot, grade
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import setup_source
from .reference_publication_fixture import publish_reference_fixture


@pytest.mark.parametrize(
    ("chosen", "best", "expected"),
    [
        ("Fold", "RaisePot", "passive"),
        ("RaisePot", "Call", "aggressive"),
        ("Raise75", "Raise100", "sizing"),
        ("Call", "Call", None),
        ("mystery", "Raise", None),
    ],
)
def test_error_categories(chosen, best, expected):
    assert error_kind(chosen, best) == expected


def answer(**changes):
    base = TrainingAnswer(
        hero="SB",
        line=[],
        hand="AhKs4h3s",
        chosen="Fold",
        best="RaisePot",
        ev_loss=0.3,
        verdict="Mistake",
        simulation="table",
        simulation_id="table",
        game="PLO",
        stack_bb=100,
        table_size=2,
        ante_bb=0,
        strategy_revision="generation-a",
        economic_context_id="context-a",
        identity_status="verified",
    )
    return replace(base, **changes)


def scope(**changes):
    base = HistoryFilter(
        simulation_id="table",
        game="PLO",
        stack_bb=100,
        table_size=2,
        ante_bb=0,
        grading_version=SCORING_VERSION,
        strategy_revision="generation-a",
        economic_context_id="context-a",
        identity_status="verified",
    )
    return replace(base, **changes)


def test_scopes_errors_and_preserves_first_attempt_order(tmp_path):
    with TrainingHistory(str(tmp_path / "history.db")) as history:
        history.record(answer(chosen="RaisePot", best="RaisePot", ev_loss=0, verdict="Correct"))
        history.record(answer())
        history.record(answer(hand="AcQd4c3d", chosen="Raise75", best="Raise100"))
        history.record(answer(hand="AsQh5s4h", chosen="RaisePot", best="Call"))
        history.record(answer(strategy_revision="generation-b"))
        history.record(answer(economic_context_id="context-b"))
        history.record(answer(identity_status="unverified"))
        history.record(answer(simulation_id="other"))
        assert not observed_nodes(history, scope(identity_status="unverified"), "all", "all")
        assert not observed_nodes(history, scope(strategy_revision=None), "all", "all")
        passive = observed_nodes(history, scope(), "passive", "repeat")
        assert list(passive) == ["SB:"]
        assert passive["SB:"].first_errors == 0
        assert passive["SB:"].repeat_errors == 1
        assert passive["SB:"].total_loss == pytest.approx(0.3)
        assert not observed_nodes(history, scope(), "passive", "first")
        assert observed_nodes(history, scope(), "sizing", "all")["SB:"].first_errors == 1
        assert observed_nodes(history, scope(), "aggressive", "all")["SB:"].first_errors == 1


def test_moving_the_same_generation_does_not_reset_attempts(tmp_path):
    with TrainingHistory(str(tmp_path / "history.db")) as history:
        history.record(answer(chosen="RaisePot", best="RaisePot", ev_loss=0, verdict="Correct"))
        history.record(answer(simulation="/new/location"))
        assert not observed_nodes(history, scope(), "passive", "first")
        evidence = observed_nodes(history, scope(), "passive", "repeat")
        assert evidence["SB:"].repeat_errors == 1
        summary = history.attempt_summary(scope())
        assert summary.first_answers == 1
        assert summary.repeat_answers == 1


def test_correct_low_loss_is_not_an_observed_error_but_counts_as_an_attempt(tmp_path):
    verdict = grade((StrategyResult("Check", 0.95, 4.51), StrategyResult("Bet", 0.05, 4.50)), "Bet", 1)
    assert verdict.label == "Correct"
    assert verdict.loss == pytest.approx(0.01)
    with TrainingHistory(str(tmp_path / "history.db")) as history:
        history.record(answer(chosen=verdict.chosen, best=verdict.best, ev_loss=verdict.loss, verdict=verdict.label))
        assert not observed_nodes(history, scope(), "all", "all")
        history.record(answer())
        assert not observed_nodes(history, scope(), "all", "first")
        assert observed_nodes(history, scope(), "passive", "repeat")["SB:"].repeat_errors == 1


def test_trainer_history_identity_requires_an_available_matching_publication(
    tmp_path, tree_configs, output_configs, qtbot
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_reference_fixture(source, repository)
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    pinned, generation = pin_monker_tree(tree)
    assert generation is not None
    panel = TrainerPanel(lambda: tree, tree_configs, output_configs)
    qtbot.addWidget(panel)
    panel.note_simulation(pinned)
    assert panel.identity_status == "verified"
    for spoof in (
        tree
        | {
            "strategy_revision": generation.identity,
            "economic_context_id": generation.context_id,
            "identity_status": "verified",
        },
        pinned | {"economic_context_id": "different", "identity_status": "verified"},
    ):
        assert not verified_publication_identity(spoof)
        panel.note_simulation(spoof)
        assert panel.identity_status == "unverified"
    manifest = generation.directory / "generation.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    assert not verified_publication_identity(pinned)


@pytest.mark.parametrize("database", ["yes", "no"])
def test_trainer_samples_only_matching_verified_nodes(
    tmp_path, tree_configs, output_configs, qtbot, monkeypatch, database
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_reference_fixture(source, repository)
    generation = pin_current_generation(repository)
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    preview = published_explorer(generation, verify_generation(generation.directory), tree_configs)
    configs = dict(preview.configs) | {"usedatabase": database}
    with TrainingHistory(str(tmp_path / "history.db")) as history:
        panel = TrainerPanel(lambda: tree, configs, output_configs, history)
        qtbot.addWidget(panel)
        pinned = preview.tree | {"table_key": "table"}
        panel.note_simulation(pinned)
        assert panel.identity_status == "verified"
        panel.game, panel.stack, panel.seats, panel.ante = "PLO", 100, ["SB", "BB"], 0
        history.record(answer(strategy_revision=generation.identity, economic_context_id=generation.context_id))
        panel.sampling_choice.setCurrentIndex(panel.sampling_choice.findData("observed-errors"))
        provider = provider_for(pinned, configs)
        spots = [Spot("SB", "SB", []), Spot("BB", "BB", [])]
        monkeypatch.setattr(panel, "chosen_spots", lambda _seats: list(spots))
        question = panel.draw(pinned)
        assert question is not None
        assert question.spot.hero == "SB"
        assert "1 first" in panel.selection_reason
        assert panel.exercise_mode == "observed-error-practice"
        with monkeypatch.context() as patch:
            patch.setattr(panel, "candidate", lambda *_: None)
            assert panel.draw_observed_error(provider, spots, 4) is None
            assert "matching nodes" in panel.nothing_to_ask()
            assert "hand filter or no matching hands" in panel.nothing_to_ask()
        assert panel.draw_observed_error(provider, [spots[1]], 4) is None
        assert "selected seats" in panel.nothing_to_ask()
        panel.error_filter.setCurrentIndex(panel.error_filter.findData("aggressive"))
        assert panel.draw_observed_error(provider, spots, 4) is None
        assert "No scored errors" in panel.nothing_to_ask()
        panel.error_filter.setCurrentIndex(panel.error_filter.findData("passive"))
        panel.attempt_filter.setCurrentIndex(panel.attempt_filter.findData("repeat"))
        assert panel.draw_observed_error(provider, spots, 4) is None
        with monkeypatch.context() as patch:
            patch.setattr(provider, "generation", None)
            assert panel.draw_observed_error(provider, spots, 4) is None
            assert "verified" in panel.nothing_to_ask()
        panel.note_simulation(tree)
        assert panel.identity_status == "unverified"
        assert panel.draw_observed_error(provider, spots, 4) is None


def test_observed_candidate_searches_past_frequency_only_hands(tree_configs, output_configs, qtbot, monkeypatch):
    from preflop_advisor import trainer_panel

    panel = TrainerPanel(dict, tree_configs, output_configs)
    qtbot.addWidget(panel)
    hands = ("AsKhQdJc", "AhKdQsJc")
    incomplete = (StrategyResult("Fold", 0.5), StrategyResult("Call", 0.5))
    complete = (StrategyResult("Fold", 0.5, 0), StrategyResult("Call", 0.5, 100))
    provider = SimpleNamespace(
        resolve=lambda _: object(),
        has_node=lambda _: True,
        legal_actions=lambda _: ("Fold", "Call"),
        hands_at=lambda _: list(hands),
        strategy=lambda _, hand: incomplete if hand == hands[0] else complete,
    )
    monkeypatch.setattr(trainer_panel, "deal", lambda *_: hands[0])
    monkeypatch.setattr(trainer_panel, "hand_for_key", lambda key, _: key)
    monkeypatch.setattr(panel, "asks", lambda *_: True)
    monkeypatch.setattr(panel, "gradable", lambda results, _: results[0].ev is not None)
    monkeypatch.setattr(type(panel.filter), "allows_hand", lambda *_: True)
    monkeypatch.setattr(panel, "question_for", lambda _, spot, hand, results, actions: SimpleNamespace(hand=hand))
    rejections = set()
    question = panel.candidate(provider, Spot("SB", "SB", []), 4, rejections, True)
    assert question.hand == hands[1]
    assert rejections == {"economic grading unavailable"}


def test_candidate_rejections_distinguish_integrity_and_filters(tree_configs, output_configs, qtbot, monkeypatch):
    panel = TrainerPanel(dict, tree_configs, output_configs)
    qtbot.addWidget(panel)
    monkeypatch.setattr(type(panel.filter), "allows_hand", lambda *_: True)
    monkeypatch.setattr(panel, "gradable", lambda *_: True)
    reasons = set()
    panel.note_candidate_rejection(reasons, "AsKhQdJc", (), (), "incomplete_frequency_distribution")
    panel.note_candidate_rejection(reasons, "AsKhQdJc", (), (), None)
    panel.note_candidate_rejection(reasons, "AsKhQdJc", (StrategyResult("Fold", 1, 0),), ("Fold",), None)
    assert reasons == {"strategy unavailable", "no strategy rows", "strategy filter"}
