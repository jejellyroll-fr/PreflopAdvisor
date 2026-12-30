"""Pinned file reads use the publication inventory and still reject changed nodes."""

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, pin_monker_tree
from preflop_advisor.tree_reader_helpers import ActionProcessor

from .conftest import REFERENCE_HAND
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("database", ["yes", "no"])
def test_pinned_file_fallback_checks_only_the_requested_node(tmp_path, tree_configs, monkeypatch, database):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    pinned, generation = pin_monker_tree(tree)
    assert generation is not None
    provider = provider_for(pinned, dict(tree_configs) | {"usedatabase": database})
    node = node_for("SB", [])
    try:
        # Exercise the file path even after a SQLite-backed store is evicted.
        provider.processor.store = None

        def unexpected_scan(*_args, **_kwargs):
            raise AssertionError("pinned decisions must not scan the entire tree")

        monkeypatch.setattr(sqlite_store, "tree_fingerprint", unexpected_scan)
        monkeypatch.setattr(ActionProcessor, "_range_file_names", unexpected_scan)
        original = provider.strategy(node, REFERENCE_HAND)
        assert original
        assert provider.strategy(node, REFERENCE_HAND) == original
        assert provider.legal_actions(node)

        read_actions = provider.processor._read_file_actions

        def incomplete_read(*args, **kwargs):
            results = read_actions(*args, **kwargs)
            return [[action, 0.1, ev] for action, _, ev in results]

        with monkeypatch.context() as patch:
            patch.setattr(provider.processor, "_read_file_actions", incomplete_read)
            assert provider.strategy(node, REFERENCE_HAND) == ()
            assert "sum" in (provider.last_diagnostic or "")

        sequences = provider.processor.action_sequences_at([], "SB")
        filename = provider.processor.get_filename(sequences[0])
        path = generation.directory / filename

        def mutate_during_read(*args, **kwargs):
            results = read_actions(*args, **kwargs)
            path.write_bytes(path.read_bytes() + b"\n")
            return results

        monkeypatch.setattr(provider.processor, "_read_file_actions", mutate_during_read)
        assert provider.processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == []
        assert "changed" in (provider.last_diagnostic or "")
        assert provider.strategy(node, REFERENCE_HAND) == ()
        assert "changed" in (provider.last_diagnostic or "")
    finally:
        sqlite_store.clear_stores()


def test_pinned_reader_rejects_a_different_folder(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    pinned, generation = pin_monker_tree({"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100})
    assert generation is not None
    with pytest.raises(GenerationError, match="does not match"):
        provider_for(dict(pinned, folder=str(source)), tree_configs)
