import json
from pathlib import Path

import pytest

from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev, is_preflop_ev

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-ev-v1/holdem-seed42.jsonl"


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


def test_board_query_completeness_is_scoped_to_the_requested_board(tmp_path):
    rows = records()
    rows[0].update(scope="complete-board-query", solver_infosets=3, report_row_limit=1)
    report = inspect_preflop_ev(write_records(tmp_path / "report.jsonl", rows))
    assert report.summary["scope_complete"] is True
    assert report.row_count == 2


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
