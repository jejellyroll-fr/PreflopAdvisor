"""Collect a learner's action mix before the trainer reveals the strategy."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QSpinBox, QVBoxLayout, QWidget


class FrequencyEstimateDialog(QDialog):
    """Ask for a probability distribution over the legal actions."""

    def __init__(self, actions: tuple[str, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if not actions or len(set(actions)) != len(actions):
            raise ValueError("a frequency estimate needs distinct legal actions")
        self.setWindowTitle("Estimate the action mix")
        self.setModal(True)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Allocate 100 percentage points across the legal actions."))
        form = QFormLayout()
        self.inputs: dict[str, QSpinBox] = {}
        for action in actions:
            field = QSpinBox(self)
            field.setRange(0, 100)
            field.setSuffix(" %")
            field.setObjectName("frequency_" + str(len(self.inputs)))
            field.valueChanged.connect(self.update_total)
            self.inputs[action] = field
            form.addRow(action, field)
        layout.addLayout(form)
        self.total_label = QLabel("Allocated: 0%")
        layout.addWidget(self.total_label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.submit = self.buttons.addButton("Save estimate", QDialogButtonBox.ButtonRole.AcceptRole)
        self.submit.setEnabled(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def update_total(self, _value: int = 0) -> None:
        total = sum(field.value() for field in self.inputs.values())
        self.total_label.setText(f"Allocated: {total}%")
        self.submit.setEnabled(total == 100)

    def estimate(self) -> dict[str, float]:
        """Return the accepted values as a probability distribution."""
        values = {action: field.value() / 100 for action, field in self.inputs.items()}
        if sum(field.value() for field in self.inputs.values()) != 100:
            raise ValueError("the estimate must allocate exactly 100 percentage points")
        return values
