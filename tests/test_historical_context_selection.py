"""Historical performance must keep strategy and economic identities separate."""

from dataclasses import replace

from preflop_advisor.analytics_panel import AnalyticsPanel
from preflop_advisor.history import HistoryFilter, TrainingAnswer, TrainingHistory

from .conftest import REFERENCE_HAND


def test_historical_simulation_selects_one_verified_context(tmp_path, qtbot):
    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    base = TrainingAnswer(
        hero="SB",
        line=[],
        hand=REFERENCE_HAND,
        chosen="Call",
        best="Raise75",
        ev_loss=0.1,
        verdict="Mistake",
        simulation="old",
        strategy_revision="revision-a",
        economic_context_id="context-a",
        identity_status="verified",
        answered_at="2026-01-01",
    )
    try:
        history.record(base)
        history.record(replace(base, strategy_revision="revision-b", ev_loss=2.0, answered_at="2026-01-02"))
        history.record(replace(base, economic_context_id="context-c", ev_loss=3.0, answered_at="2026-01-03"))
        history.record(replace(base, strategy_revision="", economic_context_id="", ev_loss=9.0))
        history.record(replace(base, identity_status="unverified", ev_loss=10.0))
        assert history.verified_contexts("old") == [
            ("revision-a", "context-c"),
            ("revision-b", "context-a"),
            ("revision-a", "context-a"),
        ]
        panel = AnalyticsPanel(lambda: {"folder": "current"}, {}, history)
        qtbot.addWidget(panel)
        panel.refresh_performance()
        panel.simulation_choice.setCurrentIndex(panel.simulation_choice.findData("old"))
        assert panel.training_record.snapshot.hands == 1
        assert panel.performance_filters().economic_context_id == "context-c"
        panel.historical_context_choice.setCurrentIndex(1)
        assert panel.performance_filters().strategy_revision == "revision-b"
        assert panel.training_record.snapshot.ev_loss == 2.0
        panel.refresh_performance()
        assert panel.historical_context_choice.currentIndex() == 1
        panel.include_unverified.setChecked(True)
        assert panel.training_record.snapshot.hands == 5
        panel.include_unverified.setChecked(False)
        assert panel.training_record.snapshot.hands == 1
        assert history.snapshot(HistoryFilter(simulation="old", require_complete_identity=True)).hands == 4
        history.record(replace(base, simulation="legacy", identity_status="unverified"))
        panel.refresh_performance()
        panel.simulation_choice.setCurrentIndex(panel.simulation_choice.findData("legacy"))
        assert panel.historical_context_choice.count() == 0
        assert panel.training_record.snapshot.hands == 0
        panel.include_unverified.setChecked(True)
        assert panel.training_record.snapshot.hands == 1
    finally:
        history.close()
