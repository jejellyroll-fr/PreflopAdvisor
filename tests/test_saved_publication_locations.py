"""Published copies remain distinct locations in the saved analysis catalogue."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import SECTION, save_analysis, saved_analyses, saved_from_publication
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.strategy_generation import GenerationError, saved_generation_manifest

from .publication_fixtures import declaration, publish, setup_source


def test_relocate_publication_by_directory_preserves_historical_generation(tmp_path, qtbot, monkeypatch):
    source = setup_source(tmp_path)
    original = tmp_path / "original"
    moved = tmp_path / "moved"
    publish(source, original, declaration(source))
    entry = saved_from_publication(original)
    shutil.copytree(original, moved)
    old_manifest = moved / Path(entry.path).relative_to(original)

    # The repository now points at a different generation.
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, moved, declaration(source))
    assert saved_from_publication(moved).artifact_sha256 != entry.artifact_sha256
    shutil.rmtree(original)

    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    monkeypatch.setattr(dialog, "selected", lambda: entry)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(moved))
    dialog.relocate()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (relocated,) = saved_analyses(config)
    assert relocated.path == str(old_manifest)
    assert relocated.artifact_sha256 == entry.artifact_sha256

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(old_manifest.parent))
    dialog.relocate()
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (relocated,) = saved_analyses(config)
    assert relocated.path == str(old_manifest)
    assert relocated.artifact_sha256 == entry.artifact_sha256


@pytest.mark.parametrize("generation", ["../escape", "", "0" * 31, "A" * 32])
def test_relocation_rejects_invalid_generation_ids(tmp_path, generation):
    with pytest.raises(GenerationError, match="invalid generation_id"):
        saved_generation_manifest(tmp_path, generation)


def test_publication_manifest_digest_is_not_reported_as_source_digest(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    entry = saved_from_publication(repository)

    assert entry.artifact_sha256
    assert entry.source_sha256 == ""
    assert "Source SHA-256: Unknown" in entry.details()
    assert entry.evidence["Source"]

    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    save_analysis(config, replace(entry, source_sha256=entry.artifact_sha256))
    (restored,) = saved_analyses(LayeredConfig(preset, user))
    assert restored.artifact_sha256 == entry.artifact_sha256
    assert restored.source_sha256 == ""
    assert not restored.matches_filters({"source_sha256": entry.artifact_sha256})
    # Opening the catalog does not write to the user's configuration.
    assert json.loads(LayeredConfig(preset, user).get(SECTION, entry.key))["source_sha256"] == entry.artifact_sha256
    # An explicit catalog save repairs the legacy value on disk.
    config = LayeredConfig(preset, user)
    save_analysis(config, restored)
    assert json.loads(LayeredConfig(preset, user).get(SECTION, entry.key))["source_sha256"] == ""


def test_saving_catalog_repairs_other_legacy_entries_without_touching_invalid_options(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "publication"
    publish(source, repository, declaration(source))
    entry = saved_from_publication(repository)
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    legacy = replace(entry, source_sha256=entry.artifact_sha256)
    save_analysis(config, legacy)
    config.set(SECTION, "invalid", "not json")
    save_analysis(config, replace(entry, path=entry.path + ".other"))
    assert json.loads(config.get(SECTION, entry.key) or "")["source_sha256"] == ""
    assert config.get(SECTION, "invalid") == "not json"


def test_copied_publications_and_relocation_keep_distinct_locations(tmp_path, qtbot):
    source = setup_source(tmp_path)
    original = tmp_path / "original"
    copy = tmp_path / "copy"
    moved = tmp_path / "moved"
    publish(source, original, declaration(source))
    shutil.copytree(original, copy)
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)

    def scan(path, operation="index", target=None):
        dialog.start_scan(str(path), operation, target)
        qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)

    scan(original)
    (first,) = saved_analyses(config)
    scan(copy)
    entries = saved_analyses(LayeredConfig(preset, user))
    assert len(entries) == 2
    copied = next(entry for entry in entries if entry.key != first.key)
    assert copied.artifact_sha256 == first.artifact_sha256
    assert copied.path != first.path

    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, copy, declaration(source))
    scan(copy)
    entries = saved_analyses(LayeredConfig(preset, user))
    assert len(entries) == 3
    assert len({entry.artifact_sha256 for entry in entries}) == 2

    relative_manifest = Path(first.path).relative_to(original)
    shutil.move(original, moved)
    assert first.location_status == "missing"
    newer = next(entry for entry in entries if entry.artifact_sha256 != first.artifact_sha256)
    scan(Path(newer.path), "relocate", first)
    assert "differs" in dialog.status.text()
    scan(moved / relative_manifest, "relocate", first)
    assert dialog.status.text() == "Analysis indexed."
    entries = saved_analyses(LayeredConfig(preset, user))
    assert len(entries) == 3
    assert {entry.key for entry in entries} >= {copied.key, newer.key}
    relocated = next(
        entry for entry in entries if entry.artifact_sha256 == first.artifact_sha256 and entry.key != copied.key
    )
    assert relocated.path == str(moved / relative_manifest)
    assert {(entry.path, entry.artifact_sha256) for entry in entries} == {
        (copied.path, first.artifact_sha256),
        (newer.path, newer.artifact_sha256),
        (str(moved / relative_manifest), first.artifact_sha256),
    }


def test_relocate_renamed_manifest_uses_recorded_generation_id(tmp_path, qtbot):
    source = setup_source(tmp_path)
    repository = tmp_path / "repository"
    publish(source, repository, declaration(source))
    entry = saved_from_publication(repository)
    renamed = tmp_path / "standalone"
    shutil.copytree(Path(entry.path).parent, renamed)
    selected = replace(entry, path=str(renamed / Path(entry.path).name))
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    dialog.start_scan(str(repository), "relocate", selected)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert dialog.status.text() == "Analysis indexed."
    (relocated,) = saved_analyses(config)
    assert relocated.path == entry.path
    assert relocated.artifact_sha256 == entry.artifact_sha256
