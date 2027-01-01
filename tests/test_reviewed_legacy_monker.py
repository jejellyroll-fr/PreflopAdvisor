"""Reviewed legacy folders retain their identity without claiming certification."""

from dataclasses import replace

import pytest

from preflop_advisor.hand_review import ReviewedTrainingSource, review
from preflop_advisor.scoring import strategy_issue
from preflop_advisor.strategy import node_for, provider_for, review_source_identity
from preflop_advisor.strategy_generation import GenerationError
from preflop_advisor.trainer_panel import TrainerPanel

from .conftest import REFERENCE_HAND
from .publication_fixtures import setup_source
from .test_hand_review import act, hand_of, matcher_over


@pytest.mark.parametrize("database", ["yes", "no"])
def test_legacy_review_detects_source_changes_and_refuses_resume(tmp_path, tree_configs, qtbot, database):
    source = setup_source(tmp_path)
    configs = dict(tree_configs) | {"usedatabase": database}
    tree = {"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100}
    provider = provider_for(tree, configs)
    identity = review_source_identity(provider)
    assert identity and identity.startswith("legacy-monker:")
    node = node_for("SB", ())
    assert strategy_issue(provider.strategy(node, REFERENCE_HAND)) == "source_completion_unverified"

    panel = TrainerPanel(lambda: tree, configs, configs)
    qtbot.addWidget(panel)
    try:
        provenance = ReviewedTrainingSource(("decision",), None, identity)
        assert panel.prepare_reviewed_training(provenance), panel.spot_label.text()
        (source / "0.rng").write_text("(3K)(4A)\n0.50;-100\n", encoding="utf-8")
        with pytest.raises(GenerationError, match="Monker folder changed"):
            provider.strategy(node, REFERENCE_HAND)
        panel.next_hand()
        assert panel.question is None
        assert "Monker folder changed" in panel.spot_label.text()
        assert not panel.prepare_reviewed_training(provenance)
        assert "source changed" in panel.spot_label.text()
        assert not panel.prepare_reviewed_training(replace(provenance, legacy_source_identity=None))
    finally:
        panel.close()


def test_review_does_not_mix_legacy_folder_versions(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    tree = {"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100}
    provider = provider_for(tree, tree_configs)
    matcher = matcher_over(provider)
    first = hand_of(act("SB", "Fold")).decisions()[0]
    second = hand_of(act("SB", "Fold"), hand_id="h2").decisions()[0]

    def changing_batch():
        yield first
        (source / "0.rng").write_text("(3K)(4A)\n0.50;-100\n", encoding="utf-8")
        yield second

    with pytest.raises(GenerationError, match="Monker folder changed"):
        review(changing_batch(), matcher)


def test_ordinary_legacy_provider_remains_live_until_pinned(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    provider = provider_for({"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100}, tree_configs)
    assert provider.review_identity is None
    (source / "0.rng").write_text("(3K)(4A)\n0.50;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.50;1500\n", encoding="utf-8")
    with pytest.raises(GenerationError, match="changed before review"):
        review_source_identity(provider)
    assert provider.strategy(node_for("SB", ()), REFERENCE_HAND)


def test_identity_is_independent_of_cache_mode_but_includes_interpretation(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    tree = {"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100}
    configs = dict(tree_configs)
    identities = [review_source_identity(provider_for(tree, configs | {"usedatabase": mode})) for mode in ("yes", "no")]
    assert identities[0] == identities[1]
    changed = review_source_identity(provider_for(tree, configs | {"raisepot.blinds": "3"}))
    assert changed != identities[0]
