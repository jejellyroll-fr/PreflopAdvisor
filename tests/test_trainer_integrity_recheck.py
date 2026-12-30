"""A displayed Trainer question must still be valid when answered."""

import pytest

from preflop_advisor.strategy_generation import current_generation
from preflop_advisor.trainer import Spot
from preflop_advisor.trainer_panel import TrainerPanel

from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("damage", ["action", "manifest", "none"])
def test_trainer_rechecks_the_pinned_question_before_recording(
    tmp_path, qtbot, tree_configs, output_configs, monkeypatch, database, damage
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO"}
    configs = dict(tree_configs) | {"usedatabase": database}
    panel = TrainerPanel(lambda: tree, configs, output_configs)
    qtbot.addWidget(panel)
    panel.pinned_spot = Spot("SB first in", "SB", [])
    panel.next_hand()
    question = panel.question
    assert question is not None
    assert panel.gradable(question.results, question.legal_actions)

    generation = current_generation(repository)
    if damage == "action":
        (generation / "2.rng").write_text("(3K)(4A)\n0.75;100\n", encoding="utf-8")
    elif damage == "manifest":
        (generation / "generation.json").write_text("changed", encoding="utf-8")
    if damage != "none":

        def forbidden(*args, **kwargs):
            raise AssertionError("an invalid publication must not be graded")

        monkeypatch.setattr("preflop_advisor.trainer_panel.grade", forbidden)
    panel.answer(question.results[0].action)
    if damage == "none":
        assert panel.session.hands == 1
    else:
        assert panel.session.hands == 0
        assert panel.question is None
        assert "unavailable" in panel.spot_label.text().lower()
