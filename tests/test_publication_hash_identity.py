import hashlib
import os

import pytest

from preflop_advisor import file_identity, strategy_generation


def test_windows_publication_hash_holds_locked_handle(tmp_path, monkeypatch):
    path = tmp_path / "0.rng"
    path.write_bytes(b"strategy bytes")
    opened = []

    def locked_open(location):
        opened.append(location)
        return location.open("rb")

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_open_windows_locked", locked_open)
    assert strategy_generation._sha256(path) == hashlib.sha256(b"strategy bytes").hexdigest()
    assert opened == [path]


@pytest.mark.skipif(os.name == "nt", reason="Windows denies replacement while the file is open")
def test_publication_hash_rejects_replaced_path_during_scan(tmp_path, monkeypatch):
    path = tmp_path / "0.rng"
    path.write_bytes(b"first")
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"other")
    monkeypatch.setattr(file_identity, "WINDOWS", False)

    def replace_during_scan():
        os.replace(replacement, path)
        return False

    with pytest.raises(OSError, match="changed during generation verification"):
        strategy_generation._sha256(path, replace_during_scan)


def test_publication_hash_propagates_cancellation(tmp_path):
    path = tmp_path / "0.rng"
    path.write_bytes(b"strategy bytes")
    with pytest.raises(InterruptedError, match="cancelled"):
        strategy_generation._sha256(path, lambda: True)
