"""Trainer handling of pinned publications."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from preflop_advisor import trainer_panel
from preflop_advisor.strategy_generation import GenerationError


def test_draw_records_the_same_pinned_tree_as_the_provider(monkeypatch):
    original = {"folder": "repository"}
    pinned = {"folder": "generation", "strategy_revision": "generation:digest"}
    monkeypatch.setattr(trainer_panel, "pin_monker_tree", lambda tree: (pinned, object()))
    provider = Mock()
    monkeypatch.setattr(trainer_panel, "provider_for", Mock(return_value=provider))
    panel = SimpleNamespace(tree_reader_configs={}, note_simulation=Mock(side_effect=StopIteration))
    with pytest.raises(StopIteration):
        trainer_panel.TrainerPanel.draw(panel, original)
    trainer_panel.provider_for.assert_called_once_with(pinned, {})
    panel.note_simulation.assert_called_once_with(pinned)


def test_answer_pauses_without_scoring_if_the_pin_is_unavailable():
    generation = Mock()
    generation.check_available.side_effect = GenerationError("manifest changed")
    panel = SimpleNamespace(
        question=object(),
        study_progress=object(),
        study_generation=generation,
        pause_study=Mock(),
        clear_answer=Mock(),
        spot_label=Mock(),
        table=Mock(),
    )
    trainer_panel.TrainerPanel.answer(panel, "Call")
    panel.pause_study.assert_called_once_with("manifest changed")
    assert panel.question is None
    panel.clear_answer.assert_called_once()
