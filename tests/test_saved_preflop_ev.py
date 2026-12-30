"""Saved preflop EV reports retain diagnostic-only capabilities across restarts."""

import json
import shutil
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.preflop_ev_diagnostics import inspect_preflop_ev
from preflop_advisor.preflop_ev_dialog import PreflopEVDialog
from preflop_advisor.saved_analysis_catalog import saved_analyses, saved_from_preflop_ev
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

FIXTURE = Path(__file__).parent / "fixtures/poker-eval/preflop-ev-v1/holdem-seed42.jsonl"


def test_saved_ev_is_read_only_and_relocation_requires_same_bytes(tmp_path, qtbot, monkeypatch):
    original, moved, changed = (tmp_path / name for name in ("original.jsonl", "moved.jsonl", "changed.jsonl"))
    shutil.copyfile(FIXTURE, original)
    shutil.copyfile(FIXTURE, moved)
    changed.write_text("\n".join(json.dumps(json.loads(line)) for line in FIXTURE.read_text().splitlines()) + "\n")
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.start_scan(str(original), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (entry,) = saved_analyses(LayeredConfig(preset, user))
    assert entry.kind == "preflop EV diagnostics"
    assert entry.source_sha256 == entry.policy_hash == entry.context_hash == ""
    assert entry.evidence["Economic grading"] == entry.evidence["Tree navigation"] == "Unavailable"
    dialog.table.selectRow(0)
    assert not dialog.explore.isEnabled()
    opened = []
    monkeypatch.setattr(PreflopEVDialog, "exec", lambda preview: opened.append(preview))
    dialog.inspect_selected()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert len(opened) == 1 and opened[0].report.sha256 == entry.artifact_sha256
    original.unlink()
    dialog.start_scan(str(changed), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert "differs" in dialog.status.text()
    assert saved_analyses(LayeredConfig(preset, user)) == [entry]
    dialog.start_scan(str(moved), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (relocated,) = saved_analyses(LayeredConfig(preset, user))
    assert relocated.path == str(moved) and relocated.artifact_sha256 == entry.artifact_sha256
    assert changed.read_bytes() != moved.read_bytes()


def test_ev_index_rejects_replaced_or_cancelled_artifact(tmp_path):
    path = tmp_path / "report.jsonl"
    shutil.copyfile(FIXTURE, path)
    report = inspect_preflop_ev(path)
    with pytest.raises(InterruptedError):
        saved_from_preflop_ev(path, report, cancelled=lambda: True)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="changed during indexing"):
        saved_from_preflop_ev(path, report)
