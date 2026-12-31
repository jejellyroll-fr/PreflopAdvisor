"""The published-cache benchmark measures private copies only."""

import pytest

from scripts.benchmark_published_cache import compare, measure


def test_published_cache_benchmark_reports_verified_reads_without_changing_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    original = "(3K)(4A)\n0.25;-100\n"
    (source / "0.rng").write_text(original, encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")

    report = measure(source, repetitions=2, lookups=3)

    assert report["corpus"]["range_files"] == 2
    assert report["samples"]["cold_build"]["n"] == 2
    assert report["samples"]["warm_reopen"]["n"] == 2
    assert report["samples"]["lookup"]["n"] == 6
    assert (source / "0.rng").read_text(encoding="utf-8") == original
    assert sorted(path.name for path in source.iterdir()) == ["0.rng", "2.rng"]


def test_published_cache_benchmark_refuses_empty_source(tmp_path):
    with pytest.raises(ValueError, match="no range files"):
        measure(tmp_path, repetitions=1, lookups=1)
    with pytest.raises(ValueError, match="positive"):
        measure(tmp_path, repetitions=0, lookups=1)


def test_comparison_rejects_different_corpora_and_dirty_revisions(tmp_path):
    from copy import deepcopy

    from scripts.benchmark_published_cache import compare

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    before = measure(source, repetitions=1, lookups=3, host_class="test")
    before["revision"] = "before"
    before["working_tree_dirty"] = False
    before["environment"]["cpu_model"] = "test-cpu"
    after = deepcopy(before)
    after["revision"] = "after"
    assert compare(before, after) == {"cold_build": 0, "warm_reopen": 0, "lookup": 0}

    after["corpus"]["fingerprint"] = "changed"
    with pytest.raises(ValueError, match="corpus"):
        compare(before, after)
    after = deepcopy(before)
    after["working_tree_dirty"] = True
    with pytest.raises(ValueError, match="clean revisions"):
        compare(before, after)


@pytest.mark.parametrize(
    "path,value",
    [
        (("environment", "python"), None),
        (("environment", "sqlite"), ""),
        (("corpus", "fingerprint"), "not-a-digest"),
        (("corpus", "range_files"), True),
        (("settings", "repetitions"), 0),
        (("settings", "lookups_per_repetition"), None),
        (("samples", "lookup", "median"), float("nan")),
        (("samples", "lookup", "median"), float("inf")),
        (("samples", "lookup", "n"), 1),
        (("samples", "lookup", "unit"), "seconds"),
        (("samples", "cold_build", "mad"), -1),
        (("samples", "warm_reopen"), None),
    ],
)
def test_comparison_rejects_identically_invalid_reports(path, value):
    from copy import deepcopy

    sample = {"n": 2, "median": 1.0, "mad": 0.1, "p95": None, "p99": None, "unit": "ms"}
    report = {
        "schema": "preflopadvisor-published-cache-benchmark/v1",
        "revision": "a",
        "working_tree_dirty": False,
        "environment": dict.fromkeys(("os", "machine", "python", "sqlite", "host_class", "cpu_model"), "test"),
        "corpus": {"fingerprint": "a" * 64, "range_files": 2, "range_bytes": 100},
        "settings": {"repetitions": 2, "lookups_per_repetition": 1, "hand": "AhKs4h3s"},
        "samples": {key: deepcopy(sample) for key in ("cold_build", "warm_reopen", "lookup")},
    }
    target = report
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        compare(report, deepcopy(report))
