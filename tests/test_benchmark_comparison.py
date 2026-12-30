"""Comparability checks for archived strategy benchmark reports."""

from copy import deepcopy

import pytest

from scripts.benchmark_strategy_tiers import copy_tiers
from scripts.compare_strategy_benchmarks import compare_reports


def report():
    return {
        "schema": "preflopadvisor-strategy-benchmark/v1",
        "revision": "a",
        "working_tree_dirty": False,
        "environment": {"host_class": "test", "machine": "arm64", "cpu_model": "cpu", "python": "3.12"},
        "settings": {
            "repetitions": 5,
            "warm_iterations": 100,
            "parallel_iterations": 100,
            "threads": 8,
            "cache_state": "isolated-cold-and-warm",
            "hand": "AhKs4h3s",
        },
        "corpus": {"fingerprint": "abc", "range_files": 3, "range_bytes": 100},
        "samples": {"decision": {"n": 100, "median": 2, "mad": 0.1, "p95": 3, "p99": 4, "unit": "ms"}},
    }


def test_comparison_reports_deltas_without_equating_revisions():
    before, after = report(), report()
    after["revision"] = "b"
    after["samples"]["decision"]["median"] = 3
    result = compare_reports(before, after)
    assert result["metrics"]["decision"]["statistics"]["median"]["percent_change"] == 50


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("environment", "cpu_model", "other"),
        ("environment", "host_class", None),
        ("settings", "threads", 4),
        ("corpus", "fingerprint", "other"),
        ("samples", "decision", {"n": 10, "median": 2, "unit": "ms"}),
    ],
)
def test_incomparable_reports_are_refused(section, key, value):
    before = report()
    after = deepcopy(before)
    after[section][key] = value
    with pytest.raises(ValueError):
        compare_reports(before, after)


def test_dirty_and_legacy_reports_are_refused():
    before = report()
    after = report()
    after["working_tree_dirty"] = True
    with pytest.raises(ValueError):
        compare_reports(before, after)
    after["working_tree_dirty"] = False
    del after["settings"]
    with pytest.raises(ValueError):
        compare_reports(before, after)


def test_tiers_copy_root_first_without_modifying_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for i in range(13):
        (source / f"{i}.rng").write_text(f"range {i}", encoding="utf-8")
    tiers = copy_tiers(source, tmp_path / "copies")
    assert [len(list(path.glob("*.rng"))) for path in tiers.values()] == [3, 12, 13]
    assert all((path / "0.rng").read_text(encoding="utf-8") == "range 0" for path in tiers.values())
    assert len(list(source.glob("*.rng"))) == 13
