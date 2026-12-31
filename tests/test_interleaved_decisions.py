"""Contract tests for the interleaved decision benchmark."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmark_interleaved_decisions import compare, revision, run_order, sqlite_reader, summarize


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


def test_worker_imports_reader_from_selected_worktree(tmp_path):
    root = tmp_path / "selected"
    package = root / "preflop_advisor"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "config.ini").write_text("[TreeReader]\nusedatabase = yes\n", encoding="utf-8")
    (package / "tree_reader_helpers.py").write_text(
        """from types import SimpleNamespace
class ActionProcessor:
    def __init__(self, *args):
        self.store = SimpleNamespace(is_open=True)
        self.last_diagnostic = None
    def _read_store_decision(self, *args):
        return True, [["selected reader", 1.0, 0.0]]
    def get_results(self, *args, **kwargs):
        return self._read_store_decision()[1]
""",
        encoding="utf-8",
    )
    script = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_interleaved_decisions.py"
    result = subprocess.run(
        [sys.executable, str(script), "_worker", str(root), str(tmp_path), "1", "1"],
        cwd=tmp_path,
        env={key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["decision"] == [["selected reader", 1.0, 0.0]]


class FakeProcessor:
    def __init__(self):
        self.store = SimpleNamespace(is_open=True)
        self.last_diagnostic = None
        self.available = True
        self.rows = [["Fold", 1.0, -1.0]]
        self.use_store = True

    def _read_store_decision(self, *args):
        return self.available, self.rows

    def get_results(self, *args, **kwargs):
        if self.use_store:
            return self._read_store_decision()[1]
        return self.rows


def test_sqlite_reader_rejects_unavailable_or_fallback_store():
    processor = FakeProcessor()
    processor.store = None
    with pytest.raises(RuntimeError, match="store unavailable"):
        sqlite_reader(processor)
    processor = FakeProcessor()
    read = sqlite_reader(processor)
    processor.available = False
    with pytest.raises(RuntimeError, match="fell back"):
        read()
    processor.available = True
    processor.use_store = False
    with pytest.raises(RuntimeError, match="fell back"):
        read()


def test_sqlite_reader_rejects_missing_or_changed_decisions():
    processor = FakeProcessor()
    read = sqlite_reader(processor)
    processor.rows = [["", 0.0, 0.0]]
    with pytest.raises(RuntimeError, match="unavailable"):
        read()
    processor.rows = [["Fold", 1.0, -1.0]]
    assert read() == processor.rows
    processor.rows = [["Fold", 1.0, -2.0]]
    with pytest.raises(RuntimeError, match="changed"):
        read()
