"""Published read failures identify the source, generation and failed invariant."""

import pytest

from preflop_advisor.strategy import node_for, provider_for, read_strategy
from preflop_advisor.strategy_generation import pin_monker_tree

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("damage", ["changed", "missing", "manifest"])
def test_published_read_names_the_failed_invariant(tmp_path, tree_configs, damage):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree, generation = pin_monker_tree({"folder": str(repository), "plrs": 2})
    assert generation is not None
    provider = provider_for(tree, dict(tree_configs) | {"usedatabase": "no"})
    assert read_strategy(provider, node_for("SB", []), REFERENCE_HAND).results
    if damage == "manifest":
        (generation.directory / "generation.json").write_text("changed", encoding="utf-8")
        expected = "manifest"
    elif damage == "missing":
        (generation.directory / "0.rng").unlink()
        expected = "0.rng"
    else:
        (generation.directory / "0.rng").write_text("(3K)(4A)\n0.25;-999\n", encoding="utf-8")
        expected = "0.rng"

    reading = read_strategy(provider, node_for("SB", []), REFERENCE_HAND)
    assert not reading.results
    diagnostic = reading.diagnostic or ""
    assert generation.identity in diagnostic
    assert "synthetic-producer" in diagnostic
    assert "invariant=" in diagnostic
    assert expected in diagnostic


def test_published_node_reports_missing_and_duplicate_action_names(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    _, generation = pin_monker_tree({"folder": str(repository), "plrs": 2})
    assert generation is not None
    assert "0.rng" in generation.node_issue(["2.rng"])
    assert "inventory mismatch" in generation.node_issue(["0.rng", "0.rng"])
