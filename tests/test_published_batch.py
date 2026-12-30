"""Published readers retain one generation across a batch and resume."""

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, pin_monker_tree

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_pinned_reader_survives_publication_and_cache_eviction(tmp_path, tree_configs, use_database):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    first = publish(source, repository, declaration(source))
    tree = {"plrs": 2, "folder": str(repository)}
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    pinned_tree, generation = pin_monker_tree(tree)
    assert generation is not None
    reader = provider_for(pinned_tree, configs)
    node = node_for("SB", [])

    try:
        before = reader.strategy(node, REFERENCE_HAND)
        assert [row.frequency for row in before] == pytest.approx([0.25, 0.75])
        (source / "0.rng").write_text("(3K)(4A)\n0.67;-1\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.33;12\n", encoding="utf-8")
        second = publish(source, repository, declaration(source))
        assert second != first
        sqlite_store.clear_stores()

        resumed_tree, resumed = pin_monker_tree(pinned_tree)
        assert resumed is generation
        assert provider_for(resumed_tree, configs).strategy(node, REFERENCE_HAND) == before
        assert reader.strategy(node, REFERENCE_HAND) == before
        new_tree, new_generation = pin_monker_tree(tree)
        assert new_generation is not None and new_generation.identity != generation.identity
        after = provider_for(new_tree, configs).strategy(node, REFERENCE_HAND)
        assert [row.frequency for row in after] == pytest.approx([0.67, 0.33])

        (generation.directory / "generation.json").write_text("changed", encoding="utf-8")
        with pytest.raises(GenerationError, match="manifest changed"):
            pin_monker_tree(pinned_tree)
    finally:
        sqlite_store.clear_stores()
