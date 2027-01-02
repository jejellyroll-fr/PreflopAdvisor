"""Diagnostic-only view of estimated preflop action values."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .native_preflop_pilot import native_preflop_check
from .preflop_ev_diagnostics import PreflopEVDiagnostics


class PreflopEVDialog(QDialog):
    def __init__(self, report: PreflopEVDiagnostics, parent: QWidget) -> None:
        super().__init__(parent)
        self.report = report
        self.pilot = native_preflop_check(report)
        self.setWindowTitle("Poker-eval preflop EV diagnostics")
        self.resize(960, 600)
        layout = QVBoxLayout(self)
        manifest = report.manifest
        heading = QLabel(
            f"Read only · {manifest.get('game')} · {manifest.get('players')} players\n"
            f"Game fingerprint {manifest['context_identity']} · {manifest.get('policy')}\n"
            f"Artifact SHA-256 {report.sha256}\n"
            f"{report.rows_with_ev}/{report.row_count} decisions with estimated EV · "
            f"Reported scope complete: {report.summary['scope_complete']} · "
            f"{report.summary.get('completeness_reason', '')}\n"
            "Report scope covers visited solver infosets, not necessarily every hand. "
            "Context identity is incomplete. EVs are empirical estimates in big blinds. "
            "Grading, reach weighting and tree navigation are unavailable."
        )
        heading.setWordWrap(True)
        layout.addWidget(heading)
        if self.pilot is not None:
            evidence = QLabel(
                f"Independent fixed-holding showdown · {self.pilot.boards:,} boards · "
                f"Hero equity {self.pilot.equity:.4%}\n"
                "Reference EVs assume the fixture's half-fold, half-call response to a shove. "
                "This checks the fixed-holding example only."
            )
            evidence.setWordWrap(True)
            layout.addWidget(evidence)
        layout.addWidget(QLabel(f"Showing {len(report.preview)} of {report.row_count} decisions"))
        self.decisions = QTableWidget(len(report.preview), 8, self)
        self.decisions.setHorizontalHeaderLabels(
            ("Hand", "Actor", "Board", "Infoset", "EV status", "Pot (bb)", "To call (bb)", "Tree node")
        )
        self.decisions.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.decisions.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.decisions.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for index, row in enumerate(report.preview):
            values: tuple[str, ...] = (
                row["hand"],
                str(row["actor"]),
                row.get("board") or "Preflop",
                row["infoset_key"],
                row["status"],
                f"{row['pot_bb']:.6g}",
                f"{row['to_call_bb']:.6g}",
                "Generated" if row["tree_node_index"] == -1 else str(row["tree_node_index"]),
            )
            for column, value in enumerate(values):
                self.decisions.setItem(index, column, QTableWidgetItem(str(value)))
        self.decisions.resizeColumnsToContents()
        layout.addWidget(self.decisions)
        headers = ["Action", "Probability", "EV (bb)", "Standard error (bb)"]
        if self.pilot is not None:
            headers.append("Fixed-holding reference (bb)")
        self.action_table = QTableWidget(0, len(headers), self)
        self.action_table.setHorizontalHeaderLabels(headers)
        self.action_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.action_table)
        self.decisions.currentCellChanged.connect(self.show_actions)
        if report.preview:
            self.decisions.setCurrentCell(0, 0)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def show_actions(self, row: int, _column: int, _old_row: int, _old_column: int) -> None:
        if not 0 <= row < len(self.report.preview):
            self.action_table.setRowCount(0)
            return
        actions = self.report.preview[row]["actions"]
        self.action_table.setRowCount(len(actions))
        for index, action in enumerate(actions):
            ev, error = action.get("ev_bb"), action.get("standard_error_bb")
            values: tuple[str, ...] = (
                action["descriptor"],
                f"{action['probability']:.2%}",
                f"{ev:.6g}" if ev is not None else "Unavailable",
                f"{error:.6g} ({action['samples']} samples)" if error is not None else "Unavailable",
            )
            if self.pilot is not None:
                reference = (-0.5 if row == 0 else -1.0) if index == 0 else self.pilot.reference_evs_bb[row]
                values += (f"{reference:.6g}",)
            for column, value in enumerate(values):
                self.action_table.setItem(index, column, QTableWidgetItem(value))
        self.action_table.resizeColumnsToContents()
