"""Trainer handling of pinned publications."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from preflop_advisor import trainer_panel
from preflop_advisor.strategy_generation import GenerationError
from preflop_advisor.trainer import Spot

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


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


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("change", ["action", "manifest", "missing", "current"])
def test_real_trainer_rechecks_the_dealt_publication(
    tmp_path, qtbot, tree_configs, output_configs, monkeypatch, database, change
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    configs = dict(tree_configs) | {"usedatabase": database}
    panel = trainer_panel.TrainerPanel(lambda: tree, configs, output_configs)
    qtbot.addWidget(panel)
    panel.pinned_spot = Spot("SB first in", "SB", [])
    monkeypatch.setattr(trainer_panel, "deal", lambda *_: REFERENCE_HAND)
    remember = Mock()
    monkeypatch.setattr(panel, "remember", remember)
    panel.next_hand()
    assert panel.question is not None, panel.spot_label.text()
    assert panel.question_provider is not None
    generation = panel.question_provider.generation
    assert generation is not None
    if change == "current":
        (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
        publish(source, repository, declaration(source))
    elif change == "action":
        (generation.directory / "2.rng").write_text("(3K)(4A)\n0.75;100\n", encoding="utf-8")
    elif change == "missing":
        (generation.directory / "2.rng").unlink()
    else:
        manifest = generation.directory / "generation.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["annotation"] = "changed without changing the generation label"
        manifest.write_text(json.dumps(data), encoding="utf-8")
    panel.answer("Fold")
    if change == "current":
        assert panel.session.hands == 1
        remember.assert_called_once()
    else:
        assert panel.session.hands == 0
        remember.assert_not_called()
        assert panel.question is None
        assert panel.question_provider is None
        assert "unavailable" in panel.spot_label.text().lower()
