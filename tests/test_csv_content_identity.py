"""A CSV index must describe the bytes it actually imported."""

import os
from pathlib import Path

import pytest

from preflop_advisor.csv_provider import CsvIndex
from preflop_advisor.errors import CsvImportError
from preflop_advisor.strategy import Node

from .test_csv_strategy import provider_for, write_table

HAND = "AhKs4h3s"
ROWS = [("", "SB", HAND, "call", "60%", "1", "1"), ("", "SB", HAND, "fold", "40%", "0", "1")]


def _rewrite_same_stat(path: Path) -> None:
    stat = path.stat()
    original = path.read_bytes()
    updated = original.replace(b"60%", b"50%").replace(b"40%", b"50%")
    assert updated != original and len(updated) == len(original)
    path.write_bytes(updated)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def test_same_size_and_mtime_rewrite_rebuilds_index(tmp_path):
    source = Path(write_table(tmp_path, rows=ROWS))
    first = provider_for(tmp_path)
    assert first.strategy(Node("SB", []), HAND)[0].frequency == pytest.approx(0.6)
    first.index.close()
    _rewrite_same_stat(source)
    second = provider_for(tmp_path)
    try:
        assert second.report.built
        assert second.strategy(Node("SB", []), HAND)[0].frequency == pytest.approx(0.5)
    finally:
        second.index.close()


def test_source_change_during_build_preserves_previous_index(tmp_path, monkeypatch):
    source = Path(write_table(tmp_path, rows=ROWS))
    first = provider_for(tmp_path)
    first.index.close()
    database = Path(first.index.db_path)
    previous = database.read_bytes()
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    ingest = index._ingest

    def changing_ingest(connection, path, problems):
        assert Path(path) != source
        _rewrite_same_stat(source)
        return ingest(connection, path, problems)

    monkeypatch.setattr(index, "_ingest", changing_ingest)
    with pytest.raises(CsvImportError, match="changed during indexing"):
        index.ready(rebuild=True)
    assert database.read_bytes() == previous
    assert not list(tmp_path.glob(".csv-index-*"))


def test_transient_source_change_cannot_contaminate_snapshot(tmp_path, monkeypatch):
    source = Path(write_table(tmp_path, rows=ROWS))
    original = source.read_bytes()
    stat = source.stat()
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    ingest = index._ingest

    def changing_ingest(connection, path, problems):
        _rewrite_same_stat(source)
        try:
            return ingest(connection, path, problems)
        finally:
            source.write_bytes(original)
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    monkeypatch.setattr(index, "_ingest", changing_ingest)
    index.ready()
    try:
        node_id = index.nodes[0].node_id
        assert index.strategy(node_id, "(3K)(4A)")[0].frequency == pytest.approx(0.6)
    finally:
        index.close()


def test_concurrent_index_replacement_with_other_units_is_refused(tmp_path, monkeypatch):
    write_table(tmp_path, rows=ROWS)
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    connect = index._connect

    def replace_before_open():
        other = CsvIndex(str(tmp_path), chips_per_bb=200, ev_unit="bb")
        other.ready()
        index.db_path = other.db_path
        other.close()
        connect()

    monkeypatch.setattr(index, "_connect", replace_before_open)
    with pytest.raises(CsvImportError, match="changed while opening"):
        index.ready()
    assert index._connection is None


def test_reopening_index_checks_existing_connection_identity(tmp_path):
    source = Path(write_table(tmp_path, rows=ROWS))
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    index.ready()
    try:
        _rewrite_same_stat(source)
        other = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
        other.ready()
        other.close()
        report = index.ready()
        assert not report.built
        assert index.strategy(index.nodes[0].node_id, "(3K)(4A)")[0].frequency == pytest.approx(0.5)
    finally:
        index.close()


def test_disappearing_index_is_not_created_by_reader(tmp_path, monkeypatch):
    write_table(tmp_path, rows=ROWS)
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    connect = index._connect

    def remove_before_open():
        Path(index.db_path).unlink()
        connect()

    monkeypatch.setattr(index, "_connect", remove_before_open)
    with pytest.raises(CsvImportError, match="Could not open"):
        index.ready()
    assert not Path(index.db_path).exists()


