"""Disk-backed hand identity validation and cleanup."""

import sqlite3
from pathlib import Path

import pytest

from preflop_advisor import poker_eval_analysis as analysis

from .test_poker_eval_analysis import row, write_rows


def test_duplicate_after_many_rows_uses_a_temporary_disk_index(tmp_path, monkeypatch):
    connect = sqlite3.connect
    paths = []

    def track(path):
        connection = connect(path)
        paths.append(Path(path))
        assert paths[-1].is_file()
        return connection

    monkeypatch.setattr(analysis.sqlite3, "connect", track)
    rows = [row(i) for i in range(1500)]
    rows.append(row(1500, hand_id=rows[0]["hand_id"]))
    with pytest.raises(analysis.AnalysisImportError, match="duplicate hand ID") as failure:
        analysis.inspect_analysis_jsonl(write_rows(tmp_path, rows))
    assert failure.value.line == 1501
    assert len(paths) == 1 and not paths[0].parent.exists()


def test_index_is_removed_when_validation_is_cancelled(tmp_path, monkeypatch):
    connect = sqlite3.connect
    record = analysis._record_hand_id
    paths = []

    def track(path):
        paths.append(Path(path))
        return connect(path)

    def cancel(index, hand_id, line):
        if line == 5:
            raise InterruptedError("cancelled")
        record(index, hand_id, line)

    monkeypatch.setattr(analysis.sqlite3, "connect", track)
    monkeypatch.setattr(analysis, "_record_hand_id", cancel)
    with pytest.raises(InterruptedError):
        analysis.inspect_analysis_jsonl(write_rows(tmp_path, [row(i) for i in range(10)]))
    assert len(paths) == 1 and not paths[0].parent.exists()


def test_index_failure_is_reported_as_an_import_error(tmp_path, monkeypatch):
    def fail(_):
        raise sqlite3.OperationalError("disk unavailable")

    monkeypatch.setattr(analysis.sqlite3, "connect", fail)
    with pytest.raises(analysis.AnalysisImportError, match="cannot validate hand identities"):
        analysis.inspect_analysis_jsonl(write_rows(tmp_path, [row(0)]))
