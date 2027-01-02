"""Validate action inventory for decisions beyond the root."""

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import node_for, provider_for, read_strategy

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("mutation", ["add", "remove", "ev"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_nested_node_rejects_mutated_actions(tmp_path, tree_configs, monkeypatch, database, mutation, when):
    source = setup_source(tmp_path)
    for name, frequency in (("2.0.rng", 0.25), ("2.1.rng", 0.25), ("2.40100.rng", 0.5)):
        (source / name).write_text(f"(3K)(4A)\n{frequency};100\n", encoding="utf-8")
    contract = declaration(source)
    contract["nodes"]["2"] = ["2.0.rng", "2.1.rng", "2.40100.rng"]
    repository = tmp_path / "published"
    publish(source, repository, contract)
    provider = provider_for({"plrs": 2, "folder": str(repository)}, dict(tree_configs) | {"usedatabase": database})
    node = node_for("BB", [("SB", "RaisePot")])
    try:
        assert read_strategy(provider, node, REFERENCE_HAND).results

        def mutate():
            directory = provider.generation.directory
            if mutation == "add":
                (directory / "2.3.rng").write_text("(3K)(4A)\n0.1;0\n", encoding="utf-8")
            elif mutation == "remove":
                (directory / "2.1.rng").unlink()
            else:
                # The frequencies still sum to one after changing only the EV.
                (directory / "2.1.rng").write_text("(3K)(4A)\n0.25;999\n", encoding="utf-8")

        if when == "before":
            mutate()
        else:
            original = provider.processor.get_results

            def changed_results(*args, **kwargs):
                result = original(*args, **kwargs)
                mutate()
                return result

            monkeypatch.setattr(provider.processor, "get_results", changed_results)
        reading = read_strategy(provider, node, REFERENCE_HAND)
        assert not reading.results
        assert reading.diagnostic
    finally:
        sqlite_store.clear_stores()