def test_rebuild_keeps_open_readers_on_their_original_index(tmp_path, monkeypatch):
    source = Path(write_table(tmp_path, rows=ROWS))
    first = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    first.ready()
    original_path = Path(first.db_path)
    original_bytes = original_path.read_bytes()
    replace = os.replace

    def publish_new_file(source, destination):
        assert not Path(destination).exists()
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", publish_new_file)
    rebuilt = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    changed = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    try:
        assert rebuilt.ready(rebuild=True).built
        assert rebuilt.db_path != first.db_path
        _rewrite_same_stat(source)
        assert changed.ready().built
        assert changed.db_path not in (first.db_path, rebuilt.db_path)
        assert original_path.read_bytes() == original_bytes
        node_id = first.nodes[0].node_id
        assert first.strategy(node_id, "(3K)(4A)")[0].frequency == pytest.approx(0.6)
        assert changed.strategy(changed.nodes[0].node_id, "(3K)(4A)")[0].frequency == pytest.approx(0.5)
    finally:
        first.close()
        rebuilt.close()
        changed.close()


def _open_csv_in_process(folder, start, builds, results):
    import time

    index = CsvIndex(folder, chips_per_bb=100, ev_unit="bb")
    build = index._build

    def counted_build(files, wanted):
        with builds.get_lock():
            builds.value += 1
        time.sleep(0.3)
        build(files, wanted)

    index._build = counted_build
    try:
        start.wait(timeout=20)
        report = index.ready()
        results.put((index.db_path, report.built, index.strategy(index.nodes[0].node_id, "(3K)(4A)")[0].frequency))
    finally:
        index.close()


def test_processes_build_one_index_for_the_same_csv_identity(tmp_path):
    import multiprocessing

    write_table(tmp_path, rows=ROWS)
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(3)
    builds = context.Value("i", 0)
    results = context.Queue()
    processes = [
        context.Process(target=_open_csv_in_process, args=(str(tmp_path), start, builds, results)) for _ in range(3)
    ]
    try:
        for process in processes:
            process.start()
        records = [results.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=10)
        assert all(process.exitcode == 0 for process in processes)
        assert builds.value == 1
        assert len({path for path, _, _ in records}) == 1
        assert sum(built for _, built, _ in records) == 1
        assert all(frequency == pytest.approx(0.6) for _, _, frequency in records)
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join()
        results.close()


def test_source_change_while_waiting_for_builder_is_refused(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from preflop_advisor import csv_provider

    source = Path(write_table(tmp_path, rows=ROWS))
    original_lock = csv_provider.csv_build_lock

    @contextmanager
    def changed_source_lock(cache):
        with original_lock(cache):
            # Another builder publishes the old identity while this importer waits.
            other = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
            files = csv_provider.csv_files(tmp_path)
            wanted = csv_provider.fingerprint(files, {}, 100, "bb")
            other.db_path = str(cache / "other.db")
            other._build(files, wanted)
            _rewrite_same_stat(source)
            yield

    monkeypatch.setattr(csv_provider, "csv_build_lock", changed_source_lock)
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    with pytest.raises(CsvImportError, match="changed while waiting"):
        index.ready()
    assert len(list((tmp_path / "preflop-csv.db.cache").rglob("*.db"))) == 1


def test_unavailable_build_lock_reports_retry_without_publishing(tmp_path, monkeypatch):
    import sqlite3

    from preflop_advisor import csv_provider

    write_table(tmp_path, rows=ROWS)

    def unavailable(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(csv_provider.sqlite3, "connect", unavailable)
    index = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    with pytest.raises(CsvImportError, match="Could not lock CSV cache.*Retry"):
        index.ready()
    assert not list((tmp_path / "preflop-csv.db.cache").rglob("*.db"))


@pytest.mark.parametrize("damage", ["changed_rows", "missing_table", "missing_checksum"])
def test_corrupt_index_with_valid_metadata_is_rebuilt(tmp_path, damage):
    import sqlite3

    write_table(tmp_path, rows=ROWS)
    first = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    first.ready()
    original = Path(first.db_path)
    first.close()
    if damage == "missing_checksum":
        Path(f"{original}.sha256").unlink()
    else:
        with sqlite3.connect(original) as connection:
            if damage == "changed_rows":
                connection.execute("UPDATE strategies SET frequency = 0.1")
            else:
                connection.execute("DROP TABLE strategies")
    second = CsvIndex(str(tmp_path), chips_per_bb=100, ev_unit="bb")
    try:
        assert second.ready().built
        assert Path(second.db_path) != original
        assert second.strategy(second.nodes[0].node_id, "(3K)(4A)")[0].frequency == pytest.approx(0.6)
    finally:
        second.close()
