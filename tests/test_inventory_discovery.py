"""Publication inventory discovery must remain cancellable."""

import os
from contextlib import contextmanager

import pytest

from preflop_advisor import strategy_generation as generation


def test_cancelled_inventory_does_not_open_the_directory(tmp_path):
    with pytest.raises(InterruptedError, match="cancelled"):
        generation._inventory(tmp_path / "missing", cancelled=lambda: True)


def test_inventory_cancels_while_enumerating_a_large_directory(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    for index in range(50):
        (root / f"dir-{index:03}").mkdir()
    scanned = []
    seen = 0
    original_scandir = os.scandir

    @contextmanager
    def tracked_scandir(path):
        scanned.append(path)
        with original_scandir(path) as entries:

            def tracked_entries():
                nonlocal seen
                for entry in entries:
                    seen += 1
                    yield entry

            yield tracked_entries()

    monkeypatch.setattr(generation.os, "scandir", tracked_scandir)
    with pytest.raises(InterruptedError, match="cancelled"):
        generation._inventory(root, cancelled=lambda: seen >= 5)
    assert scanned == [root]
    assert seen == 5


def test_inventory_preserves_manifest_order_for_nested_paths(tmp_path):
    root = tmp_path / "source"
    for name in ("a/z.rng", "a/b/c.rng", "a.txt", "a-1.rng", "z.rng"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    expected = [path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if path.is_file()]
    assert [entry["path"] for entry in generation._inventory(root)] == expected


def test_inventory_refuses_unreadable_subdirectories(tmp_path, monkeypatch):
    root = tmp_path / "source"
    (root / "restricted").mkdir(parents=True)
    original_scandir = os.scandir

    def restricted_scandir(path):
        if path == root / "restricted":
            raise PermissionError("restricted")
        return original_scandir(path)

    monkeypatch.setattr(generation.os, "scandir", restricted_scandir)
    with pytest.raises(PermissionError, match="restricted"):
        generation._inventory(root)
