"""Repeated study decisions must not rescan the publication inventory."""

import json

import pytest

from preflop_advisor import sqlite_store, strategy_generation
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import pin_current_generation
from preflop_advisor.trainer_panel import TrainerPanel

from .conftest import REFERENCE_HAND
from .publication_fixtures import setup_source
from .reference_publication_fixture import publish_reference_fixture


@pytest.mark.parametrize("database", ["yes", "no"])
def test_pinned_exercises_do_not_reverify_the_entire_tree(
    tmp_path, tree_configs, output_configs, qtbot, monkeypatch, database
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_reference_fixture(source, repository)
    generation = pin_current_generation(repository)
    preview = published_explorer(generation, strategy_generation.verify_generation(generation.directory), tree_configs)
    configs = preview.configs | {"usedatabase": database}
    provider = provider_for(preview.tree, configs)
    node = node_for("SB", [])
    original = provider.strategy(node, REFERENCE_HAND)
    assert original
    panel = TrainerPanel(lambda: preview.tree, configs, output_configs)
    qtbot.addWidget(panel)
    item = json.dumps({"hero": "SB", "line": [], "hand": REFERENCE_HAND})

    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    # Publish before installing the guards, since publication itself verifies the tree.
    context = generation.declared_context
    strategy_generation.publish_generation(
        source,
        repository,
        context=context,
        provenance={"format": "monker", "source": "synthetic"},
    )
    assert pin_current_generation(repository).identity != generation.identity

    def unexpected_scan(*_args, **_kwargs):
        pytest.fail("A pinned exercise rescanned the publication")

    # Exercise the stable-file path without relying on a wall-clock sleep.
    monkeypatch.setattr(strategy_generation, "_version_is_stable", lambda _version: True)
    original_hash = strategy_generation._sha256
    manifest_hashes = []

    def counted_hash(path, *args, **kwargs):
        if path.name == strategy_generation.MANIFEST_NAME:
            manifest_hashes.append(path)
        return original_hash(path, *args, **kwargs)

    monkeypatch.setattr(strategy_generation, "_sha256", counted_hash)
    monkeypatch.setattr(strategy_generation, "verify_generation", unexpected_scan)
    monkeypatch.setattr(strategy_generation, "_inventory", unexpected_scan)
    monkeypatch.setattr(strategy_generation, "validate_distributions", unexpected_scan)
    try:
        assert provider.strategy(node, REFERENCE_HAND) == original
        initial_hashes = len(manifest_hashes)
        for _ in range(25):
            assert provider.strategy(node, REFERENCE_HAND) == original
            question = panel.question_from_study_id(provider, item)
            assert question is not None and question.results == original
        generation.check_available()
        assert len(manifest_hashes) == initial_hashes
    finally:
        sqlite_store.clear_stores()
