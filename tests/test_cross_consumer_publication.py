"""One publication remains identifiable across catalogue, export and practice."""

from dataclasses import replace

import pytest

from preflop_advisor.hand_review import ReviewedTrainingSource, review
from preflop_advisor.reference_export import reference_snapshot
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import provider_for
from preflop_advisor.strategy_generation import pin_current_generation, publish_generation
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import PROVENANCE, declaration
from .reference_publication_fixture import publish_reference_fixture
from .test_hand_review import act, hand_of, matcher_over


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_catalog_export_and_practice_do_not_switch_publication(tmp_path, tree_configs, qtbot, use_database):
    source = tmp_path / "source"
    source.mkdir()
    repository = tmp_path / "repository"
    publish_reference_fixture(source, repository)
    configs = dict(tree_configs) | {"usedatabase": use_database, "chipsperbb": "100"}
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "test"}
    provider = provider_for(tree, configs)
    generation = provider.generation
    assert generation is not None
    saved = saved_from_publication(repository)
    assert saved.evidence["Generation"] == generation.generation_id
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
    reviewed = review(hand.decisions(), matcher)
    decision = reviewed[0]
    assert decision.generation_identity == generation.identity and decision.mix, decision.match.note
    snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
    assert snapshot.rows[0]["generation"] == generation.identity
    assert snapshot.rows[0]["frequency_eligible"], snapshot.rows[0]["exclusion_reason"]
    spot = decision.decision.spot(decision.match.node)
    provenance = ReviewedTrainingSource((decision.decision.source_decision_id,), generation.identity)
    panel = TrainerPanel(lambda: tree, configs, configs)
    qtbot.addWidget(panel)
    panel.train_spot(spot, source_decision_id=provenance.source_ids[0], reviewed_source=provenance)
    assert panel.question is not None
    previous_results = panel.question.results

    (source / "0.rng").write_text("(3K)(4A)\n0.75;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.25;1500\n", encoding="utf-8")
    publish_generation(
        source,
        repository,
        context=generation.declared_context,
        provenance=PROVENANCE,
        completion=declaration(source) | {"context_id": generation.context_id},
    )
    assert pin_current_generation(repository).identity != generation.identity
    assert saved.location_status == "available"
    assert saved.path == str(generation.directory / "generation.json")
    assert reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher).rows == snapshot.rows
    panel.next_hand()
    assert panel.question is not None and panel.question.results == previous_results
    assert panel.strategy_revision == generation.identity
    panel.train_spot(spot, source_decision_id=provenance.source_ids[0], reviewed_source=provenance)
    assert panel.question is None
    assert "publication changed" in panel.spot_label.text()
