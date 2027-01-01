"""Published cache reuse must respect the reader's filename filter."""

import sqlite3
from pathlib import Path

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.strategy import provider_for
from preflop_advisor.strategy_generation import current_generation, verify_generation

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("batch", [False, True])
def test_open_published_cache_rejects_same_timestamp_content_change(tmp_path, monkeypatch, batch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
    monkeypatch.setattr(sqlite_store, "_version_is_stable", lambda _: False)
    store = sqlite_store.TreeStore(str(generation), ".rng")
    try:
        store.ensure_ready()
        assert store.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        version = sqlite_store._cache_file_version(Path(store.db_path))
        # Coarse filesystems can report identical size and timestamps for
        # successive writes. Keep the actual initial version for both reads.
        monkeypatch.setattr(sqlite_store, "_cache_file_version", lambda _: version)
        with sqlite3.connect(store.db_path) as writer:
            writer.execute("UPDATE hands SET freq = 0.5 WHERE filename = '0.rng'")
        assert Path(store.db_path).stat().st_size == version[2]
        with pytest.raises(sqlite3.DatabaseError, match="cache changed"):
            if batch:
                store.lookup_hands([("0.rng", "(3K)(4A)")])
            else:
                store.lookup_hand("0.rng", "(3K)(4A)")
    finally:
        store.close()


def test_published_cache_checks_one_final_digest_before_trusting_timestamps(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    store = sqlite_store.TreeStore(str(current_generation(repository)), ".rng")
    try:
        store.ensure_ready()
        store._published_cache_stable = False
        stable = False
        digests = []
        original = sqlite_store._cache_content_digest

        def digest(path):
            digests.append(path)
            return original(path)

        monkeypatch.setattr(sqlite_store, "_cache_content_digest", digest)
        monkeypatch.setattr(sqlite_store, "_version_is_stable", lambda _: stable)
        store._check_cache_version()
        store._check_cache_version()
        assert len(digests) == 2
        stable = True
        store._check_cache_version()
        assert len(digests) == 3
        store._check_cache_version()
        assert len(digests) == 3
    finally:
        store.close()


def test_processor_falls_back_to_published_ranges_after_live_cache_change(tmp_path, monkeypatch, tree_configs):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
    monkeypatch.setattr(sqlite_store, "_version_is_stable", lambda _: False)
    configs = {**dict(tree_configs), "UseDatabase": "yes"}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    try:
        processor = provider.processor
        store = processor.store
        assert store is not None
        expected = processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True)
        assert expected
        version = sqlite_store._cache_file_version(Path(store.db_path))
        monkeypatch.setattr(sqlite_store, "_cache_file_version", lambda _: version)
        with sqlite3.connect(store.db_path) as writer:
            writer.execute("UPDATE hands SET freq = 0.5 WHERE filename = '0.rng'")
        assert processor.get_results(REFERENCE_HAND, [], "SB", require_complete=True) == expected
    finally:
        sqlite_store.clear_stores()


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
        assert first.is_open and second.is_open
        assert Path(first.db_path) != Path(second.db_path)
        assert first.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert second.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        sqlite_store.forget(str(generation), expected_store=first)
        assert not first.is_open and second.is_open
        assert sqlite_store.get_store(str(generation), "rng") is second
        sqlite_store.forget(str(generation))
        assert not second.is_open
        assert verify_generation(generation) == manifest
    finally:
        sqlite_store.clear_stores()


def test_published_cache_format_does_not_replace_old_database(tmp_path, monkeypatch):
    import hashlib

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    digest = sqlite_store._manifest_digest(generation / "generation.json")
    old_identity = chr(10).join(
        (generation.name, digest, sqlite_store.SCHEMA_VERSION, sqlite_store.RANGE_READER_VERSION, ".rng")
    )
    old_key = hashlib.sha256(old_identity.encode()).hexdigest()
    old_path = repository / "cache" / generation.name / old_key / sqlite_store.DB_NAME
    old_path.parent.mkdir(parents=True)
    old_path.write_bytes(b"old format")
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
    try:
        store = sqlite_store.get_store(str(generation), ".rng")
        assert store is not None and Path(store.db_path) != old_path
        assert old_path.read_bytes() == b"old format"
    finally:
        sqlite_store.clear_stores()


def test_different_cache_formats_can_remain_open_together(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    first = sqlite_store.TreeStore(str(generation), ".rng")
    second = None
    try:
        first.ensure_ready()
        monkeypatch.setattr(sqlite_store, "PUBLISHED_CACHE_FORMAT_VERSION", "next")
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


@pytest.mark.parametrize("explicit_pin", [False, True])
def test_published_store_reopens_when_manifest_digest_changes(tmp_path, monkeypatch, explicit_pin):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = current_generation(repository)
    manifest_path = generation / "generation.json"
    monkeypatch.setattr(sqlite_store, "_PROGRESS_FACTORY", None)
    sqlite_store.clear_stores()
    try:
        first_digest = sqlite_store._manifest_digest(manifest_path)
        first = sqlite_store.get_store(str(generation), ".rng", published_manifest_digest=first_digest)
        assert first is not None
        # A manifest can have a different byte identity while range file stats stay unchanged.
        manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
        verify_generation(generation)
        second_digest = sqlite_store._manifest_digest(manifest_path)
        assert second_digest != first_digest
        second = sqlite_store.get_store(
            str(generation), ".rng", published_manifest_digest=second_digest if explicit_pin else None
        )
        assert second is not None and second is not first
        assert not first.is_open
        assert second._cache_manifest_digest == second_digest
        assert second.db_path != first.db_path
        assert second.lookup_hand("0.rng", "(3K)(4A)") == (0.25, -100.0)
        assert sqlite_store.get_store(str(generation), ".rng", published_manifest_digest=first_digest) is None
    finally:
        sqlite_store.clear_stores()
