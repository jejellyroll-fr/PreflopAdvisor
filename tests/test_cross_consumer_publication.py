"""One publication remains identifiable across catalogue, export and practice."""

import json
from dataclasses import replace

import pytest

from preflop_advisor.hand_review import NodeMatcher, ReviewedTrainingSource, review
from preflop_advisor.reference_export import reference_snapshot, write_reference
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.simulation_catalog import candidates_of
from preflop_advisor.strategy import provider_for
from preflop_advisor.strategy_generation import (
    GenerationError,
    pin_current_generation,
    pin_saved_generation,
    publish_generation,
)
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import PROVENANCE, declaration
from .reference_publication_fixture import publish_reference_fixture
from .test_hand_review import act, hand_of


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_catalog_export_and_practice_do_not_switch_publication(
    tmp_path, tree_configs, qtbot, monkeypatch, use_database
):
    source = tmp_path / "source"
    source.mkdir()
    repository = tmp_path / "repository"
    publish_reference_fixture(source, repository)
    configs = dict(tree_configs) | {"usedatabase": use_database, "chipsperbb": "100"}
    tree = {
        "folder": str(repository),
        "plrs": 2,
        "game": "PLO",
        "bb": 100,
        "infos": "test",
        "meta": {
            "context": "cash",
            "sb_bb": "0.5",
            "bb_bb": "1",
            "rake_percent": "5",
            "rake_cap": "3",
            "rake_cap_unit": "bb",
            "rake_profile": "test",
        },
    }
    provider = provider_for(tree, configs)
    generation = provider.generation
    assert generation is not None
    saved = saved_from_publication(repository)
    assert saved.evidence["Generation"] == generation.generation_id
    matcher = NodeMatcher(candidates_of([tree], configs))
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
    assert decision.generation_identity == generation.identity and decision.mix, (
        decision.match.status,
        decision.match.comparable,
        decision.match.taken_action,
        decision.match.comparison.status if decision.match.comparison else None,
        decision.score,
    )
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
    current = pin_current_generation(repository)
    assert current.identity != generation.identity
    assert saved.location_status == "available"
    assert saved.path == str(generation.directory / "generation.json")
    assert reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher).rows == snapshot.rows
    reloaded = saved_from_publication(repository)
    assert reloaded.evidence["Generation"] == current.generation_id
    assert reloaded.artifact_sha256 != saved.artifact_sha256
    fresh_matcher = NodeMatcher(candidates_of([tree], configs))
    fresh_row = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, fresh_matcher).rows[0]
    assert fresh_row["exclusion_reason"] == "review_generation_mismatch"
    fresh_review = review(hand.decisions(), fresh_matcher)
    fresh_snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, fresh_review, fresh_matcher)
    assert fresh_snapshot.rows[0]["generation"] == current.identity
    assert fresh_snapshot.rows[0]["frequency_eligible"]
    panel.next_hand()
    assert panel.question is not None and panel.question.results == previous_results
    assert panel.strategy_revision == generation.identity

    # Reusing the label with different manifest bytes must invalidate all
    # consumers of A, even while the newer publication B remains available.
    manifest_path = generation.directory / "generation.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["annotation"] = "changed without changing the generation label"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(GenerationError, match="differs"):
        pin_saved_generation(saved.path, saved.artifact_sha256)
    output = tmp_path / "reference.json"
    output.write_bytes(b"previous export")
    with pytest.raises(GenerationError):
        write_reference(snapshot, output)
    assert output.read_bytes() == b"previous export"

    def forbidden(*args, **kwargs):
        raise AssertionError("a changed publication must not be graded")

    monkeypatch.setattr("preflop_advisor.trainer_panel.grade", forbidden)
    panel.answer(panel.question.results[0].action)
    assert panel.question is None and panel.session.hands == 0
    assert "unavailable" in panel.spot_label.text().lower()
    panel.train_spot(spot, source_decision_id=provenance.source_ids[0], reviewed_source=provenance)
    assert panel.question is None
    assert "publication changed" in panel.spot_label.text()
