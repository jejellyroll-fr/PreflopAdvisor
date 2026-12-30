"""Check the archived mutation evidence and comparison behavior."""

from pathlib import Path

import pytest

from scripts.compare_mutation_diffs import compare_diffs, read_diffs

ARCHIVE = Path(__file__).resolve().parents[1] / "docs/mutation-reviews"


def test_archived_macos_survivors_match_linux_diffs():
    linux = read_diffs(ARCHIVE / "0e8d54f-generation/survivors.diff.gz")
    mac = read_diffs(ARCHIVE / "eee618e-generation/survivors.diff.gz")
    comparison = compare_diffs(linux, mac)
    assert {key: len(value) for key, value in comparison.items()} == {
        "same_diff": 62,
        "changed_diff": 0,
        "only_before": 16,
        "only_after": 0,
    }


def test_comparison_distinguishes_changed_and_missing_diffs():
    assert compare_diffs({"a": "x", "b": "y"}, {"a": "z", "c": "y"}) == {
        "same_diff": [],
        "changed_diff": ["a"],
        "only_before": ["b"],
        "only_after": ["c"],
    }


def test_duplicate_or_incomplete_mutant_diffs_are_refused(tmp_path):
    path = tmp_path / "diff.txt"
    block = "# preflop_test: survived\n--- file\n+++ file\n@@ -1 +1 @@\n-old\n+new\n"
    path.write_text(block + block, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        read_diffs(path)
    path.write_text("# preflop_test: survived\n--- file\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Incomplete"):
        read_diffs(path)
