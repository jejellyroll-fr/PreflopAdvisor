"""Published decisions must detect actions added after the navigation index was pinned."""

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import node_for, provider_for, read_strategy
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_added_candidate_refuses_published_decision(tmp_path, tree_configs, monkeypatch, database, when):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    configs = dict(tree_configs) | {"usedatabase": database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    node = node_for("SB", [])
    try:
        assert read_strategy(provider, node, REFERENCE_HAND).results
        processor = provider.processor
        candidates = [
            processor.get_filename(processor.get_action_sequence([candidate]))
            for candidate in processor._action_candidates("SB")
        ]
        extra = next(name for name in candidates if name and name not in generation.file_hashes)

        def add_action():
            (generation.directory / extra).write_text("(3K)(4A)\n0.1;0\n", encoding="utf-8")

        if when == "before":
            add_action()
        else:
            original = processor.get_results

            def changed_results(*args, **kwargs):
                result = original(*args, **kwargs)
                add_action()
                return result

            monkeypatch.setattr(processor, "get_results", changed_results)
        reading = read_strategy(provider, node, REFERENCE_HAND)
        assert not reading.results
        assert "inventory" in reading.diagnostic
        if when == "during":
            monkeypatch.undo()
        (generation.directory / extra).unlink()
        assert read_strategy(provider, node, REFERENCE_HAND).results
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("name", ["0.rng", "generation.json"])
def test_pinned_publication_rejects_replaced_symlink(tmp_path, name):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    original = generation.directory / name
    moved = tmp_path / name
    original.rename(moved)
    try:
        original.symlink_to(moved)
    except OSError:
        pytest.skip("Symlinks unavailable")
    if name == "generation.json":
        with pytest.raises(GenerationError, match="manifest changed"):
            generation.check_available()
    else:
        assert "action file changed" in generation.node_issue(["0.rng", "2.rng"])
