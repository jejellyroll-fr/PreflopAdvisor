from argparse import Namespace
from threading import RLock

import pytest

from scripts import benchmark_strategy_reads as benchmark
from scripts import benchmark_strategy_tiers as tiers


@pytest.mark.parametrize(
    "setting,value",
    [
        ("repetitions", 0),
        ("repetitions", 101),
        ("warm_iterations", 100_001),
        ("parallel_iterations", 0),
        ("threads", 65),
    ],
)
def test_tier_cli_rejects_unbounded_runs_before_creating_output(tmp_path, monkeypatch, setting, value):
    output = tmp_path / "output"
    flag = "--" + setting.replace("_", "-")
    monkeypatch.setattr(
        "sys.argv", ["benchmark_strategy_tiers", "--host-class", "test", "--output-dir", str(output), flag, str(value)]
    )
    with pytest.raises(SystemExit) as error:
        tiers.main()
    assert error.value.code == 2
    assert not output.exists()


def test_corpus_fingerprint_tracks_contents_not_location_or_timestamps(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "0.rng").write_bytes(b"hand\n0.5;100\n")
    (second / "0.rng").write_bytes(b"hand\n0.5;100\n")
    assert benchmark.corpus_fingerprint(first) == benchmark.corpus_fingerprint(second)
    (second / "0.rng").write_bytes(b"hand\n0.5;200\n")
    assert benchmark.corpus_fingerprint(first) != benchmark.corpus_fingerprint(second)


def test_parallel_lock_samples_exclude_serial_acquisitions(monkeypatch):
    lock = benchmark.TimedLock(RLock())
    with lock:
        pass

    def decision(_processor):
        with lock:
            return 1.0

    monkeypatch.setattr(benchmark, "decision_ms", decision)
    *_metrics, samples = benchmark._measure_parallel(None, lock, 12, 2)
    assert len(samples) == 12


def test_local_revision_records_git_head_and_dirty_state(monkeypatch):
    def git_output(command, **_kwargs):
        return "abc123\n" if "rev-parse" in command else " M file.py\n"

    monkeypatch.setattr(benchmark.subprocess, "check_output", git_output)
    assert benchmark.code_revision() == ("abc123", True)


def test_missing_git_metadata_has_explicit_unknown_revision(monkeypatch):
    def no_git(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.setattr(benchmark.subprocess, "check_output", no_git)
    assert benchmark.code_revision() == (None, None)


def test_repetitions_release_temporary_databases_before_next_run(tmp_path, tree_configs, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for name, frequency in (("0.rng", 0.25), ("1.rng", 0.25), ("2.rng", 0.5)):
        (source / name).write_text(f"(3K)(4A)\n{frequency};12\n", encoding="utf-8")
    original = benchmark._measure_cold_start
    seen = []

    def check_disk_usage(folder, configs):
        # Only the current copy may exist when the next repetition starts.
        assert list(folder.parent.iterdir()) == [folder]
        seen.append(folder.name)
        return original(folder, configs)

    monkeypatch.setattr(benchmark, "_measure_cold_start", check_disk_usage)
    args = Namespace(repetitions=2, warm_iterations=1, parallel_iterations=2, threads=2)
    samples = benchmark._collect_samples(args, source, dict(tree_configs) | {"usedatabase": "yes"})
    assert seen == ["tree-0", "tree-1"]
    assert len(samples["cold_build"]) == len(samples["python_peak"]) == 2
    assert sorted(path.name for path in source.iterdir()) == ["0.rng", "1.rng", "2.rng"]
