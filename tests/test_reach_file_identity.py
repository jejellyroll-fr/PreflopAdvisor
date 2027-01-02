import os

import pytest

from preflop_advisor import file_identity
from preflop_advisor.reach_report import load_reach_report

from .test_reach_report import GOLDEN


def test_unknown_windows_change_time_locks_reach_verification(tmp_path, monkeypatch):
    path = tmp_path / "reach.json"
    path.write_bytes(GOLDEN.read_bytes())
    opened = []
    locked_open = file_identity._open_windows_locked

    def track_locked(location):
        opened.append(location)
        return locked_open(location)

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    monkeypatch.setattr(file_identity, "_open_windows_locked", track_locked)
    report = load_reach_report(path)
    assert report.unchanged()
    assert opened == [path.resolve(), path.resolve()]


@pytest.mark.skipif(os.name == "nt", reason="Windows may deny replacement of an open file")
@pytest.mark.parametrize("operation", ["load", "check"])
def test_reach_rejects_replacement_during_read(tmp_path, operation):
    path = tmp_path / "reach.json"
    replacement = tmp_path / "replacement.json"
    path.write_bytes(GOLDEN.read_bytes())
    replacement.write_bytes(GOLDEN.read_bytes())
    report = load_reach_report(path)
    checks = 0

    def replace_during_read():
        nonlocal checks
        checks += 1
        if checks == 2:
            os.replace(replacement, path)
        return False

    if operation == "load":
        with pytest.raises(ValueError, match="changed while reading"):
            load_reach_report(path, replace_during_read)
    else:
        assert not report.unchanged(replace_during_read)
