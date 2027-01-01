"""Reviewed native saves must retain the exact bytes used for review."""

from dataclasses import replace

import pytest

from preflop_advisor import mkr_provider
from preflop_advisor.hand_review import ReviewedTrainingSource
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.trainer_panel import TrainerPanel

from .test_mkr_format import SEATS, java_long, saved_run, write_mkr


@pytest.mark.parametrize("kind", ["mkr", ""])
def test_reviewed_save_refuses_replaced_or_unrecorded_source(tmp_path, qtbot, kind):
    path = tmp_path / "save.mkr"
    write_mkr(path, saved_run())
    tree = {"kind": kind, "folder": str(path)}
    provider = provider_for(tree, SEATS)
    source = ReviewedTrainingSource(("decision",), None, provider.review_identity)
    panel = TrainerPanel(lambda: tree, SEATS, SEATS)
    qtbot.addWidget(panel)
    try:
        assert panel.prepare_reviewed_training(source)
        panel.note_provider_identity(provider)
        assert panel.strategy_revision == source.legacy_source_identity
        assert panel.identity_status == "unverified"
        assert not panel.prepare_reviewed_training(replace(source, legacy_source_identity=None))
        write_mkr(path, saved_run(iterations=java_long(2_000_000)))
        assert not panel.prepare_reviewed_training(source)
        assert "source changed" in panel.spot_label.text()
    finally:
        panel.close()


def test_identity_describes_the_snapshot_actually_parsed(tmp_path, monkeypatch):
    path = tmp_path / "save.mkr"
    write_mkr(path, saved_run())
    original = provider_for({"folder": str(path)}, SEATS)
    read_structure = mkr_provider.read_structure

    def replace_source_before_read(snapshot):
        write_mkr(path, saved_run(iterations=java_long(2_000_000)))
        return read_structure(snapshot)

    monkeypatch.setattr(mkr_provider, "read_structure", replace_source_before_read)
    during_replacement = provider_for({"folder": str(path)}, SEATS)
    monkeypatch.setattr(mkr_provider, "read_structure", read_structure)
    current = provider_for({"folder": str(path)}, SEATS)
    assert during_replacement.review_identity == original.review_identity
    assert current.review_identity != original.review_identity
    node = node_for("SB", ())
    assert during_replacement.strategy(node, "AsAd") == original.strategy(node, "AsAd")


def test_identity_includes_interpretation_and_location(tmp_path):
    path = tmp_path / "save.mkr"
    other = tmp_path / "other.mkr"
    write_mkr(path, saved_run())
    other.write_bytes(path.read_bytes())
    original = provider_for({"folder": str(path)}, SEATS).review_identity
    assert provider_for({"folder": str(other)}, SEATS).review_identity != original
    assert provider_for({"folder": str(path), "ante": 0.1}, SEATS).review_identity != original


def test_review_carries_the_native_source_identity(tmp_path):
    from preflop_advisor.hand_review import review

    from .test_hand_review import act, hand_of, matcher_over

    path = tmp_path / "save.mkr"
    write_mkr(path, saved_run())
    provider = provider_for({"folder": str(path)}, SEATS)
    hand = hand_of(
        replace(act("SB", "Fold"), to_call_bb=0.5),
        cards="AsAd",
        game="NL",
        game_stated=True,
        seats=("SB", "BB"),
        stack_bb=5.0,
        ante_bb=0.0,
        ante_stated=True,
        rake_percent=1.0,
        rake_cap=30.0,
        rake_cap_unit="bb",
    )
    reviewed = review(hand.decisions(), matcher_over(provider))[0]
    assert reviewed.legacy_source_identity == provider.review_identity, reviewed.match


def test_reviewed_queue_keeps_the_loaded_native_snapshot(tmp_path, qtbot, monkeypatch):
    from preflop_advisor import trainer_panel

    path = tmp_path / "save.mkr"
    write_mkr(path, saved_run())
    tree = {"kind": "mkr", "folder": str(path)}
    provider = provider_for(tree, SEATS)
    source = ReviewedTrainingSource(("decision",), None, provider.review_identity)
    panel = TrainerPanel(lambda: tree, SEATS, SEATS)
    qtbot.addWidget(panel)
    try:
        assert panel.prepare_reviewed_training(source)
        pinned = panel.reviewed_legacy_provider
        assert pinned is not None
        write_mkr(path, saved_run(iterations=java_long(2_000_000)))

        def unexpected_reopen(*args, **kwargs):
            raise AssertionError("The queue should retain the parsed snapshot")

        monkeypatch.setattr(trainer_panel, "provider_for", unexpected_reopen)
        panel.draw(dict(tree))
        assert panel.reviewed_legacy_provider is pinned
        panel.clear_reviewed_training()
        assert panel.reviewed_legacy_provider is None
    finally:
        panel.close()
