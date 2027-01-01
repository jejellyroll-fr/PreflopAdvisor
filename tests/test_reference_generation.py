"""A review and its FPDB response must retain the selected publication."""

import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from preflop_advisor.hand_review import NodeMatcher, load_document, review
from preflop_advisor.reference_export import ReferenceSnapshot, reference_snapshot, write_reference
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import StrategyResult
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation, publish_generation

from .publication_fixtures import PROVENANCE, declaration
from .reference_publication_fixture import publish_reference_fixture
from .test_hand_review import FakeSimulation, act, hand_of, matcher_over

MANIFEST = {"content_hash": "sha256:" + "a" * 64}


def test_reference_cannot_label_a_review_with_a_different_publication(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    repository = tmp_path / "repository"
    publish_reference_fixture(source, repository)
    first = pin_current_generation(repository)
    simulation = FakeSimulation(strategy={"Raise75": (0.6, None), "Call": (0.4, None), "Fold": (0.0, None)})
    simulation.generation = first
    matcher = matcher_over(simulation)
    catalog_entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(
        catalog_entry, meta=replace(catalog_entry.meta, rake=Rake(5.0, 3.0, "bb", "test"))
    )
    call = replace(act("SB", "Call"), to_call_bb=0.5)
    hand = hand_of(call, rake_percent=5.0, rake_cap=3.0, rake_cap_unit="bb", rake_profile="test")
    reviewed = review(hand.decisions(), matcher)
    assert reference_snapshot(MANIFEST, reviewed, matcher).rows[0]["frequency_eligible"]

    (source / "0.rng").write_text("(3K)(4A)\n0.75;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.25;1500\n", encoding="utf-8")
    publish_generation(
        source,
        repository,
        context=first.declared_context,
        provenance=PROVENANCE,
        completion=declaration(source) | {"context_id": first.context_id},
    )
    second = pin_current_generation(repository)
    assert second.identity != first.identity
    simulation.generation = second
    row = reference_snapshot(MANIFEST, reviewed, matcher).rows[0]
    assert not row["frequency_eligible"]
    assert not row["ev_eligible"]
    assert row["exclusion_reason"] == "review_generation_mismatch"
    assert row["actions"] == []
    assert row["generation"] == first.identity
    assert row["context_id"] is None

    simulation.generation = None
    unpinned = review(hand.decisions(), matcher)
    simulation.generation = second
    row = reference_snapshot(MANIFEST, unpinned, matcher).rows[0]
    assert row["exclusion_reason"] == "review_generation_unverified"

    simulation.generation = first

    def changing_batch():
        yield hand.decisions()[0]
        simulation.generation = second
        yield hand.decisions()[0]

    batch = review(changing_batch(), matcher)
    assert batch[0].generation_identity == first.identity
    assert batch[1].status == "no node"
    assert "generation changed" in batch[1].match.note
    assert not batch[1].mix


@pytest.mark.parametrize("digest", [None, "", "sha256:abc", "sha256:" + "g" * 64])
def test_reference_requires_a_valid_source_manifest_digest(digest):
    with pytest.raises(ValueError, match="content_hash"):
        reference_snapshot({"content_hash": digest}, [], NodeMatcher([]))


def test_reference_rejects_duplicate_and_aliased_source_decisions():
    matcher = NodeMatcher([])
    decisions = [hand_of(act("SB", "Fold"), hand_id=hand_id).decisions()[0] for hand_id in ("h1", "h2")]
    reviewed = review(decisions, matcher)
    with pytest.raises(ValueError, match="Duplicate observed decision"):
        reference_snapshot(MANIFEST, [reviewed[0], reviewed[0]], matcher)
    with pytest.raises(ValueError, match="Duplicate observed decision"):
        reference_snapshot(MANIFEST, reviewed, matcher, source_hand_ids={("h1", 0): 123, ("h2", 0): 123})
    with pytest.raises(ValueError, match="missing its source hand identity"):
        reference_snapshot(MANIFEST, reviewed, matcher, source_hand_ids={})
    snapshot = reference_snapshot(MANIFEST, reviewed, matcher, source_hand_ids={("h1", 0): 123, ("h2", 0): 124})
    assert len({row["row_reference"] for row in snapshot.rows}) == 2


def test_reference_keeps_two_actions_from_one_hand_distinct_when_reordered():
    fixture_dir = Path(__file__).parent / "fixtures/fpdb-v1"
    manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
    hands, report = load_document(fixture_dir / manifest["fixture"])
    assert not report.problems
    hand = next(hand for hand in hands if hand.hand_id.endswith("#selected-second-hero-turn"))
    decisions = hand.decisions()
    assert [decision.index for decision in decisions] == [0, 2]
    matcher = NodeMatcher([])
    reviewed = review(decisions, matcher)
    source_ids = {(hand.hand_id, index): 77 for index in (0, 2)}
    forward = reference_snapshot(MANIFEST, reviewed, matcher, source_hand_ids=source_ids)
    reverse = reference_snapshot(MANIFEST, reviewed[::-1], matcher, source_hand_ids=source_ids)
    expected = []
    for index in (0, 2):
        canonical = json.dumps(
            {"manifest": MANIFEST["content_hash"], "hand": 77, "action": index},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        expected.append("sha256:" + hashlib.sha256(canonical.encode()).hexdigest())
    assert [row["row_reference"] for row in forward.rows] == expected
    assert [row["row_reference"] for row in reverse.rows] == expected[::-1]
    assert [row["action_index"] for row in reverse.rows] == [2, 0]


def test_reference_cannot_overwrite_a_publication_or_current_pointer(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "repository"
    publish(source, repository)
    generation = pin_current_generation(repository)
    snapshot = ReferenceSnapshot("synthetic", (), ())
    for destination in (
        generation.directory / "generation.json",
        generation.directory / "0.rng",
        repository / "CURRENT",
    ):
        before = destination.read_bytes()
        with pytest.raises(GenerationError, match="publication"):
            write_reference(snapshot, destination)
        assert destination.read_bytes() == before
    with pytest.raises(GenerationError, match="publication"):
        write_reference(snapshot, generation.directory / "new.json")
    moved = tmp_path / "relocated"
    shutil.copytree(generation.directory, moved)
    with pytest.raises(GenerationError, match="publication"):
        write_reference(snapshot, moved / "0.rng")
    assert (moved / "0.rng").read_text(encoding="utf-8") == "range"
    write_reference(snapshot, repository / "reference.json")
    assert (repository / "reference.json").is_file()


def test_reference_rejects_directory_alias_to_publication(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "repository"
    publish(source, repository)
    generation = pin_current_generation(repository)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(generation.directory, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    with pytest.raises(GenerationError, match="publication"):
        write_reference(ReferenceSnapshot("synthetic", (), ()), alias / "new.json")
    assert not (generation.directory / "new.json").exists()


def publish(source, repository):
    return publish_generation(
        source,
        repository,
        context={"game": "PLO", "seats": 2, "stack_bb": 100},
        provenance={"format": "synthetic", "source": "test"},
    )


def test_review_and_reference_keep_the_selected_generation_when_current_changes(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "policy.txt").write_text("0.6", encoding="utf-8")
    repository = tmp_path / "repository"
    first = publish_reference_fixture(source, repository)
    generation = pin_current_generation(repository)

    class PublishedSimulation(FakeSimulation):
        def strategy(self, node, hand):
            frequency = float((self.generation.directory / "policy.txt").read_text(encoding="utf-8"))
            return (
                StrategyResult("Raise75", frequency),
                StrategyResult("Call", 1 - frequency),
                StrategyResult("Fold", 0),
            )

    simulation = PublishedSimulation()
    simulation.generation = generation
    matcher = matcher_over(simulation)
    assert matcher.catalog.entry("sim0").provider is simulation
    catalog_entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(
        catalog_entry, meta=replace(catalog_entry.meta, rake=Rake(5.0, 3.0, "bb", "test"))
    )
    call = replace(act("SB", "Call"), to_call_bb=0.5)
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}
    hand = hand_of(call, **rake)
    decisions = hand.decisions()

    def during_publication():
        yield decisions[0]
        (source / "policy.txt").write_text("0.2", encoding="utf-8")
        publish_reference_fixture(source, repository)
        yield hand_of(call, hand_id="h2", **rake).decisions()[0]

    reviewed = review(during_publication(), matcher)
    assert pin_current_generation(repository).generation_id != first
    assert generation.directory.joinpath("policy.txt").read_text(encoding="utf-8") == "0.6"
    snapshot = reference_snapshot(MANIFEST, reviewed, matcher)
    assert all(row["generation"] == generation.identity for row in snapshot.rows)
    assert all(row["frequency_eligible"] for row in snapshot.rows)
    simulation.generation = replace(generation, source_complete=False)
    refused = reference_snapshot(MANIFEST, reviewed[:1], matcher).rows[0]
    assert refused["exclusion_reason"] == "source_completion_unverified"
    assert not refused["frequency_eligible"]
    simulation.generation = replace(generation, declared_context={"game": "PLO4"})
    refused = reference_snapshot(MANIFEST, reviewed[:1], matcher).rows[0]
    assert refused["exclusion_reason"] == "source_context_unverified"
    assert not refused["frequency_eligible"]
    simulation.generation = generation
    assert not any(row["ev_eligible"] for row in snapshot.rows)
    assert [row["actions"][0]["probability"] for row in snapshot.rows] == [0.6, 0.6]
    descriptors = snapshot.rows[0]["action_descriptors"]
    assert [item["kind"] for item in descriptors] == ["Raise", "Call", "Fold"]
    assert descriptors[0]["to_bb"] > 0
    assert descriptors[1]["to_bb"] is None
    assert snapshot.rows[0]["source_context"]["rake"]["percent"] == 5.0
    # The seat count is optional when the publication declares the seat order.
    without_count = dict(generation.declared_context)
    without_count.pop("seats")
    simulation.generation = replace(generation, declared_context=without_count)
    assert reference_snapshot(MANIFEST, reviewed[:1], matcher).rows[0]["frequency_eligible"]
    simulation.generation = generation
    for declared_rake in (
        None,
        {"percent": 4.0, "cap": 3.0, "cap_unit": "bb"},
        {"percent": 5.0, "cap": 3.0, "cap_unit": "USD"},
        {"percent": True, "cap": 3.0, "cap_unit": "bb"},
        {"percent": float("inf"), "cap": 3.0, "cap_unit": "bb"},
        {"percent": 5.0, "cap": None, "cap_unit": "bb"},
    ):
        publish_reference_fixture(source, repository, rake=declared_rake)
        simulation.generation = pin_current_generation(repository)
        fresh_review = review([decisions[0]], matcher)
        refused = reference_snapshot(MANIFEST, fresh_review, matcher).rows[0]
        assert refused["exclusion_reason"] == "rake_unverified"
        assert not refused["frequency_eligible"]
    for changed_context in (
        {"seat_order": ["BU", "SB", "BB"], "seats": 3},
        {"stack_bb": 50},
        {"ante_bb": 1},
        {"chips_per_bb": 2000},
    ):
        publish_reference_fixture(source, repository, context_overrides=changed_context)
        simulation.generation = pin_current_generation(repository)
        fresh_review = review([decisions[0]], matcher)
        refused = reference_snapshot(MANIFEST, fresh_review, matcher).rows[0]
        assert refused["exclusion_reason"] == "publication_context_mismatch"
        assert not refused["frequency_eligible"]
    simulation.generation = generation
    simulation.game = "PLO5"
    refused = reference_snapshot(MANIFEST, reviewed[:1], matcher).rows[0]
    assert refused["exclusion_reason"] == "publication_context_mismatch"
    simulation.game = "PLO"
    unknown_rake = replace(reviewed[0].decision.hand, rake_percent=None, rake_cap=None, rake_profile="")
    unverified = replace(reviewed[0], decision=replace(reviewed[0].decision, hand=unknown_rake))
    refused = reference_snapshot(MANIFEST, [unverified], matcher).rows[0]
    assert refused["exclusion_reason"] == "rake_unverified"
    assert not refused["frequency_eligible"]
    wrong_unit = replace(reviewed[0].decision.hand, rake_cap_unit="USD")
    unverified = replace(reviewed[0], decision=replace(reviewed[0].decision, hand=wrong_unit))
    assert reference_snapshot(MANIFEST, [unverified], matcher).rows[0]["exclusion_reason"] == "rake_unverified"
    unknown_call = replace(reviewed[0].decision.taken, to_call_bb=None)
    unverified = replace(reviewed[0], decision=replace(reviewed[0].decision, taken=unknown_call))
    refused = reference_snapshot(MANIFEST, [unverified], matcher).rows[0]
    assert refused["exclusion_reason"] == "action_sizing_unavailable"
    assert refused["action_descriptors"] == []
    for action in (None, "NotALegalAction"):
        invalid = replace(reviewed[0], match=replace(reviewed[0].match, taken_action=action))
        refused = reference_snapshot(MANIFEST, [invalid], matcher).rows[0]
        assert not refused["frequency_eligible"]
        assert not refused["ev_eligible"]
        assert refused["exclusion_reason"] == "chosen_action_unavailable"
        assert refused["actions"] == []
    output = tmp_path / "reference.json"
    write_reference(snapshot, output)
    assert json.loads(output.read_text(encoding="utf-8"))["counts"]["frequency_eligible"] == 2

    with pytest.raises(InterruptedError, match="cancelled"):
        write_reference(snapshot, output, cancelled=lambda: True)
    assert json.loads(output.read_text(encoding="utf-8"))["counts"]["frequency_eligible"] == 2
    assert not list(tmp_path.glob(".frequency-reference-*"))


def test_reference_does_not_replace_output_when_pinned_manifest_changes(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("generation A", encoding="utf-8")
    repository = tmp_path / "repository"
    publish(source, repository)
    generation = pin_current_generation(repository)
    simulation = FakeSimulation(strategy={"Raise75": (0.6, None), "Call": (0.4, None), "Fold": (0.0, None)})
    simulation.generation = generation
    matcher = matcher_over(simulation)
    reviewed = review(hand_of(act("SB", "Call")).decisions(), matcher)
    snapshot = reference_snapshot(MANIFEST, reviewed, matcher)
    output = tmp_path / "reference.json"
    output.write_text("previous", encoding="utf-8")
    (generation.directory / "generation.json").write_text("changed", encoding="utf-8")

    with pytest.raises(GenerationError, match="manifest changed"):
        write_reference(snapshot, output)
    assert output.read_text(encoding="utf-8") == "previous"


def test_reference_cancellation_during_serialization_keeps_previous_output(tmp_path):
    row = {"compatibility": "exact", "frequency_eligible": True, "ev_eligible": False, "actions": [{"probability": 1}]}
    snapshot = ReferenceSnapshot("synthetic", tuple(dict(row) for _ in range(1000)), ())
    output = tmp_path / "reference.json"
    output.write_text("previous", encoding="utf-8")
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= 4

    with pytest.raises(InterruptedError, match="cancelled"):
        write_reference(snapshot, output, cancelled)
    assert checks == 4
    assert output.read_text(encoding="utf-8") == "previous"
    assert not list(tmp_path.glob(".frequency-reference-*"))


def test_reference_checks_cancellation_after_final_generation_check(tmp_path, monkeypatch):
    snapshot = ReferenceSnapshot("synthetic", (), ())
    output = tmp_path / "reference.json"
    output.write_text("previous", encoding="utf-8")
    checks = 0

    def check_available(_snapshot, cancelled=None):
        nonlocal checks
        checks += 1

    monkeypatch.setattr(ReferenceSnapshot, "check_available", check_available)
    with pytest.raises(InterruptedError, match="cancelled"):
        write_reference(snapshot, output, lambda: checks == 2)
    assert output.read_text(encoding="utf-8") == "previous"


def test_reference_refuses_decimal_incompatible_frequencies_without_rescaling(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    publish_reference_fixture(source, tmp_path / "repository")
    simulation = FakeSimulation(strategy={"Raise75": (1 / 3, None), "Call": (1 / 3, None), "Fold": (1 / 3, None)})
    simulation.generation = pin_current_generation(tmp_path / "repository")
    matcher = matcher_over(simulation)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    hand = hand_of(
        replace(act("SB", "Call"), to_call_bb=0.5),
        rake_percent=5.0,
        rake_cap=3.0,
        rake_cap_unit="bb",
        rake_profile="test",
    )
    reviewed = review(hand.decisions(), matcher)
    row = reference_snapshot(MANIFEST, reviewed, matcher).rows[0]
    assert row["exclusion_reason"] == "frequency_precision_incompatible"
    assert not row["frequency_eligible"]
    assert not row["actions"]
