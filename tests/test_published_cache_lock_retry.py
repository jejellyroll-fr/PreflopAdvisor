"""A busy published-cache builder must not permanently disable SQLite."""

import sqlite3
from contextlib import closing
from pathlib import Path

from preflop_advisor import sqlite_store
from preflop_advisor.strategy_generation import current_generation, verify_generation

from .publication_fixtures import declaration, publish, setup_source


def test_busy_builder_is_retried_without_changing_the_generation(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    manifest = verify_generation(generation)
    candidate = sqlite_store.TreeStore(str(generation), ".rng")
    cache_dir = Path(candidate.db_path).parent
    cache_dir.mkdir(parents=True)
    monkeypatch.setattr(sqlite_store, "_PUBLISHED_CACHE_LOCK_TIMEOUT", 0.01)
    sqlite_store.clear_stores()
    try:
        with closing(sqlite3.connect(cache_dir / "build-lock.db")) as lock:
            lock.execute("BEGIN IMMEDIATE")
            assert sqlite_store.get_store(str(generation), ".rng") is None
            lock.rollback()

        store = sqlite_store.get_store(str(generation), ".rng")
        assert store is not None
        assert store.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert verify_generation(generation) == manifest
        assert {path.name for path in generation.iterdir()} == {"0.rng", "2.rng", "generation.json"}
    finally:
        sqlite_store.clear_stores()
