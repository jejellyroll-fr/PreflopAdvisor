"""Published cache paths must not redirect SQLite writes into a generation."""

import os
from pathlib import Path

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy_generation import current_generation, verify_generation

from .test_strategy_generation import _publish


@pytest.mark.parametrize("linked_path", ["cache", "database", "digest", "lock", "journal"])
def test_published_cache_symlinks_cannot_write_into_generation(tmp_path, linked_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    original = verify_generation(generation)
    database = Path(sqlite_store.TreeStore(str(generation), ".rng").db_path)
    if linked_path == "cache":
        link = repository / "cache"
        target = generation
    else:
        database.parent.mkdir(parents=True)
        link = {
            "database": database,
            "digest": Path(f"{database}.sha256"),
            "lock": database.parent / "build-lock.db",
            "journal": Path(f"{database}-journal"),
        }[linked_path]
        target = generation / "0.rng"
    try:
        link.symlink_to(target, target_is_directory=linked_path == "cache")
    except OSError:
        pytest.skip("symbolic links are unavailable")
    try:
        assert sqlite_store.get_store(str(generation), ".rng") is None
        assert verify_generation(generation) == original
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("linked_path", ["database", "digest", "lock", "journal", "lock-journal"])
def test_published_cache_hard_links_are_rejected(tmp_path, linked_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    original = verify_generation(generation)
    database = Path(sqlite_store.TreeStore(str(generation), ".rng").db_path)
    database.parent.mkdir(parents=True)
    lock = database.parent / "build-lock.db"
    target = {
        "database": database,
        "digest": Path(f"{database}.sha256"),
        "lock": lock,
        "journal": Path(f"{database}-journal"),
        "lock-journal": Path(f"{lock}-journal"),
    }[linked_path]
    try:
        os.link(generation / "0.rng", target)
    except OSError:
        pytest.skip("hard links are unavailable")
    try:
        with pytest.raises(OSError, match="hard links"):
            sqlite_store._check_generation_cache_path(database)
        assert sqlite_store.get_store(str(generation), ".rng") is None
        assert verify_generation(generation) == original
    finally:
        sqlite_store.clear_stores()
