"""Reviewed training queues keep the publication that supplied their source decisions."""

from dataclasses import replace

import pytest

from preflop_advisor.hand_review import ReviewedTrainingSource, review
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import provider_for, review_source_identity
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import declaration, publish, setup_source
from .test_hand_review import act, hand_of, matcher_over


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("queue", [True, False])
def test_reviewed_training_keeps_publication_and_rejects_stale_start(
    tmp_path, tree_configs, qtbot, use_database, queue
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = dict(tree_configs) | {"usedatabase": use_database}
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "test"}
    provider = provider_for(tree, configs)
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
    assert reviewed.generation_identity and reviewed.mix
    spot = reviewed.decision.spot(reviewed.match.node)
    provenance = ReviewedTrainingSource((reviewed.decision.source_decision_id,), reviewed.generation_identity)
    panel = TrainerPanel(lambda: tree, configs, configs)
    qtbot.addWidget(panel)

    def start():
        if queue:
            panel.train_spots([spot, spot], source_decision_ids=provenance.source_ids, reviewed_source=provenance)
        else:
            panel.train_spot(spot, source_decision_id=provenance.source_ids[0], reviewed_source=provenance)

    start()
    assert panel.question is not None, panel.spot_label.text()
    assert panel.strategy_revision == reviewed.generation_identity
    old_results = panel.question.results
    (source / "0.rng").write_text("(3K)(4A)\n0.5;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.5;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    panel.next_hand()
    assert panel.question is not None, panel.spot_label.text()
    assert panel.strategy_revision == reviewed.generation_identity
    assert panel.question.results == old_results
    start()
    assert panel.question is None
    assert "publication changed" in panel.spot_label.text()


def test_legacy_review_cannot_silently_switch_to_a_published_generation(tmp_path, tree_configs, qtbot):
    import shutil

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    tree = {"folder": str(source), "plrs": 2, "game": "PLO", "bb": 100}
    panel = TrainerPanel(lambda: tree, tree_configs, tree_configs)
    qtbot.addWidget(panel)
    legacy = provider_for(tree, tree_configs)
    identity = review_source_identity(legacy)
    assert identity
    assert panel.prepare_reviewed_training(ReviewedTrainingSource(("decision",), None, identity))
    publish(source, repository, declaration(source))
    shutil.copytree(repository / "generations", source / "generations")
    shutil.copyfile(repository / "CURRENT", source / "CURRENT")

    panel.next_hand()

    assert panel.question is None
    assert "publication changed" in panel.spot_label.text()
