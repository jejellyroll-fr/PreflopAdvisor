"""A relocated publication must stay immutable when read through SQLite."""

import shutil

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import (
    GenerationError,
    pin_current_generation,
    pin_saved_generation,
    verify_generation,
)

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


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


@pytest.mark.parametrize("remove_before_store", [False, True])
def test_missing_relocated_manifest_never_creates_a_legacy_database(
    tmp_path, tree_configs, monkeypatch, remove_before_store
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    original = pin_current_generation(repository)
    moved = tmp_path / "renamed-solve"
    shutil.copytree(original.directory, moved)
    manifest = moved / "generation.json"
    pinned, _ = pin_saved_generation(manifest, original.manifest_digest)
    content = manifest.read_bytes()
    initialize = sqlite_store.TreeStore.__init__

    def remove_manifest(store, *args, **kwargs):
        manifest.unlink()
        initialize(store, *args, **kwargs)

    if remove_before_store:
        monkeypatch.setattr(sqlite_store.TreeStore, "__init__", remove_manifest)
    else:
        manifest.unlink()
    configs = {**dict(tree_configs), "UseDatabase": "yes"}
    try:
        tree = {"plrs": 2, "folder": str(moved), "_pinned_generation": pinned}
        if remove_before_store:
            provider = provider_for(tree, configs)
            assert provider.processor.store is None
            assert not provider.strategy(node_for("SB", []), REFERENCE_HAND)
        else:
            with pytest.raises(GenerationError, match="unavailable"):
                provider_for(tree, configs)
            assert sqlite_store.get_store(str(moved), ".rng", published_manifest_digest=pinned.manifest_digest) is None
        assert not (moved / sqlite_store.DB_NAME).exists()
        assert {path.name for path in moved.iterdir()} == {"0.rng", "2.rng"}
        monkeypatch.undo()
        manifest.write_bytes(content)
        restored = sqlite_store.get_store(str(moved), ".rng", published_manifest_digest=pinned.manifest_digest)
        assert restored is not None
        assert not str(restored.db_path).startswith(str(moved) + "/")
    finally:
        sqlite_store.clear_stores()


def test_detected_relocated_manifest_cannot_downgrade_during_store_creation(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    moved = tmp_path / "renamed-solve"
    shutil.copytree(pin_current_generation(repository).directory, moved)
    initialize = sqlite_store.TreeStore.__init__

    def remove_manifest(store, *args, **kwargs):
        (moved / "generation.json").unlink()
        initialize(store, *args, **kwargs)

    monkeypatch.setattr(sqlite_store.TreeStore, "__init__", remove_manifest)
    try:
        assert sqlite_store.get_store(str(moved), ".rng") is None
        assert not (moved / sqlite_store.DB_NAME).exists()
    finally:
        sqlite_store.clear_stores()


def test_pinned_cache_cannot_serve_a_transiently_modified_source(tmp_path, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    pinned = pin_current_generation(repository)
    files = [pinned.directory / name for name in ("0.rng", "2.rng")]
    original = [path.read_bytes() for path in files]
    files[0].write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    files[1].write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    try:
        configs = {**dict(tree_configs), "UseDatabase": "yes"}
        provider = provider_for({"plrs": 2, "folder": str(pinned.directory), "_pinned_generation": pinned}, configs)
        assert provider.processor.store is not None
        for path, content in zip(files, original, strict=True):
            path.write_bytes(content)
        results = provider.strategy(node_for("SB", []), REFERENCE_HAND)
        assert [result.frequency for result in results] == [0.25, 0.75]
    finally:
        sqlite_store.clear_stores()
