import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev, is_preflop_ev

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-ev-v1/holdem-seed42.jsonl"
BOARD_QUERY = FIXTURE.with_name("holdem-board-query-seed42.jsonl")
BOARD_QUERY_OPTIONS = [
    "--game",
    "holdem",
    "--range0",
    "QhQs",
    "--range1",
    "JcJd",
    "--street",
    "flop",
    "--board",
    "AsKd2c",
    "--pot",
    "4",
    "--to-act",
    "0",
    "--iterations",
    "2",
    "--samples",
    "2",
    "--ev-samples",
    "2",
    "--report-rows",
    "1",
    "--query-board",
    "AsKd2c",
    "--seed",
    "42",
]


def records():
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]


def write_records(path, rows):
    path.write_text("".join(json.dumps(row, allow_nan=False) + "\n" for row in rows), encoding="utf-8")
    return path


def test_real_export_is_diagnostic_with_explicit_uncertainty():
    assert is_preflop_ev(FIXTURE)
    report = inspect_preflop_ev(FIXTURE)
    assert report.row_count == report.rows_with_ev == 2
    assert report.manifest["trainer_compatible"] is False
    assert report.manifest["context_identity_complete"] is False
    assert report.preview[0]["actions"][0]["ev_bb"] == -0.5
    assert report.preview[0]["actions"][0]["samples"] == 2
    assert report.summary["scope_complete"] is True


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r[0].update(trainer_compatible=True),
        lambda r: r[0].update(context_identity_complete=True),
        lambda r: r[1].update(context_identity="invented"),
        lambda r: r[1].update(actor=2),
        lambda r: r[1]["actions"][0].update(probability=0.1),
        lambda r: r[1]["actions"][0].update(standard_error_bb=-1),
        lambda r: r[1]["actions"][0].update(samples=0),
        lambda r: r[1]["actions"][1].update(descriptor="fold"),
        lambda r: r[-1].update(emitted_rows=7),
        lambda r: r.pop(),
        lambda r: r.append(r[-1]),
    ],
)
def test_invalid_or_promoted_evidence_is_refused(tmp_path, change):
    rows = records()
    change(rows)
    with pytest.raises(ValueError):
        inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))


def test_unavailable_ev_and_cancellation_remain_explicit(tmp_path):
    rows = records()
    rows[1]["status"] = "unavailable"
    for action in rows[1]["actions"]:
        action.update(ev_bb=None, standard_error_bb=None, samples=0)
    report = inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))
    assert report.rows_with_ev == 1
    assert report.preview[0]["actions"][0]["ev_bb"] is None
    with pytest.raises(InterruptedError):
        inspect_preflop_ev(FIXTURE, cancelled=lambda: True)


def test_paged_decisions_use_the_validated_snapshot(tmp_path, qtbot):
    from preflop_advisor.preflop_ev_diagnostics import PREVIEW_ROWS
    from preflop_advisor.preflop_ev_dialog import PreflopEVDialog

    original = records()
    count = PREVIEW_ROWS + 3
    decisions = [dict(original[1], infoset_key=f"0x{i:016x}", hand=f"hand-{i}") for i in range(count)]
    decisions[PREVIEW_ROWS] = dict(
        decisions[PREVIEW_ROWS], actions=[dict(action, ev_bb=123.0) for action in original[1]["actions"]]
    )
    manifest = dict(original[0], solver_infosets=count, report_row_limit=0)
    summary = dict(original[-1], emitted_rows=count, scope_complete=True)
    path = write_records(tmp_path / "report.jsonl", [manifest, *decisions, summary])
    report = inspect_preflop_ev(path)
    path.write_text("replaced", encoding="utf-8")
    assert len(report.preview) == PREVIEW_ROWS
    assert report.read_page(PREVIEW_ROWS, 2)[0]["hand"] == f"hand-{PREVIEW_ROWS}"
    assert report.read_page(count) == ()
    for start, limit in ((-1, 1), (count + 1, 1), (0, 0), (0, PREVIEW_ROWS + 1)):
        with pytest.raises(ValueError):
            report.read_page(start, limit)

    dialog = PreflopEVDialog(report, None)
    qtbot.addWidget(dialog)
    assert not dialog.previous.isEnabled() and dialog.next.isEnabled()
    dialog.next.click()
    qtbot.waitUntil(lambda: dialog.page_start == PREVIEW_ROWS and dialog._page_job is None)
    assert dialog.decisions.rowCount() == 3
    assert dialog.decisions.item(0, 0).text() == f"hand-{PREVIEW_ROWS}"
    assert dialog.action_table.rowCount() == len(decisions[PREVIEW_ROWS]["actions"])
    assert dialog.action_table.item(0, 2).text() == "123"
    assert not dialog.next.isEnabled() and dialog.previous.isEnabled()
    dialog.previous.click()
    qtbot.waitUntil(lambda: dialog.page_start == 0 and dialog._page_job is None)
    assert dialog.decisions.item(0, 0).text() == "hand-0"
    assert dialog.action_table.item(0, 2).text() != "123"


