"""An interrupted catalogue index must never be published to the UI."""

import pytest
from PySide6.QtWidgets import QDialog

from preflop_advisor import saved_analysis_dialog as catalog_ui


@pytest.mark.parametrize("kind", ["reach", "analysis"])
@pytest.mark.parametrize("cancel_during_verification", [False, True])
def test_index_checks_cancellation_after_final_verification(
    tmp_path, qtbot, monkeypatch, kind, cancel_during_verification
):
    parent = QDialog()
    qtbot.addWidget(parent)
    path = tmp_path / ("report.json" if kind == "reach" else "report.jsonl")
    job = catalog_ui.AnalysisIndexJob(str(path), parent)
    cancelled = False
    completed = []
    job.completed.connect(lambda entry, result: completed.append((entry, result)))
    monkeypatch.setattr(job, "isInterruptionRequested", lambda: cancelled)
    monkeypatch.setattr(catalog_ui, "load_reach_report", lambda *args, **kwargs: object())
    monkeypatch.setattr(catalog_ui, "inspect_analysis_jsonl", lambda *args, **kwargs: object())
    monkeypatch.setattr(catalog_ui, "is_preflop_ev", lambda path: False)

    def verify(*args, **kwargs):
        nonlocal cancelled
        cancelled = cancel_during_verification
        return "indexed entry"

    monkeypatch.setattr(catalog_ui, "saved_from_reach" if kind == "reach" else "saved_from_inspection", verify)
    job.run()
    assert completed == ([] if cancel_during_verification else [("indexed entry", () if kind == "reach" else None)])
