"""Reviewed CSV exercises must keep the source used for the review."""

from dataclasses import replace

from preflop_advisor.hand_review import ReviewedTrainingSource, review
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.trainer_panel import TrainerPanel

from .test_csv_strategy import tree_of, write_table
from .test_hand_review import act, hand_of, matcher_over


def test_csv_review_and_training_refuse_changed_source(tmp_path, tree_configs, qtbot):
    rows = [
        ("", "SB", "AhKs4h3s", "call", "60", "1.2", "1.5"),
        ("", "SB", "AhKs4h3s", "fold", "40", "0.5", "1.5"),
        ("SB:call", "BB", "AhKs4h3s", "check", "100", "0.5", "2"),
    ]
    write_table(tmp_path, rows=rows)
    tree = tree_of(tmp_path)
    provider = provider_for(tree, tree_configs)
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, context="cash", rake=Rake(5, 3, "bb", "test")))
    hand = hand_of(
        replace(act("SB", "Fold"), to_call_bb=0.5),
        seats=("SB", "BB"),
        rake_percent=5,
        rake_cap=3,
        rake_cap_unit="bb",
        rake_profile="test",
    )
    reviewed = review(hand.decisions(), matcher)[0]
    assert reviewed.legacy_source_identity and reviewed.mix, reviewed.match
    source = ReviewedTrainingSource(
        (reviewed.decision.source_decision_id,), reviewed.generation_identity, reviewed.legacy_source_identity
    )
    panel = TrainerPanel(lambda: tree, tree_configs, tree_configs)
    qtbot.addWidget(panel)
    try:
        assert panel.prepare_reviewed_training(source)
        assert panel.replay_decision(reviewed), panel.spot_label.text()
        assert panel.strategy_revision == reviewed.legacy_source_identity
        assert panel.identity_status == "unverified"
        assert panel.prepare_reviewed_training(source)
        write_table(tmp_path, rows=[rows[0][:4] + ("50",) + rows[0][5:], rows[1][:4] + ("50",) + rows[1][5:], rows[2]])
        pinned = panel.reviewed_legacy_provider
        assert pinned is not None
        node = node_for("SB", ())
        original_strategy = pinned.strategy(node, "AhKs4h3s")
        # A separate reader may rebuild the shared index after the source changes.
        current = provider_for(tree, tree_configs)
        assert current.review_identity != pinned.review_identity
        assert pinned.strategy(node, "AhKs4h3s") == original_strategy
        assert current.strategy(node, "AhKs4h3s") != original_strategy
        panel.next_hand()
        assert panel.reviewed_legacy_provider is pinned
        assert panel.strategy_revision == source.legacy_source_identity
        assert not panel.prepare_reviewed_training(source)
        assert not panel.replay_decision(reviewed)
        assert "source changed" in panel.spot_label.text()
        assert not panel.prepare_reviewed_training(replace(source, legacy_source_identity=None))
    finally:
        panel.close()
