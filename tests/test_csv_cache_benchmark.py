"""The isolated CSV cache benchmark exercises real cold and warm opens."""

import pytest

from scripts.benchmark_csv_cache import measure


def test_csv_cache_benchmark_reports_sizes_and_reuses_index():
    result = measure(20, 2)
    assert result["rows"] == 20
    assert result["source_bytes"] > 0
    assert result["index_bytes"] > result["source_bytes"]
    assert len(result["warm_seconds"]) == len(result["checksum_seconds"]) == 2


@pytest.mark.parametrize(("rows", "repetitions"), [(1, 1), (3, 1), (2, 0)])
def test_csv_cache_benchmark_rejects_invalid_sizes(rows, repetitions):
    with pytest.raises(ValueError):
        measure(rows, repetitions)
