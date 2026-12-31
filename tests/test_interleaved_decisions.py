"""Contract tests for the interleaved decision benchmark."""

import pytest

from scripts.benchmark_interleaved_decisions import compare, revision, run_order, summarize


def test_pairs_reverse_order_and_preserve_equal_counts():
    assert run_order(3) == ["before", "after", "after", "before", "before", "after"]
    assert run_order(0) == []


def test_summary_uses_independent_process_measurements():
    samples = [
        {"median_latency_ms": 1.0, "p95_latency_ms": 4.0, "cpu_ms_per_decision": 2.0},
        {"median_latency_ms": 3.0, "p95_latency_ms": 6.0, "cpu_ms_per_decision": 4.0},
        {"median_latency_ms": 100.0, "p95_latency_ms": 200.0, "cpu_ms_per_decision": 100.0},
    ]
    assert summarize(samples) == {"median_latency_ms": 3.0, "p95_latency_ms": 6.0, "cpu_ms_per_decision": 4.0}


def test_invalid_measurement_settings_are_rejected_before_copying(tmp_path):
    with pytest.raises(ValueError, match="positive"):
        compare(tmp_path, tmp_path, tmp_path / "missing", pairs=0, iterations=10, warmup=1)


def test_non_repository_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="worktree"):
        revision(tmp_path)
