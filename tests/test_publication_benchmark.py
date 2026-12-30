"""Publication benchmarks must preserve the input and verify rollback."""

import sys

import pytest

from scripts.benchmark_publication import measure, synthetic_export


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="RSS measurement requires Linux or macOS")
def test_publication_benchmark_uses_private_repositories(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("(3K)(4A)\n0.25;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.75;1500\n", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in source.iterdir()}

    report = measure(source, repetitions=2)

    assert report["corpus"]["range_files"] == 2
    assert all(sample["n"] == 2 for sample in report["samples"].values())
    assert report["peak_process_rss_bytes"] > 0
    assert report["publication_python_peak_bytes"] > 0
    assert {path.name: path.read_bytes() for path in source.iterdir()} == before


def test_publication_benchmark_rejects_invalid_repetitions(tmp_path):
    with pytest.raises(ValueError, match="repetitions"):
        measure(tmp_path, repetitions=0)


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="RSS measurement requires Linux or macOS")
def test_synthetic_export_passes_real_completion_validation(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("observed data", encoding="utf-8")
    (source / "2.rng").write_text("observed data", encoding="utf-8")
    synthetic = tmp_path / "synthetic"
    completion = synthetic_export(source, synthetic)
    report = measure(synthetic, repetitions=1, completion=completion)
    assert report["samples"]["publish"]["n"] == 1
    assert len((synthetic / "0.rng").read_text(encoding="utf-8").splitlines()) == 256
