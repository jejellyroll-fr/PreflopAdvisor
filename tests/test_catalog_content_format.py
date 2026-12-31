"""Catalog format detection must preserve valid reports with nonstandard names."""

import json
import shutil
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from preflop_advisor.saved_analysis_dialog import AnalysisIndexJob

from .test_poker_eval_analysis import row

FIXTURES = Path(__file__).parent / "fixtures/poker-eval"


@pytest.mark.parametrize("kind", ["analysis", "preflop_ev", "reach"])
def test_catalog_recognizes_report_content_named_json(tmp_path, qtbot, kind):
    path = tmp_path / "renamed.json"
    if kind == "analysis":
        path.write_text(json.dumps(row(0)) + "\n" + json.dumps(row(1)) + "\n", encoding="utf-8")
    elif kind == "preflop_ev":
        shutil.copyfile(FIXTURES / "preflop-ev-v1/holdem-seed42.jsonl", path)
    else:
        shutil.copyfile(FIXTURES / "reach/flop-jobs-v1.json", path)
    parent = QDialog()
    qtbot.addWidget(parent)
    job = AnalysisIndexJob(str(path), parent)
    completed, errors = [], []
    job.completed.connect(lambda entry, result: completed.append(entry))
    job.failed.connect(errors.append)
    job.run()
    assert not errors
    assert len(completed) == 1
    assert (
        completed[0].kind
        == {
            "analysis": "partial analysis report",
            "preflop_ev": "preflop EV diagnostics",
            "reach": "reach report",
        }[kind]
    )
