"""The Explorer opens the existing read-only report viewer without replacing its tree."""

from pathlib import Path

from PySide6.QtWidgets import QDialog, QPushButton

from preflop_advisor.node_explorer_panel import NodeExplorerPanel
from preflop_advisor.reach_report_dialog import ReachReportDialog

REPORT = Path(__file__).parent / "fixtures/poker-eval/reach-upstream/ordered-runout.json"


def test_explorer_opens_report_and_returns_to_selected_tree(hu_tree, tree_configs, qtbot, monkeypatch):
    panel = NodeExplorerPanel(lambda: hu_tree, tree_configs)
    qtbot.addWidget(panel)
    panel.refresh()
    current = panel.current
    explorer = panel.explorer
    opened = []

    def inspect(dialog):
        assert isinstance(dialog, ReachReportDialog)
        assert dialog.parent() is panel
        dialog.load(str(REPORT))
        qtbot.waitUntil(lambda: dialog.report is not None and dialog.job is None, timeout=5000)
        assert dialog.report is not None
        assert dialog.report.document["mode"] == "ordered_runout"
        assert dialog.report.document["certified"] is False
        dialog.table.selectRow(0)
        assert dialog.selected_indices()
        opened.append(True)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(ReachReportDialog, "exec", inspect)
    button = next(button for button in panel.findChildren(QPushButton) if button.text() == "Inspect runout report")
    button.click()
    assert opened == [True]
    assert panel.explorer is explorer
    assert panel.current == current
