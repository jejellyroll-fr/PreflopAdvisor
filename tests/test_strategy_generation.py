import hashlib
import json
import uuid
from pathlib import Path

import pytest

from preflop_advisor.strategy_generation import (
    CURRENT_NAME,
    GenerationError,
    current_generation,
    publish_generation,
    select_generation,
    verify_generation,
)


def _publish(source: Path, repository: Path) -> str:
    return publish_generation(
        source,
        repository,
        context={"game": "PLO4", "seats": 6, "stack_bb": 100},
        provenance={"format": "Monker .rng", "source": "synthetic-test"},
    )


def test_publisher_stages_manifest_last_and_selects_verified_immutable_generation(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")
    repository = tmp_path / "published"

    generation_id = _publish(source, repository)
    generation = current_generation(repository)
    manifest = verify_generation(generation)

    assert (repository / CURRENT_NAME).read_text(encoding="ascii").strip() == generation_id
    assert generation.name == generation_id
    assert {row["path"] for row in manifest["files"]} == {"0.rng", "2.rng"}
    assert manifest["confidence"] == "artifact-integrity-verified"
    assert manifest["source_completion"] == "not-established-by-this-manifest"


def test_new_publication_keeps_previous_generation_for_active_readers(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    range_file = source / "0.rng"
    range_file.write_text("old", encoding="utf-8")
    repository = tmp_path / "published"

    first = _publish(source, repository)
    first_path = repository / "generations" / first
    range_file.write_text("new", encoding="utf-8")
    second = _publish(source, repository)

    assert first != second
    assert first_path.joinpath("0.rng").read_text(encoding="utf-8") == "old"
    assert current_generation(repository).joinpath("0.rng").read_text(encoding="utf-8") == "new"


def test_verifier_rejects_tampered_or_undeclared_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("original", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)

    (generation / "0.rng").write_text("changed", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        verify_generation(generation)
    (generation / "0.rng").write_text("original", encoding="utf-8")
    (generation / "extra.rng").write_text("undeclared", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        verify_generation(generation)


@pytest.mark.parametrize("operation", ["verify", "current", "saved", "select"])
def test_manifest_replacement_during_verification_is_rejected_even_with_coarse_stat(tmp_path, monkeypatch, operation):
    from preflop_advisor import strategy_generation as generation_module

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    generation_id = _publish(source, repository)
    directory = repository / "generations" / generation_id
    manifest_path = directory / "generation.json"
    original = manifest_path.read_bytes()
    replacement = original.replace(b"synthetic-test", b"synthetic-best")
    assert replacement != original and len(replacement) == len(original)
    original_inventory = generation_module._validate_inventory

    def replace_after_inventory(*args, **kwargs):
        original_inventory(*args, **kwargs)
        manifest_path.write_bytes(replacement)

    monkeypatch.setattr(generation_module, "_validate_inventory", replace_after_inventory)
    monkeypatch.setattr(generation_module, "_file_version", lambda _: (1, 2, len(original), 0, 0))
    digest = hashlib.sha256(replacement).hexdigest()
    with pytest.raises(GenerationError, match="manifest changed"):
        if operation == "verify":
            verify_generation(directory)
        elif operation == "current":
            generation_module.pin_current_generation(repository)
        elif operation == "saved":
            generation_module.pin_saved_generation(manifest_path, digest)
        else:
            select_generation(repository, generation_id, expected_manifest_digest=digest)


def test_verifier_rejects_unsafe_paths_and_manifest_identity_mismatch(tmp_path):
    generation = tmp_path / "generation"
    generation.mkdir()
    (generation / "0.rng").write_text("range", encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "generation_id": uuid.uuid4().hex,
        "context": {"game": "PLO4"},
        "context_id": hashlib.sha256(b'{"game":"PLO4"}').hexdigest(),
        "provenance": {"format": "Monker .rng", "source": "synthetic-test"},
        "confidence": "artifact-integrity-verified",
        "source_completion": "not-established-by-this-manifest",
        "files": [{"path": "../outside", "size": 1, "sha256": "0" * 64}],
    }
    (generation / "generation.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(GenerationError, match="unsafe manifest path"):
        verify_generation(generation)


@pytest.mark.parametrize(
    ("schema_version", "size", "context", "provenance", "match"),
    [
        (True, 1, {"game": "PLO4"}, {"format": "rng", "source": "test"}, "schema"),
        (1, True, {"game": "PLO4"}, {"format": "rng", "source": "test"}, "entry"),
        (1, 1, [], {"format": "rng", "source": "test"}, "context"),
        (1, 1, {"game": "PLO4"}, [], "provenance"),
    ],
)
def test_verifier_rejects_incorrect_manifest_field_types(tmp_path, schema_version, size, context, provenance, match):
    from preflop_advisor.strategy_generation import _context_id

    generation = tmp_path / "generation"
    generation.mkdir()
    (generation / "0.rng").write_text("range", encoding="utf-8")
    safe_context = context if isinstance(context, dict) else {"game": "PLO4"}
    manifest = {
        "schema_version": schema_version,
        "generation_id": uuid.uuid4().hex,
        "context": context,
        "context_id": _context_id(safe_context),
        "provenance": provenance,
        "confidence": "artifact-integrity-verified",
        "source_completion": "not-established-by-this-manifest",
        "files": [{"path": "0.rng", "size": size, "sha256": hashlib.sha256(b"range").hexdigest()}],
    }
    (generation / "generation.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(GenerationError, match=match):
        verify_generation(generation)


@pytest.mark.parametrize("unsafe", ["C:/tree/0.rng", "//host/share/0.rng", "folder\\0.rng", "a//b.rng"])
def test_verifier_rejects_cross_platform_or_noncanonical_paths(tmp_path, unsafe):
    from preflop_advisor.strategy_generation import _context_id

    generation = tmp_path / "generation"
    generation.mkdir()
    (generation / "0.rng").write_text("range", encoding="utf-8")
    context = {"game": "PLO4"}
    manifest = {
        "schema_version": 1,
        "generation_id": uuid.uuid4().hex,
        "context": context,
        "context_id": _context_id(context),
        "provenance": {"format": "rng", "source": "test"},
        "confidence": "artifact-integrity-verified",
        "source_completion": "not-established-by-this-manifest",
        "files": [{"path": unsafe, "size": 5, "sha256": hashlib.sha256(b"range").hexdigest()}],
    }
    (generation / "generation.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(GenerationError, match="unsafe manifest path"):
        verify_generation(generation)


def test_pointer_replace_failure_retains_generation_until_safe_collection(tmp_path, monkeypatch):
    import preflop_advisor.strategy_generation as generations

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    original_replace = generations.os.replace

    def fail_pointer_replace(source_path, target_path):
        if Path(target_path).name == "CURRENT":
            raise OSError("synthetic pointer publication failure")
        return original_replace(source_path, target_path)

    monkeypatch.setattr(generations.os, "replace", fail_pointer_replace)
    with pytest.raises(OSError, match="pointer publication"):
        _publish(source, repository)

    retained = list((repository / "generations").iterdir())
    assert len(retained) == 1
    assert (retained[0] / "generation.json").is_file()
    assert not (repository / CURRENT_NAME).exists()


def test_interruption_after_pointer_replace_keeps_selected_generation(tmp_path, monkeypatch):
    import preflop_advisor.strategy_generation as generations

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    original_replace = generations._replace_current

    def replace_then_interrupt(root, generation_id, pointer_tmp):
        original_replace(root, generation_id, pointer_tmp)
        raise KeyboardInterrupt("synthetic interruption after pointer switch")

    monkeypatch.setattr(generations, "_replace_current", replace_then_interrupt)
    with pytest.raises(KeyboardInterrupt, match="pointer switch"):
        _publish(source, repository)

    generation = current_generation(repository)
    assert generation.is_dir()


def test_unreadable_current_keeps_generation_during_interruption_cleanup(tmp_path, monkeypatch):
    import preflop_advisor.strategy_generation as generations

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    original_replace = generations._replace_current
    original_read_text = Path.read_text

    def replace_then_make_pointer_unreadable(root, generation_id, pointer_tmp):
        original_replace(root, generation_id, pointer_tmp)

        def fail_pointer_read(path, *args, **kwargs):
            if path == repository / CURRENT_NAME:
                raise OSError("synthetic pointer read failure")
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fail_pointer_read)
        raise KeyboardInterrupt("synthetic interruption after pointer switch")

    monkeypatch.setattr(generations, "_replace_current", replace_then_make_pointer_unreadable)
    with pytest.raises(KeyboardInterrupt, match="pointer switch"):
        _publish(source, repository)
    monkeypatch.setattr(Path, "read_text", original_read_text)

    assert current_generation(repository).is_dir()


def test_malformed_current_keeps_generation_during_interruption_cleanup(tmp_path, monkeypatch):
    import preflop_advisor.strategy_generation as generations

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    original_replace = generations._replace_current

    def replace_then_corrupt_pointer(root, generation_id, pointer_tmp):
        original_replace(root, generation_id, pointer_tmp)
        (root / CURRENT_NAME).write_bytes(b"\xff\xfe")
        raise KeyboardInterrupt("synthetic interruption after malformed pointer")

    monkeypatch.setattr(generations, "_replace_current", replace_then_corrupt_pointer)
    with pytest.raises(KeyboardInterrupt, match="malformed pointer"):
        _publish(source, repository)

    assert len(list((repository / "generations").iterdir())) == 1


def test_publisher_rejects_source_changes_without_replacing_current(tmp_path, monkeypatch):
    import preflop_advisor.strategy_generation as generations

    source = tmp_path / "source"
    source.mkdir()
    range_file = source / "0.rng"
    range_file.write_text("v1", encoding="utf-8")
    repository = tmp_path / "published"
    first = _publish(source, repository)
    original_copy = generations.shutil.copyfile

    def copy_then_change(source_file, destination_file, *args, **kwargs):
        result = original_copy(source_file, destination_file, *args, **kwargs)
        range_file.write_text("v2", encoding="utf-8")
        return result

    monkeypatch.setattr(generations.shutil, "copyfile", copy_then_change)
    with pytest.raises(GenerationError, match="source changed"):
        _publish(source, repository)

    assert (repository / CURRENT_NAME).read_text(encoding="ascii").strip() == first
    assert current_generation(repository).joinpath("0.rng").read_text(encoding="utf-8") == "v1"


def test_publisher_rejects_empty_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()

    with pytest.raises(GenerationError, match="no strategy files"):
        _publish(source, tmp_path / "published")


def test_verifier_rejects_symbolic_links(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "outside.rng"
    target.write_text("range", encoding="utf-8")
    link = source / "0.rng"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symbolic links are unavailable on this platform")

    with pytest.raises(GenerationError, match="symbolic links"):
        _publish(source, tmp_path / "published")


def test_rollback_verifies_retained_generation_and_detects_ev_only_changes(tmp_path):
    from preflop_advisor.strategy_generation import select_generation

    source = tmp_path / "source"
    source.mkdir()
    range_file = source / "0.rng"
    range_file.write_text("hand\n0.5;100\n", encoding="utf-8")
    repository = tmp_path / "published"
    first = _publish(source, repository)
    range_file.write_text("hand\n0.5;200\n", encoding="utf-8")
    second = _publish(source, repository)
    assert (
        verify_generation(current_generation(repository))["files"]
        != verify_generation(repository / "generations" / first)["files"]
    )
    assert select_generation(repository, first).name == first
    assert current_generation(repository).name == first
    (repository / "generations" / second / "0.rng").write_text("tampered", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        select_generation(repository, second)
    assert current_generation(repository).name == first


def test_rejects_nested_repository_and_reserved_source_manifest(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    with pytest.raises(GenerationError, match="outside the source"):
        _publish(source, source / "published")
    (source / "generation.json").write_text("source data", encoding="utf-8")
    with pytest.raises(GenerationError, match="reserved manifest"):
        _publish(source, tmp_path / "published")


def test_invalid_control_encoding_raises_generation_error(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    (generation / "generation.json").write_bytes(b"\xff")
    with pytest.raises(GenerationError, match="manifest"):
        verify_generation(generation)
    (repository / CURRENT_NAME).write_bytes(b"\xff")
    with pytest.raises(GenerationError, match="CURRENT"):
        current_generation(repository)


def test_rejects_special_source_entries(tmp_path):
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO unavailable")
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    os.mkfifo(source / "pipe")
    with pytest.raises(GenerationError, match="unsupported source entry"):
        _publish(source, tmp_path / "published")


def test_sqlite_cache_does_not_modify_immutable_generation(tmp_path):
    from preflop_advisor import sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.5;100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    try:
        store = sqlite_store.get_store(str(generation), ".rng")
        assert store is not None
        assert Path(store.db_path).is_relative_to(repository / "cache")
        assert not (generation / sqlite_store.DB_NAME).exists()
        assert current_generation(repository) == generation
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("explicit_digest", [False, True])
def test_published_store_registry_does_not_reuse_a_different_manifest(tmp_path, monkeypatch, explicit_digest):
    from preflop_advisor import sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    manifest = generation / "generation.json"

    try:
        original = sqlite_store.get_store(str(generation), ".rng")
        assert original is not None
        # A different byte representation remains a valid manifest, but it has
        # a different cache identity even though range-file stats are unchanged.
        replacement_bytes = manifest.read_bytes() + b"\n"
        fingerprint = sqlite_store.tree_fingerprint
        changed = False

        def change_manifest_after_fingerprint(folder, ending):
            nonlocal changed
            result = fingerprint(folder, ending)
            if not changed:
                changed = True
                manifest.write_bytes(replacement_bytes)
            return result

        monkeypatch.setattr(sqlite_store, "tree_fingerprint", change_manifest_after_fingerprint)
        digest = hashlib.sha256(replacement_bytes).hexdigest() if explicit_digest else None
        replacement = sqlite_store.get_store(str(generation), ".rng", published_manifest_digest=digest)
        verify_generation(generation)
        assert replacement is not None
        assert replacement is not original
        assert replacement.db_path != original.db_path
        assert replacement.lookup_hand("0.rng", "(3K)(4A)") == pytest.approx((0.25, -100))
        assert sqlite_store.get_store(str(generation), ".rng", published_manifest_digest=digest) is replacement
    finally:
        sqlite_store.clear_stores()


def test_published_cache_rebuilds_corruption_without_writing_readonly_generation(tmp_path):
    from preflop_advisor import sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    original = verify_generation(generation)
    range_file = generation / "0.rng"
    range_file.chmod(0o444)
    generation.chmod(0o555)
    try:
        store = sqlite_store.get_store(str(generation), ".rng")
        assert store is not None
        database = Path(store.db_path)
        assert database.is_relative_to(repository / "cache")
        sqlite_store.clear_stores()
        database.write_bytes(b"corrupt cache")

        rebuilt = sqlite_store.get_store(str(generation), ".rng")
        assert rebuilt is not None
        assert rebuilt.lookup_hand("0.rng", "(3K)(4A)") == pytest.approx((0.25, -100))
        assert verify_generation(generation) == original
        assert {p.name for p in generation.iterdir()} == {"0.rng", "generation.json"}
    finally:
        sqlite_store.clear_stores()
        generation.chmod(0o755)
        range_file.chmod(0o644)


def test_windows_published_cache_rechecks_bytes_with_unchanged_stat(tmp_path, monkeypatch):
    import sqlite3

    from preflop_advisor import file_identity, sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    store = sqlite_store.TreeStore(str(generation), ".rng")
    try:
        store.ensure_ready()
        database = Path(store.db_path)
        version = (*sqlite_store._cache_file_version(database)[:4], -1)
        monkeypatch.setattr(file_identity, "WINDOWS", True)
        monkeypatch.setattr(sqlite_store, "_cache_file_version", lambda _: version)
        store._published_cache_version = version
        store._published_cache_stable = True
        store._check_cache_version()
        contents = database.read_bytes()
        database.write_bytes(bytes([contents[0] ^ 1]) + contents[1:])
        with pytest.raises(sqlite3.DatabaseError, match="changed"):
            store._check_cache_version()
    finally:
        store.close()


def test_published_cache_uses_settled_change_time_without_rescanning(tmp_path, monkeypatch):
    from preflop_advisor import sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    store = sqlite_store.TreeStore(str(current_generation(repository)), ".rng")
    try:
        store.ensure_ready()
        store._published_cache_stable = True
        monkeypatch.setattr(sqlite_store, "_cache_content_digest", lambda _: pytest.fail("unexpected cache scan"))
        store._check_cache_version()
    finally:
        store.close()


def test_published_cache_builds_are_coordinated_and_versioned(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock

    from preflop_advisor import sqlite_store

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    repository = tmp_path / "published"
    _publish(source, repository)
    generation = current_generation(repository)
    builds = []
    lock = Lock()
    original_build = sqlite_store.TreeStore.build

    def count_build(store, fingerprint):
        with lock:
            builds.append(store.db_path)
        return original_build(store, fingerprint)

    monkeypatch.setattr(sqlite_store.TreeStore, "build", count_build)

    def read(_):
        store = sqlite_store.TreeStore(str(generation), ".rng")
        try:
            store.ensure_ready()
            return store.db_path, store.lookup_hand("0.rng", "(3K)(4A)")
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(read, range(4)))
    assert len(builds) == 1
    assert all(path == builds[0] and row == pytest.approx((0.25, -100)) for path, row in results)
    monkeypatch.setattr(sqlite_store, "RANGE_READER_VERSION", "different-reader")
    changed = sqlite_store.TreeStore(str(generation), ".rng")
    assert changed.db_path != builds[0]
    verify_generation(generation)


def test_repository_rejects_linked_generation_storage(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "repository"
    repository.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (repository / "generations").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are unavailable")
    with pytest.raises(GenerationError, match="symbolic link"):
        _publish(source, repository)
    assert not list(outside.iterdir())


def test_selection_rejects_linked_generation_directory(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "repository"
    generation_id = _publish(source, repository)
    directory = repository / "generations" / generation_id
    outside = tmp_path / "outside"
    directory.rename(outside)
    try:
        directory.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are unavailable")
    with pytest.raises(GenerationError, match="symbolic link"):
        current_generation(repository)
    with pytest.raises(GenerationError, match="symbolic link"):
        select_generation(repository, generation_id)
