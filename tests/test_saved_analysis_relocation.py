"""Saved report relocation preserves identity and retains revisions."""

import shutil
from pathlib import Path

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.saved_analysis_catalog import saved_analyses
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/reach/flop-jobs-v1.json"


def test_relocation_requires_the_same_artifact_and_survives_restart(tmp_path, qtbot):
    original = tmp_path / "original.json"
    moved = tmp_path / "moved.json"
    changed = tmp_path / "changed.json"
    shutil.copyfile(GOLDEN, original)
    shutil.copyfile(GOLDEN, moved)
    changed.write_bytes(GOLDEN.read_bytes() + b"\n")
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)

    dialog.start_scan(str(original), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (entry,) = saved_analyses(config)
    original.unlink()
    assert entry.location_status == "missing"

    dialog.start_scan(str(changed), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    assert "differs" in dialog.status.text()
    assert saved_analyses(config) == [entry]

    dialog.start_scan(str(moved), "relocate", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    (relocated,) = saved_analyses(LayeredConfig(preset, user))
    assert relocated.path == str(moved)
    assert relocated.artifact_sha256 == entry.artifact_sha256
    assert relocated.key != entry.key

    moved.write_bytes(changed.read_bytes())
    dialog.start_scan(str(moved), "index", None)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=5000)
    revisions = saved_analyses(LayeredConfig(preset, user))
    assert len(revisions) == 2
    assert {revision.artifact_sha256 for revision in revisions} == {
        relocated.artifact_sha256,
        next(revision.artifact_sha256 for revision in revisions if revision.key != relocated.key),
    }