def test_metadata_only_inspection_needs_no_temporary_storage(monkeypatch):
    from preflop_advisor import preflop_ev_diagnostics

    def unavailable(**_):
        raise OSError("temporary storage unavailable")

    monkeypatch.setattr(preflop_ev_diagnostics.tempfile, "TemporaryFile", unavailable)
    report = inspect_preflop_ev(FIXTURE, snapshot=False)
    assert report.sha256 == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert report.row_count == 2 and len(report.preview) == 2
    with pytest.raises(ValueError, match="snapshot is unavailable"):
        report.read_page(0)


def test_closing_viewers_releases_only_their_own_report_reference(qtbot):
    from PySide6.QtWidgets import QWidget

    from preflop_advisor.preflop_ev_dialog import PreflopEVDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    report = inspect_preflop_ev(FIXTURE)
    for _ in range(3):
        dialog = PreflopEVDialog(report, parent)
        dialog.reject()
        assert dialog.report is None
    assert report.read_page(0, 1) == report.preview[:1]


@pytest.mark.parametrize("close_method", ["reject", "close"])
def test_close_during_page_read_waits_without_blocking_ui(qtbot, monkeypatch, close_method):
    import threading

    from shiboken6 import isValid

    from preflop_advisor.preflop_ev_diagnostics import PreflopEVDiagnostics
    from preflop_advisor.preflop_ev_dialog import PreflopEVDialog

    report = inspect_preflop_ev(FIXTURE)
    entered, release = threading.Event(), threading.Event()
    read_page = PreflopEVDiagnostics.read_page

    def slow_read(self, start, limit=100):
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        assert release.wait(5)
        return read_page(self, start, limit)

    monkeypatch.setattr(PreflopEVDiagnostics, "read_page", slow_read)
    dialog = PreflopEVDialog(report, None)
    qtbot.addWidget(dialog)
    finished = []
    dialog.finished.connect(finished.append)
    dialog.show()
    dialog.load_page(1)
    try:
        qtbot.waitUntil(entered.is_set)
        getattr(dialog, close_method)()
        qtbot.wait(20)
        assert isValid(dialog)
        assert dialog.report is report and dialog._pending_result is not None
        assert not finished
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(finished))


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r[0].update(solver_infosets=1),
        lambda r: r[0].update(report_row_limit=1),
        lambda r: r[0].update(solver_infosets=3),
        lambda r: r[0].update(solver_infosets=True),
        lambda r: r[0].update(report_row_limit=-1),
        lambda r: r[0].update(scope="unknown"),
    ],
)
def test_inconsistent_solver_coverage_is_refused(tmp_path, change):
    rows = records()
    change(rows)
    with pytest.raises(ValueError):
        inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))


def test_synthetic_board_query_uses_separate_scope_rules(tmp_path):
    rows = records()
    rows[0].update(scope="complete-board-query", solver_infosets=3, report_row_limit=1)
    report = inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))
    assert report.summary["scope_complete"] is True
    assert report.row_count == 2


def test_native_board_query_preserves_board_and_ignores_report_cap():
    assert hashlib.sha256(BOARD_QUERY.read_bytes()).hexdigest() == (
        "163de5b2db773875b71e6c9c3483b02c3847e82df84bb8ffe9b66184e768ccc0"
    )
    report = inspect_preflop_ev(BOARD_QUERY)
    assert report.manifest["scope"] == "complete-board-query"
    assert report.manifest["report_row_limit"] == 1
    assert report.row_count == 4 and report.summary["scope_complete"] is True
    assert {row["board"] for row in report.preview} == {"2cKdAs"}
    assert report.manifest["trainer_compatible"] is False


@pytest.mark.parametrize("variable", ["POKER_EVAL_PREFLOP_SOLVE", "POKER_EVAL_COMPAT_PREFLOP_SOLVE"])
def test_regenerate_native_board_query(tmp_path, variable):
    executable = os.environ.get(variable)
    if not executable:
        pytest.skip(f"Set {variable} to a poker-eval executable")
    output = tmp_path / "board-query.jsonl"
    subprocess.run(
        [executable, *BOARD_QUERY_OPTIONS, "--ev-output", str(output)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert output.read_bytes() == BOARD_QUERY.read_bytes()


def test_capped_strategy_report_can_remain_incomplete(tmp_path):
    rows = records()
    del rows[2]
    rows[0]["report_row_limit"] = 1
    rows[-1].update(emitted_rows=1, scope_complete=False)
    report = inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))
    assert report.row_count == 1
    assert report.summary["scope_complete"] is False


def test_analysis_worker_opens_read_only_preflop_diagnostics(qtbot):
    from preflop_advisor.analytics_panel import AnalyticsPanel

    panel = AnalyticsPanel(lambda: None, {})
    qtbot.addWidget(panel)
    panel.start_strategy_analysis_import(str(FIXTURE))
    qtbot.waitUntil(lambda: panel._analysis_dialog is not None, timeout=5000)
    dialog = panel._analysis_dialog
    assert dialog is not None
    assert dialog.decisions.rowCount() == 2
    assert dialog.action_table.item(0, 0).text() == "fold"
    dialog.decisions.selectRow(1)
    assert dialog.action_table.item(1, 0).text() == "call"
    dialog.reject()
