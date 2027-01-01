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
