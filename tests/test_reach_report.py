"""Contract and view tests for the poker-eval reach report."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import sleep

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt

from preflop_advisor.reach_report import board_changes, load_reach_report
from preflop_advisor.reach_report_dialog import ReachReportDialog
from preflop_advisor.saved_analysis_catalog import saved_from_reach

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"


def document():
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def write_report(tmp_path, data):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_producer_golden_uses_target_weights_and_keeps_context():
    report = load_reach_report(GOLDEN)
    assert report.document["frequencies"][1] == pytest.approx(0.65)
    assert report.document["ev"] is None
    assert {row["identity"]["generation"] for row in report.rows} == {"average-a", "average-b"}
    selection = report.selection([1, 1])
    assert len(selection["rows"]) == 1
    assert selection["rows"][0]["id"] == "b"
    assert selection["source_sha256"] == report.sha256
    assert not selection["certified"]
    assert saved_from_reach(report).kind == "reach report"


@pytest.mark.parametrize("name", ["joint-next-card-v1.json", "joint-ordered-v1.json"])
def test_joint_producer_reports_preserve_chance_and_exposure(name):
    report = load_reach_report(GOLDEN.parent / name)
    assert report.document["chance_model"] == "joint_private_deals_uniform_remaining_deck"
    assert report.document["exposure"] == pytest.approx(0.6875)
    assert report.summary().exposure == pytest.approx(0.6875)
    assert dict(report.summary().frequencies)["bet:1pot"] == pytest.approx(0.25)
    assert report.selection([0])["assumptions"]["chance_model"] == report.document["chance_model"]
    if report.document["mode"] == "ordered_runout":
        rows = {tuple(row["id"]): row for row in report.rows}
        assert rows[11, 12]["frequencies"] != rows[12, 11]["frequencies"]


@pytest.mark.parametrize("model", ["joint_private_deals_uniform_remaining_deck", [], None])
def test_independent_flop_jobs_cannot_claim_joint_card_chance(tmp_path, model):
    data = document()
    data["chance_model"] = model
    with pytest.raises(ValueError, match="chance model"):
        load_reach_report(write_report(tmp_path, data))


def test_missing_row_ev_remains_unavailable_instead_of_crashing(tmp_path):
    data = json.loads((GOLDEN.parent / "joint-next-card-v1.json").read_text(encoding="utf-8"))
    row = next(row for row in data["rows"] if row["exposure"] > 0)
    row.pop("ev")
    report = load_reach_report(write_report(tmp_path, data))
    assert report.summary().conditional_evs is None
    assert report.summary().ev_coverage == 0
    data["ev"] = [0, 0]
    with pytest.raises(ValueError, match="ev must be unavailable"):
        load_reach_report(write_report(tmp_path, data))


@pytest.mark.parametrize("street", [None, [], {}, True])
def test_invalid_street_types_are_reported_as_invalid_identity(tmp_path, street):
    data = document()
    data["rows"][0]["identity"]["street"] = street
    with pytest.raises(ValueError, match="invalid actor or street"):
        load_reach_report(write_report(tmp_path, data))


@pytest.mark.parametrize("stage", ["_validate_totals", "_validate_aggregate", "_validate_coverage"])
def test_loading_can_cancel_during_validation(monkeypatch, stage):
    from preflop_advisor import reach_report

    cancelled = False
    original = getattr(reach_report, stage)

    def cancel_at_stage(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return original(*args, **kwargs)

    monkeypatch.setattr(reach_report, stage, cancel_at_stage)
    with pytest.raises(InterruptedError):
        load_reach_report(GOLDEN, lambda: cancelled)


def test_coverage_validation_checks_cancellation_between_records():
    from preflop_advisor.reach_report import _validate_coverage

    data = document()
    data["excluded"] = [
        {"id": "missing", "board": [0, 1, 2], "reason": "missing", "target_mass": 1},
        {"invalid": "must not be processed"},
    ]
    checks = iter((False, False, True))
    with pytest.raises(InterruptedError):
        _validate_coverage(data, "flop_jobs", set(), set(), None, 0, {}, lambda: next(checks))


def test_cancelled_summary_is_not_cached():
    report = load_reach_report(GOLDEN)
    checks = iter((False, False, True))
    with pytest.raises(InterruptedError):
        report.prepare_summary(lambda: next(checks))
    assert "full_summary" not in report.__dict__
    report.prepare_summary(lambda: False)
    assert report.summary().frequencies[1][1] == pytest.approx(0.65)


def test_filter_options_are_cancellable_and_preserve_exact_keys():
    from preflop_advisor.reach_report_dialog import _filter_options

    report = load_reach_report(GOLDEN)
    checks = iter((False, True))
    with pytest.raises(InterruptedError):
        _filter_options(report, lambda: next(checks))
    lines, textures, families = _filter_options(report, lambda: False)
    assert len(lines) == 1
    assert json.loads(lines[0][1]) == report.rows[0]["identity"]["prefix"]
    assert textures == sorted({tag for row in report.rows for tag in row["textures"]})
    assert len(families) == 2


def test_loading_prepares_filter_options_off_the_ui_thread(qtbot, monkeypatch):
    from threading import get_ident

    from preflop_advisor import reach_report_dialog

    original = reach_report_dialog._filter_options
    ui_thread = get_ident()
    workers = []

    def prepare(report, cancelled):
        workers.append(get_ident())
        return original(report, cancelled)

    monkeypatch.setattr(reach_report_dialog, "_filter_options", prepare)
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert workers and all(worker != ui_thread for worker in workers)
    assert dialog.line.count() == 2


def test_export_can_cancel_during_selected_summary(tmp_path, monkeypatch):
    from preflop_advisor import reach_report
    from preflop_advisor.reach_report_dialog import _write_reach_selection

    report = load_reach_report(GOLDEN)
    destination = tmp_path / "selection.json"
    destination.write_text("previous", encoding="utf-8")
    original = reach_report._summarize_rows
    in_summary = False
    checks = 0

    def summarize(*args, **kwargs):
        nonlocal in_summary
        in_summary = True
        return original(*args, **kwargs)

    def cancelled():
        nonlocal checks
        if in_summary:
            checks += 1
        return checks >= 3

    monkeypatch.setattr(reach_report, "_summarize_rows", summarize)
    with pytest.raises(InterruptedError):
        _write_reach_selection(report, str(destination), [0, 1], cancelled)
    assert checks == 3
    assert destination.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [destination]


def test_selection_and_summary_check_cancellation_before_processing():
    report = load_reach_report(GOLDEN)
    with pytest.raises(InterruptedError):
        report.selection([0, 1], lambda: True)
    with pytest.raises(InterruptedError):
        report.summary([0, 1], lambda: True)
    with pytest.raises(InterruptedError):
        report.summary(None, lambda: True)


def test_large_selection_summary_is_cancellable_and_stale_results_are_ignored(qtbot, monkeypatch):
    from preflop_advisor.reach_report import ReachReport
    from preflop_advisor.reach_report_dialog import BACKGROUND_SUMMARY_ROWS

    original = ReachReport.summary
    entered = Event()

    def slow_summary(self, indices=None, cancelled=lambda: False):
        if indices and len(indices) >= BACKGROUND_SUMMARY_ROWS:
            entered.set()
            while not cancelled():
                sleep(0.005)
        return original(self, indices, cancelled)

    monkeypatch.setattr(ReachReport, "summary", slow_summary)
    report = load_reach_report(GOLDEN)
    report = replace(report, rows=report.rows * BACKGROUND_SUMMARY_ROWS)
    dialog = ReachReportDialog(None)
    qtbot.addWidget(dialog)
    dialog.report = report
    large = list(range(len(report.rows)))
    dialog._show_impact_summary(large)
    qtbot.waitUntil(entered.is_set)
    assert dialog.cancel.isEnabled()
    dialog._show_impact_summary([0])
    qtbot.waitUntil(lambda: dialog.summary_job is None)
    assert dialog.impact_summary.text().startswith("Selected rows")
    entered.clear()
    dialog._show_impact_summary(large)
    qtbot.waitUntil(entered.is_set)
    dialog.cancel_operation()
    qtbot.waitUntil(lambda: dialog.summary_job is None)
    assert dialog.impact_summary.text() == "Summary cancelled."
    assert not dialog.cancel.isEnabled()


def test_large_selection_summary_returns_weighted_result(qtbot):
    report = load_reach_report(GOLDEN)
    report = replace(report, rows=report.rows * 600)
    dialog = ReachReportDialog(None)
    qtbot.addWidget(dialog)
    dialog.report = report
    dialog._show_impact_summary(list(range(len(report.rows))))
    qtbot.waitUntil(lambda: dialog.summary_job is None)
    assert "65.0%" in dialog.impact_summary.text()


def test_latest_large_summary_runs_after_cancelled_job(qtbot, monkeypatch):
    from preflop_advisor.reach_report import ReachReport

    original = ReachReport.summary
    entered = Event()
    calls = []

    def summary(self, indices=None, cancelled=lambda: False):
        calls.append(indices)
        if len(calls) == 1:
            entered.set()
            while not cancelled():
                sleep(0.005)
        return original(self, indices, cancelled)

    monkeypatch.setattr(ReachReport, "summary", summary)
    report = load_reach_report(GOLDEN)
    report = replace(report, rows=report.rows * 600)
    dialog = ReachReportDialog(None)
    qtbot.addWidget(dialog)
    dialog.report = report
    first, latest = list(range(1000)), list(range(1100))
    dialog._show_impact_summary(first)
    qtbot.waitUntil(entered.is_set)
    dialog._show_impact_summary(latest)
    qtbot.waitUntil(lambda: dialog.summary_job is None)
    assert calls == [first, latest]
    assert "Exposure 2200" in dialog.impact_summary.text()


@pytest.mark.parametrize("change", ["weight", "aggregate", "action", "duplicate", "blocker", "generation"])
def test_invalid_reports_are_refused(tmp_path, change):
    data = document()
    if change == "weight":
        data["rows"][0]["exposure"] = 2
    elif change == "aggregate":
        data["frequencies"] = [0.5, 0.5]
    elif change == "action":
        data["rows"][1]["identity"]["actions"].reverse()
    elif change == "duplicate":
        data["rows"][1]["identity"]["board"] = data["rows"][0]["identity"]["board"]
    elif change == "blocker":
        data["rows"][0]["identity"]["board"] = [0, 0, 2]
    else:
        data["mode"] = "next_card"
        for index, row in enumerate(data["rows"]):
            row["id"] = index + 3
            row["identity"]["board"] = [0, 1, 2, index + 3]
            row["identity"]["street"] = "turn"
            row["identity"]["tree"] = "same-tree"
    with pytest.raises(ValueError):
        load_reach_report(write_report(tmp_path, data))


def test_censored_and_zero_reach_remain_visible(tmp_path):
    data = document()
    data["rows"][0]["reach"] = 0
    data["rows"][0]["exposure"] = 0
    data["exposure"] = 3
    data["frequencies"] = [0.2, 0.8]
    data["censored_mass"] = 2
    data["expected_mass"] = 6
    data["censored"] = [{"id": "c", "board": [2, 3, 4], "target_mass": 2, "reason": "missing_record"}]
    data["censored_mass_by_reason"] = {"missing_record": 2}
    report = load_reach_report(write_report(tmp_path, data))
    assert report.rows[0]["exposure"] == 0
    assert report.document["censored_mass"] == 2
    assert report.document["ev"] is None
    assert report.coverage_by_reason() == {"censored": {"missing_record": 2}, "excluded": {}}


@pytest.mark.parametrize("breakdown", [{"wrong": 2}, {"missing_record": 1}, {"missing_record": -2}, None])
def test_censored_reason_breakdown_must_match_records(tmp_path, breakdown):
    data = document()
    data.update(censored_mass=2, expected_mass=6, censored_mass_by_reason=breakdown)
    data["censored"] = [{"id": "c", "board": [2, 3, 4], "target_mass": 2, "reason": "missing_record"}]
    with pytest.raises(ValueError, match="censored mass by reason"):
        load_reach_report(write_report(tmp_path, data))


def test_legacy_report_without_reason_breakdown_still_displays_reasons(tmp_path, qtbot):
    data = document()
    del data["censored_mass_by_reason"]
    data.update(censored_mass=2, expected_mass=6)
    data["censored"] = [{"id": "c", "board": [2, 3, 4], "target_mass": 2, "reason": "missing_record"}]
    dialog = ReachReportDialog(None, str(write_report(tmp_path, data)))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.report is not None, timeout=5000)
    dialog.show_coverage()
    assert '"missing_record" · 2' in dialog.detail.toPlainText()


def test_legacy_coverage_rejects_nonfinite_accurate_sum_on_load(tmp_path):
    from sys import float_info

    data = document()
    del data["censored_mass_by_reason"]
    data.update(censored_mass=float_info.max, expected_mass=float_info.max)
    data["censored"] = [
        {"id": str(i), "board": [3, 4, 5 + i], "target_mass": mass, "reason": "missing"}
        for i, mass in enumerate((float_info.max, 5e291, 5e291))
    ]
    with pytest.raises(ValueError, match="numeric sum"):
        load_reach_report(write_report(tmp_path, data))


def test_coverage_labels_escape_separators(tmp_path, qtbot):
    data = document()
    del data["censored_mass_by_reason"]
    data.update(censored_mass=2, expected_mass=6)
    data["censored"] = [{"id": "c", "board": [2, 3, 4], "target_mass": 2, "reason": "missing,\nother"}]
    dialog = ReachReportDialog(None, str(write_report(tmp_path, data)))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.report is not None, timeout=5000)
    dialog.show_coverage()
    assert '"missing,\\nother" · 2' in dialog.detail.toPlainText()


@pytest.mark.parametrize("reach, target, exposure", [(0, 1, 1e-14), (1e-100, 1e-300, 0), (1, 0, 1e-14)])
def test_tiny_mass_cannot_invent_or_erase_reach(tmp_path, reach, target, exposure):
    data = document()
    data["rows"][0].update(reach=reach, target_mass=target, exposure=exposure)
    with pytest.raises(ValueError, match="exposure"):
        load_reach_report(write_report(tmp_path, data))


@pytest.mark.parametrize("kind", ["censored", "excluded"])
def test_tiny_missing_mass_must_be_accounted_for(tmp_path, kind):
    data = document()
    data[kind] = [{"id": "missing", "board": [2, 3, 4], "target_mass": 1e-14, "reason": "missing_record"}]
    with pytest.raises(ValueError, match="mass"):
        load_reach_report(write_report(tmp_path, data))


@pytest.mark.parametrize(
    ("field", "row_values", "reported"),
    [
        ("frequencies", [1e-14, 1 - 1e-14], [0, 1 - 1e-14]),
        ("frequencies", [0, 1], [-1e-14, 1]),
        ("frequencies", [1, 0], [1 + 1e-13, 0]),
        ("ev", [1e-14, -1e-14], [0, -1e-14]),
        ("ev", [0, 0], [1e-14, 0]),
    ],
)
def test_aggregate_cannot_erase_or_invent_small_values(tmp_path, field, row_values, reported):
    data = document()
    for row in data["rows"]:
        row[field] = row_values
    data["ev"] = [0, 0]
    data[field] = reported
    with pytest.raises(ValueError, match="aggregate"):
        load_reach_report(write_report(tmp_path, data))


def test_aggregate_accepts_producer_rounding_for_cancelling_evs(tmp_path):
    from math import fsum

    data = document()
    for row, weight, value in zip(data["rows"], (0.1, 0.3), (3.0, -1.0), strict=True):
        row.update(target_mass=weight, exposure=weight, ev=[value, value])
    total = fsum(row["exposure"] for row in data["rows"])
    producer_ev = fsum(row["exposure"] * row["ev"][0] for row in data["rows"]) / total
    data.update(
        expected_mass=total,
        completed_mass=total,
        exposure=total,
        frequencies=[0.35, 0.65],
        ev=[producer_ev, producer_ev],
    )
    load_reach_report(write_report(tmp_path, data))


def test_aggregate_handles_large_integer_ev_products(tmp_path):
    data = document()
    weight, ev = 10**300, 10**300
    for row in data["rows"]:
        row.update(target_mass=weight, reach=1, exposure=weight, ev=[ev, ev])
    data.update(
        expected_mass=2 * weight,
        completed_mass=2 * weight,
        exposure=2 * weight,
        frequencies=[0.5, 0.5],
        ev=[ev, ev],
    )
    assert load_reach_report(write_report(tmp_path, data)).document["ev"] == [ev, ev]


def test_source_replacement_and_cancellation(tmp_path):
    path = write_report(tmp_path, document())
    report = load_reach_report(path)
    path.write_text("{}", encoding="utf-8")
    assert not report.unchanged()
    with pytest.raises(InterruptedError):
        load_reach_report(path, cancelled=lambda: True)


def test_large_report_read_can_be_cancelled_between_chunks(tmp_path):
    path = tmp_path / "large.json"
    path.write_bytes(GOLDEN.read_bytes() + b" " * (2 * 1024 * 1024))
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks == 2

    with pytest.raises(InterruptedError):
        load_reach_report(path, cancelled=cancelled)
    assert checks == 2


def test_report_size_limit_and_digest(tmp_path, monkeypatch):
    import hashlib

    from preflop_advisor import reach_report

    raw = GOLDEN.read_bytes()
    path = tmp_path / "report.json"
    path.write_bytes(raw)
    monkeypatch.setattr(reach_report, "MAX_BYTES", len(raw))
    assert load_reach_report(path).sha256 == hashlib.sha256(raw).hexdigest()
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="exceeds"):
        load_reach_report(path)


def test_board_change_filters_use_rank_and_suit():
    assert "paired board" in board_changes([0, 1, 13])
    assert "overcard" in board_changes([0, 1, 2, 3])
    assert "flush change" in board_changes([0, 1, 2, 3])
    assert "straight change" in board_changes([0, 1, 3, 4])


def test_straight_change_detects_new_windows_without_a_larger_global_count():
    # 2-3-5 already occupies one window. The river 7 creates a second
    # three-rank window with 5 and 8, without increasing the global maximum.
    assert "straight change" in board_changes([0, 1, 3, 6, 5])
    assert "straight change" in board_changes([0, 1, 4, 12])  # Ace completes a wheel draw.
    assert "straight change" not in board_changes([0, 1, 2, 8, 11])
    assert "straight change" not in board_changes([0, 1, 3, 6, 16])  # Repeated rank.


def test_exposure_weighted_summary_and_partial_ev_coverage(tmp_path):
    data = document()
    data["rows"][1]["ev"] = [2.0, 4.0]
    report = load_reach_report(write_report(tmp_path, data))
    summary = report.summary()
    assert dict(summary.frequencies) == pytest.approx({"check": 0.35, "bet:1pot": 0.65})
    assert summary.ev_coverage == pytest.approx(0.75)
    assert dict(summary.conditional_evs) == {"check": 2.0, "bet:1pot": 4.0}
    assert report.deviation_pp(0) == pytest.approx(45)
    assert report.deviation_pp(1) == pytest.approx(15)
    assert report.summary([1, 1]).exposure == 3
    assert report.summary([]).frequencies is None
    assert report.summary([0]).conditional_evs is None
    assert report.summary([0]).ev_coverage == 0


@pytest.mark.parametrize("field", ["target_mass", "ev", "aggregate"])
def test_unrepresentable_numbers_are_rejected_as_invalid_reports(tmp_path, field):
    data = document()
    if field == "target_mass":
        data["rows"][0]["target_mass"] = 10**400
    elif field == "ev":
        data["rows"][0]["ev"] = [10**400, 0]
    else:
        data["frequencies"] = [10**400, 0]
    with pytest.raises(ValueError):
        load_reach_report(write_report(tmp_path, data))


def test_overflowing_mass_sum_is_rejected(tmp_path):
    data = document()
    data["excluded_mass"] = {"first": 1e308, "second": 1e308}
    with pytest.raises(ValueError, match="numeric sum"):
        load_reach_report(write_report(tmp_path, data))


def test_weighted_ev_avoids_overflow_in_intermediate_products(tmp_path):
    data = document()
    for row in data["rows"]:
        row["ev"] = [1e308, 1e308]
    data["ev"] = [1e308, 1e308]
    report = load_reach_report(write_report(tmp_path, data))
    assert dict(report.summary().conditional_evs) == {"check": 1e308, "bet:1pot": 1e308}


@pytest.mark.parametrize(("weight", "positive", "negative"), [(10, 1e10, -1e9), (5, 5242880, -1048576)])
def test_opposing_evs_preserve_a_zero_weighted_mean(tmp_path, weight, positive, negative):
    data = document()
    data["rows"][1].update(target_mass=weight, exposure=weight)
    data["rows"][0]["ev"] = [positive, positive]
    data["rows"][1]["ev"] = [negative, negative]
    data.update(
        expected_mass=weight + 1,
        completed_mass=weight + 1,
        exposure=weight + 1,
        frequencies=[(0.8 + weight * 0.2) / (weight + 1), (0.2 + weight * 0.8) / (weight + 1)],
        ev=[0, 0],
    )
    report = load_reach_report(write_report(tmp_path, data))
    assert dict(report.summary().conditional_evs) == {"check": 0, "bet:1pot": 0}


def test_selected_maximum_evs_remain_representable():
    from sys import float_info

    from preflop_advisor.reach_report import _summarize_rows

    rows = tuple(
        {"exposure": weight, "ev": [value], "frequencies": [1], "identity": {"actions": ["check"]}}
        for weight, value in ((3, float_info.max), (2**-52, float_info.max), (3, 0))
    )
    summary = _summarize_rows(rows[:2])
    assert dict(summary.conditional_evs) == {"check": float_info.max}


def test_export_distinguishes_selected_evidence_from_full_report(tmp_path):
    data = document()
    data["rows"][1]["ev"] = [2.0, 4.0]
    report = load_reach_report(write_report(tmp_path, data))
    selection = report.selection([1, 1])
    assert selection["assumptions"]["frequencies"][1] == pytest.approx(0.65)
    assert selection["selected_summary"] == {
        "scope": "selected_rows",
        "exposure": 3,
        "frequencies": {"check": 0.2, "bet:1pot": 0.8},
        "ev_coverage": 1,
        "conditional_evs": {"check": 2.0, "bet:1pot": 4.0},
    }
    assert report.selection([0])["selected_summary"]["conditional_evs"] is None
    assert report.selection([0, 1])["selected_summary"]["ev_coverage"] == pytest.approx(0.75)
    assert report.selection([])["selected_summary"]["frequencies"] is None


@pytest.mark.parametrize("indices", [[-1], [2], [True]])
def test_export_rejects_invalid_source_indices(indices):
    with pytest.raises(ValueError, match="source row index"):
        load_reach_report(GOLDEN).selection(indices)


@pytest.mark.parametrize("index", [-1, 2, True, 1.0, "1", None])
def test_all_evidence_queries_reject_invalid_source_indices(index):
    report = load_reach_report(GOLDEN)
    with pytest.raises(ValueError, match="source row index"):
        report.summary([index])
    with pytest.raises(ValueError, match="source row index"):
        report.deviation_pp(index)
    with pytest.raises(ValueError, match="source row index"):
        report.selection([index])


def test_zero_exposure_has_no_comparison_or_ev_coverage(tmp_path):
    data = document()
    data["rows"][0].update(target_mass=0, exposure=0)
    data["completed_mass"] = data["expected_mass"] = 3
    data["exposure"] = 3
    data["frequencies"] = data["rows"][1]["frequencies"]
    report = load_reach_report(write_report(tmp_path, data))
    assert report.deviation_pp(0) is None
    assert report.summary([0]).ev_coverage is None


def test_impact_column_sorts_numerically_and_selection_updates_summary(tmp_path, qtbot):
    from preflop_advisor.reach_report_dialog import HEADERS

    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None, timeout=5000)
    assert "65.0%" in dialog.impact_summary.text()
    dialog.table.sortByColumn(len(HEADERS) - 1, Qt.SortOrder.DescendingOrder)
    assert dialog.proxy is not None
    index = dialog.proxy.index(0, 0)
    assert dialog.proxy.mapToSource(index).row() == 0
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    assert "Selected rows" in dialog.impact_summary.text()
    assert "20.0%" in dialog.impact_summary.text()


def test_view_sort_filter_and_selection_keep_original_identity(qtbot):
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None, timeout=5000)
    assert dialog.proxy is not None
    dialog.table.sortByColumn(7, Qt.SortOrder.AscendingOrder)
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    indices = dialog.selected_indices()
    assert dialog.report.rows[indices[0]]["id"] == "a"
    dialog.search.setText("tree-b")
    assert dialog.proxy.rowCount() == 0
    dialog.search.setText("check")
    assert dialog.proxy.rowCount() == 2
    assert dialog.detail.isReadOnly()


def test_filtered_summary_and_keyboard_inspection_keep_source_identity(qtbot, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from preflop_advisor.reach_report_dialog import ReachRowDialog

    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.proxy is not None
    dialog.search.setText("paired board")
    assert "Visible rows" in dialog.impact_summary.text()
    assert "80.0%" in dialog.impact_summary.text()
    dialog.search.setText("no such board")
    assert "Visible rows" in dialog.impact_summary.text()
    assert "Unavailable" in dialog.impact_summary.text()
    assert not dialog.inspect.isEnabled()
    dialog.search.setText("paired board")
    index = dialog.proxy.index(0, 0)
    dialog.table.selectionModel().select(
        index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
    )
    assert dialog.inspect.isEnabled()
    assert "Selected rows" in dialog.impact_summary.text()
    opened = []

    def execute(window):
        assert isinstance(window, ReachRowDialog)
        opened.append(window.windowTitle())
        return 0

    monkeypatch.setattr(QDialog, "exec", execute)
    dialog.show()
    dialog.inspect.setFocus()
    qtbot.keyClick(dialog.inspect, Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: dialog.inspect_job is None, timeout=5000)
    assert opened == ["Covered decision · b"]
    assert dialog.selected_indices() == [1]


def test_exact_line_and_declared_texture_filters_follow_the_loaded_report(tmp_path, qtbot):
    data = document()
    data["rows"][0]["textures"] = ["dry", "rainbow"]
    data["rows"][1]["textures"] = ["paired"]
    path = write_report(tmp_path, data)
    dialog = ReachReportDialog(None, str(path))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.proxy is not None
    assert dialog.line.count() == 2
    assert dialog.texture.count() == 4
    dialog.line.setCurrentIndex(1)
    dialog.texture.setCurrentIndex(dialog.texture.findData("dry"))
    assert dialog.proxy.rowCount() == 1
    assert dialog.proxy.mapToSource(dialog.proxy.index(0, 0)).row() == 0
    dialog.texture.setCurrentIndex(dialog.texture.findData("paired"))
    assert dialog.proxy.rowCount() == 1
    assert dialog.proxy.mapToSource(dialog.proxy.index(0, 0)).row() == 1

    data["rows"][0]["textures"] = ["new texture"]
    data["rows"][1]["textures"] = []
    path.write_text(json.dumps(data), encoding="utf-8")
    dialog.load(str(path))
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.texture.currentIndex() == 0
    assert dialog.texture.findData("dry") == -1
    assert dialog.texture.findData("new texture") != -1
    assert dialog.proxy is not None and dialog.proxy.rowCount() == 2


@pytest.mark.parametrize("mode", ["next_card", "ordered_runout"])
def test_coverage_targets_must_match_the_report_parent_and_cards(tmp_path, mode):
    data = document()
    data["mode"] = mode
    for index, row in enumerate(data["rows"]):
        identity = row["identity"]
        identity.update(tree="same", generation="same", street="river")
        identity["board"] = [0, 1, 2, 3, 4 + index]
        row["id"] = 4 + index if mode == "next_card" else [3, 4 + index]
    data["censored_mass"] = 1
    data["expected_mass"] = 5
    board = [5, 6, 7, 8, 9]
    key = 9 if mode == "next_card" else [8, 9]
    data["censored"] = [{"id": key, "board": board, "target_mass": 1, "reason": "missing"}]
    data["censored_mass_by_reason"] = {"missing": 1}
    with pytest.raises(ValueError, match="parent"):
        load_reach_report(write_report(tmp_path, data))
    data["censored"][0]["board"] = [0, 1, 2, 3, 9]
    data["censored"][0]["id"] = 42
    with pytest.raises(ValueError, match="match"):
        load_reach_report(write_report(tmp_path, data))
    data["censored"][0]["id"] = 9 if mode == "next_card" else [3, 9]
    assert load_reach_report(write_report(tmp_path, data)).document["censored_mass"] == 1


def test_export_cannot_replace_the_source_report(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    path = write_report(tmp_path, document())
    original = path.read_bytes()
    dialog = ReachReportDialog(None, str(path))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    monkeypatch.setattr(dialog, "selected_indices", lambda: [0])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    dialog.export_selected()
    qtbot.waitUntil(lambda: dialog.export_job is None, timeout=5000)
    assert path.read_bytes() == original
    assert "source report" in dialog.status.text()


def test_export_runs_in_background_and_preserves_selection(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.report is not None, timeout=5000)
    destination = tmp_path / "selection.json"
    monkeypatch.setattr(dialog, "selected_indices", lambda: [1])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    dialog.export_selected()
    qtbot.waitUntil(lambda: dialog.export_job is None, timeout=5000)
    exported = json.loads(destination.read_text())
    assert exported["rows"][0]["id"] == "b"
    assert not exported["certified"]
    assert dialog.status.text() == "Selection exported."


def test_cancelled_or_changed_export_never_publishes(tmp_path, monkeypatch):
    from preflop_advisor.reach_report import ReachReport
    from preflop_advisor.reach_report_dialog import _write_reach_selection

    report = load_reach_report(GOLDEN)
    destination = tmp_path / "selection.json"
    destination.write_text("existing")
    with pytest.raises(InterruptedError):
        _write_reach_selection(report, str(destination), [0], lambda: True)
    calls = 0

    def unchanged(_report, _cancelled):
        nonlocal calls
        calls += 1
        return calls == 1

    monkeypatch.setattr(ReachReport, "unchanged", unchanged)
    with pytest.raises(ValueError, match="Source changed"):
        _write_reach_selection(report, str(destination), [0], lambda: False)
    assert destination.read_text() == "existing"
    assert list(tmp_path.iterdir()) == [destination]


def test_reach_export_cannot_replace_a_publication(tmp_path):
    from preflop_advisor.reach_report_dialog import _write_reach_selection
    from preflop_advisor.strategy_generation import GenerationError, pin_current_generation, publish_generation

    source = tmp_path / "source"
    source.mkdir()
    (source / "0.rng").write_text("range", encoding="utf-8")
    repository = tmp_path / "repository"
    publish_generation(
        source, repository, context={"game": "PLO"}, provenance={"format": "synthetic", "source": "test"}
    )
    generation = pin_current_generation(repository)
    destination = generation.directory / "generation.json"
    before = destination.read_bytes()
    with pytest.raises(GenerationError, match="publication"):
        _write_reach_selection(load_reach_report(GOLDEN), str(destination), [0], lambda: False)
    assert destination.read_bytes() == before


def test_view_shows_conditional_evs_and_utility_without_inventing_missing_values(tmp_path, qtbot):
    data = document()
    data["rows"][0]["ev"] = [1, 2]
    path = write_report(tmp_path, data)
    dialog = ReachReportDialog(None, str(path))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.model is not None, timeout=5000)
    model = dialog.model
    assert model is not None
    assert model.data(model.index(0, 10)) == "check 1 / bet:1pot 2"
    assert model.data(model.index(0, 11)) == "net_chips"
    assert model.data(model.index(1, 10)) == "Unavailable"


def test_failed_replacement_cannot_export_the_previous_report(tmp_path, qtbot):
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.report is not None, timeout=5000)
    assert dialog.proxy is not None
    dialog.table.selectRow(0)
    assert dialog.export.isEnabled()
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{}", encoding="utf-8")
    dialog.load(str(invalid))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert dialog.report is None
    assert dialog.proxy is None
    assert not dialog.export.isEnabled()
    assert not dialog.coverage.isEnabled()
    assert "unavailable" in dialog.status.text()


def test_keyboard_inspection_uses_sorted_source_identity_and_returns_to_selection(qtbot, monkeypatch):
    from preflop_advisor.reach_report_dialog import ReachRowDialog

    opened = []

    def capture(dialog):
        dialog.raw_toggle.click()
        opened.append(json.loads(dialog.details.toPlainText()))
        assert dialog.details.isReadOnly()
        return 0

    monkeypatch.setattr(ReachRowDialog, "exec", capture)
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.job is None and dialog.proxy is not None, timeout=5000)
    dialog.table.sortByColumn(7, Qt.SortOrder.DescendingOrder)
    dialog.table.selectRow(0)
    dialog.table.setCurrentIndex(dialog.proxy.index(0, 0))
    before = dialog.selected_indices()
    dialog.table.setFocus()
    qtbot.keyClick(dialog.table, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.inspect_job is None, timeout=5000)
    assert len(opened) == 1
    assert opened[0]["rows"] == [dialog.report.rows[before[0]]]
    assert opened[0]["source_sha256"] == dialog.report.sha256
    assert opened[0]["certified"] is False
    assert dialog.selected_indices() == before


def test_inspection_rejects_replaced_source_without_losing_selection(tmp_path, qtbot, monkeypatch):
    from preflop_advisor.reach_report_dialog import ReachRowDialog

    path = write_report(tmp_path, document())
    dialog = ReachReportDialog(None, str(path))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.proxy is not None, timeout=5000)
    dialog.table.selectRow(0)
    selected = dialog.selected_indices()
    assert selected
    opened = []
    monkeypatch.setattr(ReachRowDialog, "exec", lambda window: opened.append(window))
    path.write_text("replacement", encoding="utf-8")
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.inspect_job is None, timeout=5000)
    assert not opened
    assert "Source changed" in dialog.status.text()
    assert dialog.selected_indices() == selected


def test_inspection_can_be_cancelled_before_opening(qtbot, monkeypatch):
    from preflop_advisor.reach_report import ReachReport
    from preflop_advisor.reach_report_dialog import ReachRowDialog

    started = Event()
    release = Event()
    opened = []

    def verify(_report, cancelled):
        started.set()
        assert release.wait(timeout=5)
        if cancelled():
            raise InterruptedError()
        return True

    monkeypatch.setattr(ReachReport, "unchanged", verify)
    monkeypatch.setattr(ReachRowDialog, "exec", lambda window: opened.append(window))
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.proxy is not None, timeout=5000)
    dialog.table.selectRow(0)
    dialog.inspect_selected()
    qtbot.waitUntil(started.is_set, timeout=5000)
    dialog.cancel_operation()
    release.set()
    qtbot.waitUntil(lambda: dialog.inspect_job is None, timeout=5000)
    assert not opened
    assert "cancelled" in dialog.status.text()


@pytest.mark.parametrize("with_ev", [False, True])
def test_covered_decision_displays_actions_and_evidence(qtbot, with_ev):
    from dataclasses import replace

    from preflop_advisor.reach_report_dialog import ReachRowDialog

    report = load_reach_report(GOLDEN)
    if with_ev:
        row = dict(report.rows[0], ev=[-1.25, 2.5])
        report = replace(report, rows=(row, *report.rows[1:]))
    dialog = ReachRowDialog(report, 0, None)
    qtbot.addWidget(dialog)
    dialog.show()
    row = report.rows[0]
    assert dialog.action_table.rowCount() == len(row["identity"]["actions"])
    assert dialog.action_table.item(1, 0).text() == "bet:1pot"
    assert dialog.action_table.item(1, 1).text() == "20.00%"
    assert dialog.action_table.item(1, 2).text() == ("2.5" if with_ev else "Unavailable")
    assert dialog.details.isHidden()
    assert not dialog.details.toPlainText()
    dialog.raw_toggle.click()
    assert not dialog.details.isHidden()
    assert json.loads(dialog.details.toPlainText())["rows"] == [row]
    dialog.raw_toggle.click()
    assert dialog.details.isHidden()


def test_inspection_does_not_serialize_other_rows_or_coverage(qtbot, monkeypatch):
    from preflop_advisor.reach_report import ReachReport
    from preflop_advisor.reach_report_dialog import ReachRowDialog

    report = load_reach_report(GOLDEN)
    report = replace(report, document=report.document | {"censored": [{"private": "unrelated"}] * 10000})
    monkeypatch.setattr(ReachReport, "selection", lambda *_: pytest.fail("full selection built for preview"))
    dialog = ReachRowDialog(report, 0, None)
    qtbot.addWidget(dialog)
    assert not dialog.details.toPlainText()
    dialog.raw_toggle.click()
    details = json.loads(dialog.details.toPlainText())
    assert details["rows"] == [report.rows[0]]
    assert "unrelated" not in dialog.details.toPlainText()


def test_inspection_truncates_oversized_raw_row(qtbot):
    from preflop_advisor.reach_report_dialog import MAX_INSPECTION_CHARACTERS, ReachRowDialog

    report = load_reach_report(GOLDEN)
    row = report.rows[0] | {"extra": "x" * (MAX_INSPECTION_CHARACTERS * 2)}
    dialog = ReachRowDialog(replace(report, rows=(row,)), 0, None)
    qtbot.addWidget(dialog)
    dialog.raw_toggle.click()
    assert "Preview truncated" in dialog.details.toPlainText()
    assert len(dialog.details.toPlainText()) < MAX_INSPECTION_CHARACTERS + 100


def test_report_rejects_retargeted_selected_symlink(tmp_path):
    original = write_report(tmp_path, document())
    other = tmp_path / "other.json"
    other.write_bytes(original.read_bytes())
    selected = tmp_path / "selected.json"
    selected.symlink_to(original)
    report = load_reach_report(selected)
    assert report.unchanged()
    selected.unlink()
    selected.symlink_to(other)
    assert not report.unchanged()


def test_export_and_inspection_cannot_overlap(qtbot, monkeypatch):
    started, release = Event(), Event()

    def verify(_report, _cancelled):
        started.set()
        assert release.wait(timeout=5)
        return False

    from preflop_advisor.reach_report import ReachReport

    monkeypatch.setattr(ReachReport, "unchanged", verify)
    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.job is None and dialog.proxy is not None, timeout=5000)
    dialog.table.selectRow(0)
    try:
        dialog.inspect_selected()
        qtbot.waitUntil(started.is_set, timeout=5000)
        assert not dialog.open_button.isEnabled()
        assert not dialog.export.isEnabled()
        dialog.export_selected()
        assert dialog.export_job is None
    finally:
        release.set()
        qtbot.waitUntil(lambda: dialog.inspect_job is None, timeout=5000)
    assert dialog.open_button.isEnabled() and dialog.export.isEnabled()


def test_flop_family_ignores_card_order_and_suit_names():
    from preflop_advisor.reach_report import flop_family

    assert flop_family([12, 11, 24]) == flop_family([37, 25, 24])
    assert flop_family([12, 11, 24]) != flop_family([12, 11, 10])
    assert flop_family([12, 25, 11]) != flop_family([12, 25, 37])
    assert flop_family([12, 11, 24, 0]) == flop_family([12, 11, 24])


def test_flop_family_filter_preserves_independent_job_identity(tmp_path, qtbot):
    from preflop_advisor.reach_report import flop_family

    data = document()
    path = write_report(tmp_path, data)
    dialog = ReachReportDialog(None, str(path))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.family.isEnabled()
    family = flop_family(data["rows"][1]["identity"]["board"])
    dialog.family.setCurrentIndex(dialog.family.findData(family))
    assert dialog.proxy is not None and dialog.proxy.rowCount() == 1
    source = dialog.proxy.mapToSource(dialog.proxy.index(0, 0)).row()
    assert dialog.report.rows[source]["id"] == "b"

    data["mode"] = "next_card"
    for index, row in enumerate(data["rows"]):
        row["identity"].update(tree="same", generation="same", street="turn", board=[0, 1, 2, 4 + index])
        row["id"] = 4 + index
    path = write_report(tmp_path, data)
    dialog.load(str(path))
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert not dialog.family.isEnabled()
    assert dialog.family.currentData() == ""
    assert dialog.proxy is not None and dialog.proxy.rowCount() == 2


def test_reference_deltas_are_signed_and_require_positive_exposure():
    report = load_reach_report(GOLDEN)
    assert dict(report.reference_deltas(1, 0)) == pytest.approx({"check": -60, "bet:1pot": 60})
    assert dict(report.reference_deltas(0, 0)) == pytest.approx({"check": 0, "bet:1pot": 0})
    rows = (report.rows[0] | {"exposure": 0}, report.rows[1])
    zero = replace(report, rows=rows)
    assert zero.reference_deltas(1, 0) is None
    assert zero.reference_deltas(0, 1) is None
    with pytest.raises(ValueError, match="index"):
        report.reference_deltas(0, -1)


def test_reference_selection_survives_sort_and_filter_but_resets_on_load(tmp_path, qtbot):
    from preflop_advisor.reach_report_dialog import HEADERS

    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.proxy is not None and dialog.model is not None
    selection = dialog.table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
    index = dialog.proxy.mapFromSource(dialog.model.index(0, 0))
    selection.select(index, flags)
    assert dialog.use_reference.isEnabled()
    dialog.use_reference.click()
    assert dialog.model.reference == 0
    assert dialog.clear_reference.isEnabled()
    delta_column = len(HEADERS) - 1
    dialog.table.sortByColumn(delta_column, Qt.SortOrder.DescendingOrder)
    index = dialog.proxy.mapFromSource(dialog.model.index(1, 0))
    selection.select(index, flags)
    assert "Reference a" in dialog.comparison.text()
    assert "bet:1pot +60.00 pp" in dialog.comparison.text()
    assert dialog.model.data(dialog.model.index(1, delta_column), Qt.ItemDataRole.UserRole) == pytest.approx(60)
    dialog.search.setText("tree-b")
    assert dialog.model.reference == 0
    dialog.clear_reference.click()
    assert dialog.model.reference is None
    dialog.search.clear()
    selection.select(dialog.proxy.mapFromSource(dialog.model.index(0, 0)), flags)
    dialog.use_reference.click()
    dialog.load(str(write_report(tmp_path, document())))
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.model is not None and dialog.model.reference is None
    assert not dialog.clear_reference.isEnabled()


def test_selection_exports_comparison_reference_and_signed_changes(tmp_path):
    from preflop_advisor.reach_report_dialog import _write_reach_selection

    report = load_reach_report(GOLDEN)
    output = tmp_path / "comparison.json"
    _write_reach_selection(report, str(output), [1, 1], lambda: False, reference=0)
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["source_sha256"] == report.sha256
    assert [row["id"] for row in document["rows"]] == ["b"]
    assert document["comparison"]["reference_row"]["id"] == "a"
    assert document["comparison"]["selected_changes"][0]["action_deltas_pp"] == pytest.approx(
        {"check": -60, "bet:1pot": 60}
    )
    assert "comparison" not in report.selection([1])
    previous = output.read_bytes()
    with pytest.raises(ValueError, match="index"):
        _write_reach_selection(report, str(output), [1], lambda: False, reference=-1)
    assert output.read_bytes() == previous


def test_comparison_export_captures_ui_reference(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    dialog = ReachReportDialog(None, str(GOLDEN))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
    assert dialog.model is not None and dialog.proxy is not None
    selection = dialog.table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
    selection.select(dialog.proxy.mapFromSource(dialog.model.index(0, 0)), flags)
    dialog.use_reference.click()
    selection.select(dialog.proxy.mapFromSource(dialog.model.index(1, 0)), flags)
    output = tmp_path / "comparison.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(output), ""))
    dialog.export_selected()
    qtbot.waitUntil(lambda: dialog.export_job is None, timeout=5000)
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["comparison"]["reference_row"]["id"] == "a"
    assert document["comparison"]["selected_changes"][0]["id"] == "b"
