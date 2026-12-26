from threading import RLock

from scripts import benchmark_strategy_reads as benchmark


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
