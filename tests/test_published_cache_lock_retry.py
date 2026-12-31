"""A busy published-cache builder must not permanently disable SQLite."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Lock, get_ident

from preflop_advisor import sqlite_store
from preflop_advisor.strategy_generation import current_generation, verify_generation

from .publication_fixtures import declaration, publish, setup_source


def test_busy_builder_is_retried_without_changing_the_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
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


def test_concurrent_readers_retry_a_readonly_generation_after_contention(tmp_path, monkeypatch):
    def gui_progress(*_):
        raise AssertionError("GUI progress must not be created by a worker")

    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", gui_progress)
    monkeypatch.setattr(sqlite_store, "_PROGRESS_THREAD_ID", get_ident())
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    manifest = verify_generation(generation)
    candidate = sqlite_store.TreeStore(str(generation), ".rng")
    cache_dir = Path(candidate.db_path).parent
    cache_dir.mkdir(parents=True)
    files = list(generation.iterdir())
    for path in files:
        path.chmod(0o444)
    generation.chmod(0o555)
    monkeypatch.setattr(sqlite_store, "_PUBLISHED_CACHE_LOCK_TIMEOUT", 0.01)
    original_build = sqlite_store.TreeStore.build
    builds = []
    build_lock = Lock()

    def counted_build(store, fingerprint):
        with build_lock:
            builds.append(store.db_path)
        return original_build(store, fingerprint)

    monkeypatch.setattr(sqlite_store.TreeStore, "build", counted_build)

    def read(_):
        barrier.wait(timeout=10)
        store = sqlite_store.get_store(str(generation), ".rng")
        return store

    sqlite_store.clear_stores()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            with closing(sqlite3.connect(cache_dir / "build-lock.db")) as lock:
                lock.execute("BEGIN IMMEDIATE")
                barrier = Barrier(4)
                assert list(pool.map(read, range(4))) == [None] * 4
                lock.rollback()
            barrier = Barrier(4)
            stores = list(pool.map(read, range(4)))
        assert stores[0] is not None
        assert all(store is stores[0] for store in stores)
        assert len(builds) == 1
        assert stores[0].lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert verify_generation(generation) == manifest
        assert set(generation.iterdir()) == set(files)
    finally:
        sqlite_store.clear_stores()
        generation.chmod(0o755)
        for path in files:
            path.chmod(0o644)
