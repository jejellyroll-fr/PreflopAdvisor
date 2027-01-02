"""Review batches retain their selected publication and reject retirement."""

from types import SimpleNamespace

import pytest

from preflop_advisor import hand_review
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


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


def test_review_rejects_mixed_generations_of_the_same_publication(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"plrs": 2, "folder": str(repository)}
    old = provider_for(tree, tree_configs)
    publish(source, repository, declaration(source))
    current = provider_for(tree, tree_configs)
    assert old.generation.identity != current.generation.identity
    matcher = SimpleNamespace(candidates=[SimpleNamespace(provider=old), SimpleNamespace(provider=current)])
    with pytest.raises(GenerationError, match="different generations of the same publication"):
        hand_review.review([], matcher)
    with pytest.raises(GenerationError, match="different generations of the same publication"):
        hand_review.review_hands([], matcher)


def test_review_allows_distinct_publications_and_repeated_pins(tmp_path):
    source = setup_source(tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"
    publish(source, first, declaration(source))
    publish(source, second, declaration(source))
    one, two = pin_current_generation(first), pin_current_generation(second)
    hand_review.check_review_generations((one, one, two))


def test_review_allows_relocated_publications_under_generations_directory(tmp_path):
    import shutil

    from preflop_advisor.strategy_generation import pin_saved_generation

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    first = pin_current_generation(repository)
    publish(source, repository, declaration(source))
    second = pin_current_generation(repository)
    archive = tmp_path / "archive" / "generations"
    archive.mkdir(parents=True)
    shutil.copytree(first.directory, archive / "first")
    shutil.copytree(second.directory, archive / "second")
    archived_first, _ = pin_saved_generation(archive / "first" / "generation.json", first.manifest_digest)
    archived_second, _ = pin_saved_generation(archive / "second" / "generation.json", second.manifest_digest)
    hand_review.check_review_generations((archived_first, archived_second))
