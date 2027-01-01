"""Synthetic three-spot pilot from FPDB selection through replay and retraining."""

from dataclasses import replace

from preflop_advisor.hand_review import RealAction, ReviewedTrainingSource, review
from preflop_advisor.history import TrainingHistory
from preflop_advisor.strategy_generation import _context_id, publish_generation
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import PROVENANCE, declaration
from .test_fpdb_three_spot_reference import build_three_spot_reference


def test_three_spot_pilot_replays_and_records_scoped_history(tmp_path, tree_configs, qtbot, monkeypatch):
    _, _, response, generation, report, provider, matcher = build_three_spot_reference(tmp_path, priced=True)
    assert response["counts"]["frequency_eligible"] == 3
    assert report.priced == report.matched == report.exported_decisions == 3
    assert {outcome.spot: (outcome.exported, outcome.matched, outcome.priced) for outcome in report.by_spot} == {
        "bu_unopened": (1, 1, 1),
        "bu_facing_limpers": (1, 1, 1),
        "bb_vs_bu_open": (1, 1, 1),
    }
    tree = {"folder": str(tmp_path / "published"), "plrs": 6, "game": "PLO", "bb": 100}
    monkeypatch.setattr("preflop_advisor.trainer_panel.provider_for", lambda *_: provider)
    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    panel = TrainerPanel(lambda: tree, tree_configs, tree_configs, history)
    qtbot.addWidget(panel)
    try:
        for entry in report.decisions:
            assert entry.generation_identity == generation
            assert entry.match.status == "exact" and entry.ev_loss_bb is not None
            # Future actions cannot change the earlier decision or its price.
            hand = entry.decision.hand
            prefix = hand.actions[: entry.decision.index + 1]
            changed = replace(hand, actions=prefix + (RealAction("SB", "Raise", to_bb=99),))
            earlier = next(d for d in changed.decisions() if d.index == entry.decision.index)
            repeated = review([earlier], matcher)[0]
            assert (repeated.match, repeated.mix, repeated.ev_loss_bb) == (entry.match, entry.mix, entry.ev_loss_bb)
            assert panel.replay_decision(entry), panel.spot_label.text()
            question = panel.question
            assert question is not None and question.table is not None
            assert question.hand.replace(" ", "") == entry.decision.hand.hero_cards.replace(" ", "")
            assert question.node == entry.match.node
            assert question.table.pot == entry.decision.pot_bb
            panel.answer(question.actions()[0])
            source_id = entry.decision.source_decision_id
            spot = entry.decision.spot(entry.match.node)
            panel.train_spot(
                spot, source_decision_id=source_id, reviewed_source=ReviewedTrainingSource((source_id,), generation)
            )
            assert panel.question is not None, panel.spot_label.text()
            assert panel.question.node == entry.match.node
            assert panel.question.hand.replace(" ", "") != entry.decision.hand.hero_cards.replace(" ", "")
            panel.answer(panel.question.actions()[0])
        history.close()
        history.open()
        answers = history.answers()
        assert len(answers) == 6
        assert {a.exercise_mode for a in answers} == {"exact-replay", "source-retraining"}
        assert {a.strategy_revision for a in answers} == {generation}
        assert {a.source_decision_id for a in answers} == {e.decision.source_decision_id for e in report.decisions}
        # A new publication cannot be substituted for an earlier replay.
        source = tmp_path / "source"
        (source / "0.rng").write_text("(3K)(4A)\n0.5;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.5;1500\n", encoding="utf-8")
        context = provider.generation.declared_context
        completion = declaration(source) | {"context_id": _context_id(context)}
        publish_generation(
            source, tmp_path / "published", context=context, provenance=PROVENANCE, completion=completion
        )
        assert not panel.replay_decision(report.decisions[0])
        assert "publication changed" in panel.spot_label.text()
        panel.tree_source = lambda: None
        assert not panel.replay_decision(report.decisions[0])
        assert "no compatible simulation" in panel.spot_label.text()
    finally:
        history.close()
