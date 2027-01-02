"""An active Windows writer must not become trusted publication evidence."""

import os
import sqlite3
from pathlib import Path

import pytest

from preflop_advisor import file_identity, sqlite_store
from preflop_advisor.strategy import node_for, provider_for, read_strategy
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


def simulate_writer(monkeypatch, locked: Path):
    native_probe = file_identity._windows_change_time if file_identity.WINDOWS else None
    monkeypatch.setattr(file_identity, "WINDOWS", True)

    def change_time(path):
        if path == locked:
            raise PermissionError("Windows file has an active writer")
        return native_probe(path) if native_probe is not None else path.stat().st_ctime_ns

    monkeypatch.setattr(file_identity, "_windows_change_time", change_time)
    if os.name != "nt":
        def locked_open(path):
            change_time(path)
            return path.open("rb")

        monkeypatch.setattr(file_identity, "_open_windows_locked", locked_open)


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("locked_file", ["0.rng", "generation.json"])
def test_published_decision_refuses_an_active_writer(tmp_path, tree_configs, monkeypatch, database, locked_file):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    provider = provider_for(
        {"plrs": 2, "folder": str(repository)}, dict(tree_configs) | {"usedatabase": database}
    )
    node = node_for("SB", [])
    assert read_strategy(provider, node, REFERENCE_HAND).results
    original = (generation.directory / locked_file).read_bytes()
    simulate_writer(monkeypatch, generation.directory / locked_file)
    try:
        reading = read_strategy(provider, node, REFERENCE_HAND)
        assert not reading.results
        assert reading.diagnostic
        if locked_file == "generation.json":
            with pytest.raises(GenerationError, match="unavailable"):
                generation.check_available()
        assert (generation.directory / locked_file).read_bytes() == original
    finally:
        sqlite_store.clear_stores()


def test_locked_published_cache_is_bypassed_without_changing_the_source(tmp_path, tree_configs, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    configs = dict(tree_configs) | {"usedatabase": "yes"}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    node = node_for("SB", [])
    original = read_strategy(provider, node, REFERENCE_HAND).results
    store = provider.processor.store
    assert store is not None
    simulate_writer(monkeypatch, Path(store.db_path))
    try:
        with pytest.raises(sqlite3.DatabaseError, match="unavailable"):
            store._check_cache_version()
        assert read_strategy(provider, node, REFERENCE_HAND).results == original
        generation.check_available()
        assert not list(generation.directory.glob("*.db*"))
    finally:
        sqlite_store.clear_stores()
