"""Large report filtering remains cancellable and only applies the latest request."""

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QWidget

from preflop_advisor import paired_reach_dialog, reach_report_dialog
from preflop_advisor.paired_reach_dialog import PairedReachDialog
from preflop_advisor.reach_report_dialog import ReachReportDialog
from preflop_advisor.report_filter_job import ReportFilterController

FIXTURES = Path(__file__).parent / "fixtures/poker-eval"


@pytest.mark.parametrize("kind", ["reach", "paired"])
def test_large_snapshots_filter_off_the_ui_thread(qtbot, monkeypatch, kind):
    if kind == "reach":
        module, filters = reach_report_dialog, reach_report_dialog.ReachFilters
        loader = "load_reach_report"
        dialog = ReachReportDialog(None)
        path = FIXTURES / "reach/flop-jobs-v1.json"
    else:
        module, filters = paired_reach_dialog, paired_reach_dialog.PairedFilters
        loader = "load_paired_reach"
        dialog = PairedReachDialog(None)
        path = FIXTURES / "paired-reach-upstream/output.json"
    original_load = getattr(module, loader)
    original_indices = filters.indices
    ui_thread, workers = threading.get_ident(), []

    def large_report(*args):
        report = original_load(*args)
        return replace(report, rows=report.rows * 600)

    def indices(self, report, cancelled):
        workers.append(threading.get_ident())
        return original_indices(self, report, cancelled)

    monkeypatch.setattr(module, loader, large_report)
    monkeypatch.setattr(filters, "indices", indices)
    qtbot.addWidget(dialog)
    dialog.load(str(path))
    qtbot.waitUntil(lambda: dialog.job is None and not dialog.filter_controller.busy, timeout=10000)
    assert dialog.report is not None and dialog.proxy is not None
    dialog.search.setText("no such board")
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=10000)
    assert dialog.proxy.rowCount() == 0
    assert workers and all(worker != ui_thread for worker in workers)


def test_controller_discards_old_work_and_reports_failure(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    controller = ReportFilterController(parent)
    started = threading.Event()
    results, errors = [], []
    controller.ready.connect(lambda key, rows: results.append((key, rows)))
    controller.failed.connect(errors.append)

    def slow(cancelled):
        started.set()
        while not cancelled():
            time.sleep(0.005)
        raise InterruptedError()

    controller.request("old", slow)
    qtbot.waitUntil(started.is_set, timeout=5000)
    controller.request("new", lambda _: frozenset({2, 4}))
    qtbot.waitUntil(lambda: not controller.busy, timeout=5000)
    assert results == [("new", frozenset({2, 4}))]

    def fail(_):
        raise ValueError("bad report")

    controller.request("bad", fail)
    qtbot.waitUntil(lambda: not controller.busy, timeout=5000)
    assert errors == ["bad report"]


@pytest.mark.parametrize("kind", ["reach", "paired"])
def test_large_report_filters_apply_and_cancel_without_changing_source(qtbot, monkeypatch, kind):
    if kind == "reach":
        module = reach_report_dialog
        dialog = ReachReportDialog(None)
        path = FIXTURES / "reach/flop-jobs-v1.json"
    else:
        module = paired_reach_dialog
        dialog = PairedReachDialog(None)
        path = FIXTURES / "paired-reach-upstream/output.json"
    qtbot.addWidget(dialog)
    dialog.load(str(path))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.report is not None and dialog.proxy is not None
    original_count = dialog.proxy.rowCount()
    monkeypatch.setattr(module, "BACKGROUND_FILTER_ROWS", 1)
    dialog.search.setText("no such board")
    assert dialog.filter_controller.busy
    assert not dialog.table.isEnabled()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.proxy.rowCount() == 0
    dialog.search.setText("another search")
    assert dialog.filter_controller.busy
    dialog.filter_controller.cancel()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.search.text() == "no such board"
    assert dialog.proxy.rowCount() == 0
    dialog.search.clear()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.proxy.rowCount() == original_count
    assert dialog.table.isEnabled()


@pytest.mark.parametrize("kind", ["reach", "paired"])
def test_closing_waits_for_filter_worker(qtbot, monkeypatch, kind):
    if kind == "reach":
        module, filters = reach_report_dialog, reach_report_dialog.ReachFilters
        dialog = ReachReportDialog(None)
        path = FIXTURES / "reach/flop-jobs-v1.json"
    else:
        module, filters = paired_reach_dialog, paired_reach_dialog.PairedFilters
        dialog = PairedReachDialog(None)
        path = FIXTURES / "paired-reach-upstream/output.json"
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.load(str(path))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    started = threading.Event()

    def slow(self, report, cancelled):
        started.set()
        while not cancelled():
            time.sleep(0.005)
        raise InterruptedError()

    monkeypatch.setattr(module, "BACKGROUND_FILTER_ROWS", 1)
    monkeypatch.setattr(filters, "indices", slow)
    dialog.search.setText("search")
    qtbot.waitUntil(started.is_set, timeout=5000)
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert not dialog.isVisible()


def test_cancelled_family_return_preserves_navigation_history(qtbot, monkeypatch):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(FIXTURES / "paired-reach-upstream/output.json"))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    monkeypatch.setattr(paired_reach_dialog, "BACKGROUND_FILTER_ROWS", 1)
    dialog.actor.setCurrentIndex(1)
    dialog.change.setCurrentIndex(dialog.change.findData("overcard"))
    dialog.search.setText("enforced")
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    dialog.table.selectRow(0)
    original = dialog.selected_indices()
    dialog.focus_family()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.back.isEnabled()
    dialog.leave_family()
    assert dialog.filter_controller.busy
    dialog.filter_controller.cancel()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.back.isEnabled() and dialog.focused_index == original[0]
    dialog.leave_family()
    qtbot.waitUntil(lambda: not dialog.filter_controller.busy, timeout=5000)
    assert dialog.search.text() == "enforced"
    assert dialog.actor.currentData() == 0
    assert dialog.change.currentData() == "overcard"
    assert dialog.selected_indices() == original
    assert not dialog.back.isEnabled()
