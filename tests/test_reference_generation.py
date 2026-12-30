"""A review and its FPDB response must retain the selected publication."""

import json
from dataclasses import replace

import pytest

from preflop_advisor.hand_review import review
from preflop_advisor.reference_export import reference_snapshot, write_reference
from preflop_advisor.strategy import StrategyResult
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation, publish_generation

from .test_hand_review import FakeSimulation, act, hand_of, matcher_over

MANIFEST = {"content_hash": "sha256:" + "a" * 64}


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
    (source / "0.rng").write_text("0.6", encoding="utf-8")
    repository = tmp_path / "repository"
    first = publish(source, repository)
    generation = pin_current_generation(repository)

    class PublishedSimulation(FakeSimulation):
        def strategy(self, node, hand):
            frequency = float((self.generation.directory / "0.rng").read_text(encoding="utf-8"))
            return (
                StrategyResult("Raise75", frequency),
                StrategyResult("Call", 1 - frequency),
                StrategyResult("Fold", 0),
            )

    simulation = PublishedSimulation()
    simulation.generation = generation
    matcher = matcher_over(simulation)
    assert matcher.catalog.entry("sim0").provider is simulation
    hand = hand_of(act("SB", "Call"))
    decisions = hand.decisions()

    def during_publication():
        yield decisions[0]
        (source / "0.rng").write_text("0.2", encoding="utf-8")
        publish(source, repository)
        yield hand_of(act("SB", "Call"), hand_id="h2").decisions()[0]

    reviewed = review(during_publication(), matcher)
    assert pin_current_generation(repository).generation_id != first
    assert generation.directory.joinpath("0.rng").read_text(encoding="utf-8") == "0.6"
    snapshot = reference_snapshot(MANIFEST, reviewed, matcher)
    assert all(row["generation"] == generation.identity for row in snapshot.rows)
    assert all(row["frequency_eligible"] for row in snapshot.rows)
    assert not any(row["ev_eligible"] for row in snapshot.rows)
    assert [row["actions"][0]["probability"] for row in snapshot.rows] == [0.6, 0.6]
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
