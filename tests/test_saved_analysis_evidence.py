"""Catalog evidence stays explicit and survives a configuration round trip."""

import os
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.native_pilot import ORACLE_SOURCE_SHA256
from preflop_advisor.poker_eval_analysis import inspect_analysis_jsonl
from preflop_advisor.reach_report import load_reach_report
from preflop_advisor.saved_analysis_catalog import (
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_inspection,
    saved_from_reach,
)
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .test_poker_eval_analysis import producer_eligibility, row, write_rows

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"
NATIVE = Path(__file__).parent / "fixtures/poker-eval/plo4_profile_native_v1.jsonl"


def test_native_pilot_evidence_survives_catalogue_restart_without_grading(tmp_path, qtbot):
    artifact = tmp_path / "copied.jsonl"
    artifact.write_bytes(NATIVE.read_bytes())
    entry = saved_from_inspection(inspect_analysis_jsonl(artifact))
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    save_analysis(LayeredConfig(preset, user), entry)
    config = LayeredConfig(preset, user)
    (restored,) = saved_analyses(config)
    assert restored.evidence["Independent oracle SHA-256"] == ORACLE_SOURCE_SHA256
    assert "independent PLO4 enumeration" in restored.evidence["Independent display"]
    assert "unverified" in restored.evidence["Independent weighted summary"]
    assert "unsupported" in restored.evidence["Independent economic grading"]
    assert "single row" in restored.evidence["Independent tree navigation"]
    assert restored.evidence["Economic grading"] == "Unavailable"
    assert restored.evidence["Tree navigation"] == "Unavailable"
    assert filter_analyses([restored], {"evidence:Independent oracle SHA-256": ORACLE_SOURCE_SHA256}) == [restored]
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    assert "Independent display" in dialog.details.toPlainText()


def test_reach_evidence_is_searchable_and_persisted(tmp_path, qtbot):
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    entry = saved_from_reach(load_reach_report(GOLDEN))
    save_analysis(config, entry)
    (restored,) = saved_analyses(LayeredConfig(preset, user))
    assert restored == entry
    assert restored.evidence["Generation count"] == 2
    assert restored.evidence["Expected mass"] == 4
    assert "average-a" in restored.searchable()
    assert restored.file_date.lower() in restored.searchable()
    assert "Quality target: Unknown" in restored.details()
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    assert restored.source_sha256 in dialog.details.toPlainText()
    assert dialog.details.isReadOnly()


def test_jsonl_evidence_does_not_infer_capabilities(tmp_path):
    path = write_rows(tmp_path, [row(0, eligibility=producer_eligibility(display=False))])
    entry = saved_from_inspection(inspect_analysis_jsonl(path))
    assert entry.evidence["Producer display"] == "Refused"
    assert entry.evidence["Economic grading"] == "Unavailable"
    assert entry.evidence["Tree navigation"] == "Unavailable"
    assert "Independent display" not in entry.evidence
    assert "Unknown" in entry.details()


@pytest.mark.parametrize("verified", [True, False])
def test_ev_provenance_is_visible_without_enabling_grading(tmp_path, verified):
    from preflop_advisor.analytics_panel import AnalyticsPanel

    from .test_poker_eval_analysis import exact_reach_row

    item = exact_reach_row(0, "0x000000000000000f", 0.5, [1.0, 0.0, 0.0], with_ev=True)
    item["ev_source_digest_verified"] = verified
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    entry = saved_from_inspection(inspection)
    expected = "Producer verified" if verified else "Producer unverified"
    assert entry.evidence["EV source digest"] == expected
    assert entry.evidence["EV binding"] == "bound_to_source_context_and_actions"
    assert entry.evidence["EV provenance SHA-256"] == item["conditional_action_ev_provenance_sha256"]
    assert entry.evidence["Economic grading"] == "Unavailable"
    lines = AnalyticsPanel.strategy_analysis_metadata_lines(inspection, inspection.weighted_summary())
    assert any(expected.lower() in line for line in lines)
    assert not inspection.trainer_compatible


@pytest.mark.parametrize("kind", ["jsonl", "reach"])
def test_index_rejects_replaced_bytes_even_with_same_size_and_timestamp(tmp_path, kind):
    if kind == "jsonl":
        path = Path(write_rows(tmp_path, [row(0)]))
        inspection = inspect_analysis_jsonl(path)
        save = lambda: saved_from_inspection(inspection)
    else:
        path = tmp_path / "reach.json"
        path.write_bytes(GOLDEN.read_bytes())
        report = load_reach_report(path)
        save = lambda: saved_from_reach(report)
    original = path.stat()
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    with pytest.raises(ValueError, match="changed during indexing"):
        save()


def test_location_verification_can_be_cancelled(tmp_path):
    path = write_rows(tmp_path, [row(0)])
    inspection = inspect_analysis_jsonl(path)
    with pytest.raises(InterruptedError):
        saved_from_inspection(inspection, cancelled=lambda: True)
