"""Published copies remain distinct locations in the saved analysis catalogue."""

import shutil
from pathlib import Path

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import saved_analyses
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

from .publication_fixtures import declaration, publish, setup_source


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
