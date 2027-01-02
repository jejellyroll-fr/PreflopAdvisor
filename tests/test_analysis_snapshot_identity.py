import os
from pathlib import Path

import pytest

from preflop_advisor import file_identity
from preflop_advisor.poker_eval_analysis import AnalysisImportError, inspect_analysis_jsonl

from .test_poker_eval_analysis import row, write_rows


def test_unknown_windows_change_time_locks_analysis_snapshot(tmp_path, monkeypatch):
    path = Path(write_rows(tmp_path, [row(0)]))
    opened = []
    locked_open = file_identity._open_windows_locked

    def track_locked(location):
        opened.append(location)
        return locked_open(location)

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    monkeypatch.setattr(file_identity, "_open_windows_locked", track_locked)
    inspection = inspect_analysis_jsonl(path)
    assert inspection.row_count == 1
    assert opened == [path.resolve()]


@pytest.mark.skipif(os.name == "nt", reason="Windows may deny replacement of the open source")
def test_analysis_rejects_replaced_source_during_snapshot(tmp_path):
    path = Path(write_rows(tmp_path, [row(0)]))
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_bytes(path.read_bytes())
    checks = 0

    def replace_during_read():
        nonlocal checks
        checks += 1
        if checks == 3:
            os.replace(replacement, path)
        return False

    with pytest.raises(AnalysisImportError, match="changed while creating"):
        inspect_analysis_jsonl(path, cancelled=replace_during_read)
