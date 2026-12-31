"""The frequency export dialog keeps its worker alive through cancellation."""

import json
from threading import Event

from preflop_advisor.reference_export import ReferenceSnapshot
from preflop_advisor.reference_export_dialog import ReferenceExportDialog


def test_reference_dialog_publishes_and_closes(tmp_path, qtbot):
    output = tmp_path / "reference.json"
    dialog = ReferenceExportDialog(ReferenceSnapshot("synthetic", (), ()), str(output), None)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.job.start()
    qtbot.waitUntil(lambda: dialog.job.published and not dialog.isVisible(), timeout=5000)
    assert dialog.job.error is None
    assert json.loads(output.read_text())["source_manifest_digest"] == "synthetic"


def test_cancel_waits_for_worker_and_keeps_destination(tmp_path, qtbot, monkeypatch):
    entered, release = Event(), Event()
    output = tmp_path / "reference.json"
    output.write_text("previous")

    def blocked_write(snapshot, path, cancelled):
        entered.set()
        release.wait(5)
        assert cancelled()
        raise InterruptedError()

    monkeypatch.setattr("preflop_advisor.reference_export_dialog.write_reference", blocked_write)
    dialog = ReferenceExportDialog(ReferenceSnapshot("synthetic", (), ()), str(output), None)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.job.start()
    try:
        qtbot.waitUntil(entered.is_set, timeout=5000)
        dialog.reject()
        assert dialog.isVisible()
        assert not dialog.cancel.isEnabled()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=5000)
    assert not dialog.job.published
    assert output.read_text() == "previous"


def test_reference_dialog_reports_worker_failure(tmp_path, qtbot):
    dialog = ReferenceExportDialog(ReferenceSnapshot("synthetic", (), ()), str(tmp_path / "missing" / "file"), None)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.job.start()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=5000)
    assert dialog.job.error
    assert not dialog.job.published
