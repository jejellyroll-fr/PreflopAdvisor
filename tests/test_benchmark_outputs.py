"""Benchmark reports cannot modify strategy sources or publications."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import (
    benchmark_interleaved_decisions,
    benchmark_publication,
    benchmark_published_cache,
    benchmark_strategy_reads,
    benchmark_strategy_tiers,
)
from scripts.benchmark_outputs import benchmark_output, validate_output_location, write_benchmark_text


@pytest.fixture
def publication(tmp_path):
    generation = tmp_path / "repository" / "generations" / ("a" * 32)
    generation.mkdir(parents=True)
    (generation / "generation.json").write_text("manifest", encoding="utf-8")
    (generation / "0.rng").write_text("range", encoding="utf-8")
    return generation


@pytest.mark.parametrize("name", ["reads", "tiers", "publication", "cache", "interleaved"])
def test_benchmark_clis_reject_other_publications_before_measurement(tmp_path, publication, monkeypatch, name):
    source = tmp_path / "source"
    source.mkdir()
    output = publication / "0.rng"
    common = ["--tree", str(source)]
    commands = {
        "reads": (benchmark_strategy_reads.main, [*common, "--output", str(output)]),
        "tiers": (benchmark_strategy_tiers.main, [*common, "--host-class", "test", "--output-dir", str(publication)]),
        "publication": (benchmark_publication.main, [*common, "--host-class", "test", "--output", str(output)]),
        "cache": (benchmark_published_cache.main, [*common, "--output", str(output)]),
        "interleaved": (
            benchmark_interleaved_decisions.main,
            [*common, "--before", str(source), "--after", str(source), "--output", str(output)],
        ),
    }
    run, arguments = commands[name]
    monkeypatch.setattr("sys.argv", [name, *arguments])
    with pytest.raises(SystemExit) as error:
        run()
    assert error.value.code == 2
    assert output.read_text(encoding="utf-8") == "range"
    assert sorted(p.name for p in publication.iterdir()) == ["0.rng", "generation.json"]


def test_aliases_and_pointer_are_protected(tmp_path, publication):
    alias = tmp_path / "alias"
    alias.symlink_to(publication, target_is_directory=True)
    for path in (alias / "0.rng", publication, publication.parent.parent / "CURRENT"):
        with pytest.raises(ValueError, match="publication"):
            validate_output_location(None, [path])


def test_atomic_output_does_not_modify_hardlinked_source_and_preserves_failed_write(tmp_path, publication):
    output = tmp_path / "report.json"
    os.link(publication / "0.rng", output)
    write_benchmark_text(output, "report")
    assert (publication / "0.rng").read_text(encoding="utf-8") == "range"
    assert output.read_text(encoding="utf-8") == "report"
    with pytest.raises(RuntimeError), benchmark_output(output) as stream:
        stream.write("partial")
        raise RuntimeError("interrupted")
    assert output.read_text(encoding="utf-8") == "report"


@pytest.mark.parametrize(
    "script",
    [
        "benchmark_strategy_reads.py",
        "benchmark_strategy_tiers.py",
        "benchmark_publication.py",
        "benchmark_published_cache.py",
        "benchmark_interleaved_decisions.py",
    ],
)
def test_benchmarks_can_run_as_scripts_from_another_directory(tmp_path, script):
    path = Path(__file__).resolve().parents[1] / "scripts" / script
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))}
    result = subprocess.run(
        [sys.executable, str(path), "--help"], cwd=tmp_path, env=env, capture_output=True, text=True, check=True
    )
    assert "usage:" in result.stdout
