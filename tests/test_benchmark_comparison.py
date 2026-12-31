"""Comparability checks for archived strategy benchmark reports."""

from copy import deepcopy

import pytest

from scripts.benchmark_strategy_tiers import copy_tiers
from scripts.compare_strategy_benchmarks import REQUIRED_METRICS, compare_reports


def report():
    sample = {"n": 100, "median": 2, "mad": 0.1, "p95": 3, "p99": 4, "unit": "ms"}
    samples = {name: deepcopy(sample) for name in REQUIRED_METRICS}
    for name, value in samples.items():
        if name.endswith("_us"):
            value["unit"] = "microseconds"
        elif name.endswith("_bytes"):
            value["unit"] = "bytes"
        elif name.endswith("decisions_per_second"):
            value["unit"] = "decisions/second"
    samples["process_rss_peak_bytes"] = {"value": 100, "baseline_bytes": 50, "delta_bytes": 50, "unit": "bytes"}
    return {
        "schema": "preflopadvisor-strategy-benchmark/v1",
        "revision": "a",
        "working_tree_dirty": False,
        "environment": {
            "host_class": "test",
            "machine": "arm64",
            "cpu_model": "cpu",
            "python": "3.12",
            "os": "test",
            "sqlite": "3",
        },
        "settings": {
            "repetitions": 5,
            "warm_iterations": 100,
            "parallel_iterations": 100,
            "threads": 8,
            "cache_state": "isolated-cold-and-warm",
            "hand": "AhKs4h3s",
        },
        "corpus": {"fingerprint": "a" * 64, "range_files": 3, "range_bytes": 100},
        "samples": samples,
    }


def test_comparison_reports_deltas_without_equating_revisions():
    before, after = report(), report()
    after["revision"] = "b"
    after["samples"]["complete_decision_ms"]["median"] = 3
    result = compare_reports(before, after)
    assert result["metrics"]["complete_decision_ms"]["statistics"]["median"]["percent_change"] == 50


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("environment", "cpu_model", "other"),
        ("environment", "host_class", None),
        ("settings", "threads", 4),
        ("corpus", "fingerprint", "other"),
        ("samples", "complete_decision_ms", {"n": 10, "median": 2, "unit": "ms"}),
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


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("environment", "sqlite", None),
        ("environment", "os", ""),
        ("settings", "threads", True),
        ("corpus", "fingerprint", "unknown"),
        (
            "samples",
            "complete_decision_ms",
            {"n": 1, "median": float("nan"), "mad": 0, "p95": None, "p99": None, "unit": "ms"},
        ),
        ("samples", "complete_decision_ms", {"n": 1, "median": None, "mad": 0, "p95": None, "p99": None, "unit": "ms"}),
        ("samples", "complete_decision_ms", {"n": 1, "median": 1, "mad": 0, "p95": None, "p99": None}),
    ],
)
def test_identically_incomplete_or_invalid_reports_are_refused(section, key, value):
    invalid = report()
    invalid[section][key] = value
    with pytest.raises(ValueError):
        compare_reports(invalid, deepcopy(invalid))


def test_missing_metric_is_refused_even_when_missing_from_both_reports():
    invalid = report()
    del invalid["samples"]["rebuild_ms"]
    with pytest.raises(ValueError, match="required benchmark metrics"):
        compare_reports(invalid, deepcopy(invalid))


@pytest.mark.parametrize("field,value", [("unit", "seconds"), ("median", -1), ("mad", float("inf"))])
def test_identically_mislabeled_or_invalid_metrics_are_refused(field, value):
    invalid = report()
    invalid["samples"]["complete_decision_ms"][field] = value
    with pytest.raises(ValueError):
        compare_reports(invalid, deepcopy(invalid))


def test_tiers_copy_root_first_without_modifying_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for i in range(13):
        (source / f"{i}.rng").write_text(f"range {i}", encoding="utf-8")
    tiers = copy_tiers(source, tmp_path / "copies")
    assert [len(list(path.glob("*.rng"))) for path in tiers.values()] == [3, 12, 13]
    assert all((path / "0.rng").read_text(encoding="utf-8") == "range 0" for path in tiers.values())
    assert len(list(source.glob("*.rng"))) == 13
