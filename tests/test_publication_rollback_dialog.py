"""Selecting a retained generation requires confirmation and its indexed digest."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import save_analysis, saved_from_publication
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.strategy_generation import GenerationError, pin_current_generation, select_generation

from .publication_fixtures import declaration, publish, setup_source


def test_select_historical_generation_requires_confirmation(qtbot, tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    first = saved_from_publication(repository)
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    pinned = pin_current_generation(repository)
    assert pinned.generation_id != first.evidence["Generation"]
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, first)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.table.selectRow(0)
    assert dialog.select_current.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog.select_current_generation()
    assert dialog.job is None
    assert pin_current_generation(repository).identity == pinned.identity
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.select_current_generation()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "selected" in dialog.status.text()
    assert pin_current_generation(repository).generation_id == first.evidence["Generation"]
    pinned.check_available()
    assert pinned.directory.exists()


def test_selection_rejects_mismatched_digest_and_cancellation(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    pointer = (repository / "CURRENT").read_bytes()
    with pytest.raises(GenerationError, match="differs from the indexed report"):
        select_generation(repository, generation.generation_id, expected_manifest_digest="0" * 64)
    with pytest.raises(InterruptedError):
        select_generation(repository, generation.generation_id, cancelled=lambda: True)
    assert (repository / "CURRENT").read_bytes() == pointer
    assert Path(generation.directory).exists()


def test_corrupt_retained_generation_cannot_replace_current(qtbot, tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    first = saved_from_publication(repository)
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    current = (repository / "CURRENT").read_bytes()
    (Path(first.path).parent / "0.rng").write_text("corrupt", encoding="utf-8")
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, first)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.status_job is None, timeout=5000)
    dialog.table.selectRow(0)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.select_current_generation()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "unavailable" in dialog.status.text()
    assert (repository / "CURRENT").read_bytes() == current
