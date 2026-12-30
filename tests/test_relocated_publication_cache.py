"""A relocated publication must stay immutable when read through SQLite."""

import shutil

from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import pin_current_generation, pin_saved_generation, verify_generation

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


def test_relocated_pinned_publication_keeps_cache_outside_inventory(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    original = pin_current_generation(repository)
    moved = tmp_path / "archive" / "renamed-solve"
    shutil.copytree(original.directory, moved)
    pinned, _ = pin_saved_generation(moved / "generation.json", original.manifest_digest)
    configs = {**dict(tree_configs), "UseDatabase": "yes"}
    provider = provider_for({"plrs": 2, "folder": str(moved), "_pinned_generation": pinned}, configs)

    assert provider.strategy(node_for("SB", []), REFERENCE_HAND)
    assert provider.processor.store is not None
    assert not str(provider.processor.store.db_path).startswith(str(moved) + "/")
    assert verify_generation(moved)["generation_id"] == original.generation_id

    second = moved.with_name("second-copy")
    shutil.copytree(original.directory, second)
    second_pin, _ = pin_saved_generation(second / "generation.json", original.manifest_digest)
    other = provider_for({"plrs": 2, "folder": str(second), "_pinned_generation": second_pin}, configs)
    assert other.strategy(node_for("SB", []), REFERENCE_HAND)
    assert other.processor.store is not None
    assert other.processor.store.db_path != provider.processor.store.db_path
    assert provider.strategy(node_for("SB", []), REFERENCE_HAND)
    assert verify_generation(second)["generation_id"] == original.generation_id
