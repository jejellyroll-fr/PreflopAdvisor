"""Review batches retain their selected publication and reject retirement."""

from types import SimpleNamespace

import pytest

from preflop_advisor import hand_review
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_review_keeps_selected_generation_when_current_changes(tmp_path, monkeypatch, tree_configs, use_database):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    generation = provider.generation
    assert generation is not None
    matcher = SimpleNamespace(candidates=[SimpleNamespace(provider=provider)])

    def switch_current(decisions, selected):
        node = node_for("SB", [])
        before = provider.strategy(node, REFERENCE_HAND)
        assert before
        (source / "2.rng").write_text("(3K)(4A)\n0.75;1200\n", encoding="utf-8")
        publish(source, repository, declaration(source))
        assert hand_review.generations_of(selected) == (generation,)
        assert provider.strategy(node, REFERENCE_HAND) == before
        return []

    monkeypatch.setattr(hand_review, "review", switch_current)
    assert hand_review.review_hands([], matcher) == []
    assert pin_current_generation(repository).identity != generation.identity
    assert hand_review.review_generation_confidence(matcher) == "pinned"


def test_review_rejects_retired_generation_even_after_results_were_computed(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    matcher = SimpleNamespace(candidates=[SimpleNamespace(provider=SimpleNamespace(generation=generation))])

    def retire(decisions, selected):
        (generation.directory / "generation.json").unlink()
        return [object()]

    monkeypatch.setattr(hand_review, "review", retire)
    with pytest.raises(GenerationError, match="unavailable"):
        hand_review.review_hands([], matcher)


def test_legacy_review_is_explicitly_unverified():
    matcher = SimpleNamespace(candidates=[SimpleNamespace(provider=object())])
    assert hand_review.generations_of(matcher) == ()
    assert hand_review.review_generation_confidence(matcher) == "unverified"
