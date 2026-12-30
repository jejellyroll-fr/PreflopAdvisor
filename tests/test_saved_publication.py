"""Published generations are indexed by verified identity and retained across CURRENT changes."""

import hashlib
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import (
    filter_analyses,
    save_analysis,
    saved_analyses,
    saved_from_publication,
)
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.strategy_generation import GenerationError

from .test_monker_distribution import declaration, publish, setup_source


def test_catalog_retains_verified_generations_when_current_changes(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    first = saved_from_publication(repository)
    assert first.kind == "published strategy generation"
    assert first.artifact_sha256 == hashlib.sha256(Path(first.path).read_bytes()).hexdigest()
    assert first.dimensions["stack_bb"] == 100
    assert first.evidence["Source completion"] == "source-declared-validated"
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, first)

    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    second = saved_from_publication(repository)
    assert first.artifact_sha256 != second.artifact_sha256
    assert saved_from_publication(first.path) == first
    save_analysis(config, second)
    restored = saved_analyses(LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"))
    assert len(filter_analyses(restored, {"dimension:stack_bb": "100"})) == 2


def test_catalog_publication_rejects_tampering_and_cancellation(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    with pytest.raises(InterruptedError):
        saved_from_publication(repository, cancelled=lambda: True)
    entry = saved_from_publication(repository)
    manifest = Path(entry.path)
    (manifest.parent / "0.rng").write_text("corrupt", encoding="utf-8")
    with pytest.raises(GenerationError, match="inventory"):
        saved_from_publication(manifest)


def test_publication_verification_can_cancel_during_inventory_and_bounds_manifest(tmp_path, monkeypatch):
    from preflop_advisor import strategy_generation

    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= 4

    with pytest.raises(InterruptedError):
        saved_from_publication(repository, cancelled=cancelled)
    monkeypatch.setattr(strategy_generation, "MAX_MANIFEST_BYTES", 10)
    with pytest.raises(GenerationError, match="size limit"):
        saved_from_publication(repository)


def test_publication_index_job_persists_only_after_validation(tmp_path, qtbot):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.start_scan(str(repository), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert len(saved_analyses(config)) == 1
    assert dialog.table.rowCount() == 1
