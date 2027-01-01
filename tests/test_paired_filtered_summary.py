"""Filtered paired evidence uses the same rows as the visible table."""

import json
from pathlib import Path

import pytest

from preflop_advisor.paired_reach import load_paired_reach, paired_selection_summary
from preflop_advisor.paired_reach_dialog import (
    PairedFilteredExportJob,
    PairedFilters,
    PairedReachDialog,
    PairedSummaryJob,
    write_paired_selection,
)

SOURCE = Path(__file__).parent / "fixtures/poker-eval/paired-reach-upstream/output-common-baseline-ev.json"


@pytest.mark.parametrize("actor,search,distance", [(None, "", None), (0, "", None), (1, "", 0.1),
                                                     (None, "missing board", None), (None, "", -1.0)])
def test_filtered_summary_matches_proxy_and_export(qtbot, tmp_path, actor, search, distance):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(SOURCE))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert dialog.proxy and dialog.model and dialog.report
    filters = PairedFilters(actor=actor, search=search, distance=distance)
    dialog.proxy.update_filters(actor, "", search, None, distance)
    visible = [dialog.proxy.mapToSource(dialog.proxy.index(i, 0)).row() for i in range(dialog.proxy.rowCount())]
    indices = filters.indices(dialog.report, lambda: False)
    assert sorted(visible) == indices
    dialog.summarize_filtered_rows()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert f"Filtered rows · {len(indices)} decisions" in dialog.selection_summary.text()
    target = tmp_path / "filtered.json"
    job = PairedFilteredExportJob(dialog, str(target), dialog.report, filters)
    dialog.start_job(job)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    exported = json.loads(target.read_text())
    assert exported["selection_scope"]["kind"] == "filtered_rows"
    expected = paired_selection_summary(dialog.report, indices)
    expected["scope"] = "filtered_rows"
    assert exported["selected_summary"] == expected
    assert exported["rows"] == [dialog.report.rows[i] for i in indices]


def test_filtered_export_refuses_changed_source_and_cancel(tmp_path):
    source = tmp_path / "source.json"
    source.write_bytes(SOURCE.read_bytes())
    report = load_paired_reach(source)
    filters = PairedFilters()
    with pytest.raises(InterruptedError):
        filters.indices(report, lambda: True)
    source.write_text("changed")
    target = tmp_path / "out.json"
    with pytest.raises(ValueError, match="Source changed"):
        write_paired_selection(report, str(target), [0], lambda: False, filters=filters)
    assert not target.exists()


def test_filter_changes_invalidate_summary_and_ignore_late_result(qtbot):
    dialog = PairedReachDialog(None)
    qtbot.addWidget(dialog)
    dialog.load(str(SOURCE))
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    dialog.summarize_filtered_rows()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "Filtered rows" in dialog.selection_summary.text()
    dialog.search.setText("no such board")
    assert not dialog.selection_summary.text()
    dialog._summary_filters = PairedFilters()
    dialog.start_job(PairedSummaryJob(dialog, dialog.report, filters=PairedFilters()))
    dialog.summary_ready(paired_selection_summary(dialog.report, [0]))
    assert not dialog.selection_summary.text()
    dialog.cancel_job()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
