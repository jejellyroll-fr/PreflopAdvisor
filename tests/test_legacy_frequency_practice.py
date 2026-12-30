"""Ordinary legacy practice must never turn unverified EVs into grades."""

from dataclasses import replace

from preflop_advisor.strategy import StrategyResult
from preflop_advisor.trainer import Spot
from preflop_advisor.trainer_panel import TrainerPanel


def test_legacy_practice_is_ungraded_and_never_recorded(tmp_path, qtbot, tree_configs, output_configs, monkeypatch):
    folder = tmp_path / "legacy"
    folder.mkdir()
    (folder / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    (folder / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")
    tree = {"plrs": 2, "folder": str(folder), "game": "PLO"}
    panel = TrainerPanel(lambda: tree, tree_configs, output_configs)
    qtbot.addWidget(panel)
    panel.refresh_spots()
    panel.spot_choice.setCurrentText("SB first in")
    panel.next_hand()
    question = panel.question
    assert question is not None
    assert "Frequency practice" in panel.spot_label.text()
    assert not panel.gradable(question.results, question.legal_actions)

    def forbidden(*args, **kwargs):
        raise AssertionError("unverified EV must never be graded")

    monkeypatch.setattr("preflop_advisor.trainer_panel.grade", forbidden)
    panel.answer(question.results[0].action)
    assert panel.session.hands == 0
    assert "no EV grade" in panel.verdict_label.text()
    assert not panel.frequency_button.isEnabled()


def test_frequency_fallback_rejects_partial_and_targeted_practice(qtbot, tree_configs, output_configs):
    panel = TrainerPanel(lambda: None, tree_configs, output_configs)
    qtbot.addWidget(panel)
    results = (
        StrategyResult("Fold", 0.25, -100, "source_completion_unverified"),
        StrategyResult("RaisePot", 0.75, 1500, "source_completion_unverified"),
    )
    actions = ("Fold", "RaisePot")
    assert panel.frequency_practice_allowed(results, actions)
    assert not panel.frequency_practice_allowed((replace(results[0], frequency=0.1), results[1]), actions)
    assert not panel.frequency_practice_allowed(results, (*actions, "Call"))
    panel.source = "reviewed"
    assert not panel.frequency_practice_allowed(results, actions)
    panel.source = ""
    panel.pinned_spot = Spot("SB first in", "SB", [])
    assert not panel.frequency_practice_allowed(results, actions)
