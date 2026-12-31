"""Published cache reuse must respect the reader's filename filter."""

from pathlib import Path

from preflop_advisor import sqlite_store
from preflop_advisor.strategy_generation import current_generation, verify_generation

from .publication_fixtures import declaration, publish, setup_source


def test_published_store_does_not_reuse_another_reader_identity(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    manifest = verify_generation(generation)
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
    sqlite_store.clear_stores()
    try:
        first = sqlite_store.get_store(str(generation), ".rng")
        assert first is not None
        # Both filters currently match the same files, but are distinct
        # ingestion contracts and therefore have distinct cache identities.
        second = sqlite_store.get_store(str(generation), "rng")
        assert second is not None and second is not first
        assert first.is_open
        assert Path(first.db_path) != Path(second.db_path)
        assert first.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert second.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert sqlite_store.get_store(str(generation), ".rng") is first
        assert sqlite_store.get_store(str(generation), "rng") is second
        sqlite_store.forget(str(generation), expected_store=first)
        assert not first.is_open and second.is_open
        sqlite_store.forget(str(generation))
        assert not second.is_open
        assert verify_generation(generation) == manifest
    finally:
        sqlite_store.clear_stores()


def test_published_cache_format_versions_use_distinct_paths(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    first = sqlite_store.TreeStore(str(generation), ".rng")
    second = None
    try:
        first.ensure_ready()
        monkeypatch.setattr(sqlite_store, "PUBLISHED_CACHE_FORMAT", "next-format")
        second = sqlite_store.TreeStore(str(generation), ".rng")
        second.ensure_ready()
        assert first.db_path != second.db_path
        assert first.fingerprint != second.fingerprint
        assert first.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert second.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
    finally:
        first.close()
        if second is not None:
            second.close()
