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
    database = tmp_path / "preflop-csv.db"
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
