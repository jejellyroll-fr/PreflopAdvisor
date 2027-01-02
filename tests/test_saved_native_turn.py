import hashlib
import shutil
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.native_turn_policy import NativeTurnInspection, inspect_native_turn_policy
from preflop_advisor.saved_analysis_catalog import NATIVE_TURN_KIND, filter_analyses, saved_analyses
from preflop_advisor.saved_analysis_dialog import NativeTurnPreviewDialog, SavedAnalysisDialog

from .test_native_turn_policy import FIXTURE, MANIFEST_SHA


def test_native_turn_catalog_indexes_and_relocates_verified_pair(tmp_path, qtbot, monkeypatch):
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    config = LayeredConfig(preset, user)
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    policy, manifest = FIXTURE / "policy.json", FIXTURE / "manifest.json"

    def scan(path, operation, target=None, manifest_path=manifest, digest=MANIFEST_SHA):
        dialog.start_scan(str(path), operation, target, native_manifest=str(manifest_path), native_digest=digest)
        qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)

    scan(policy, "index")
    (entry,) = saved_analyses(LayeredConfig(preset, user))
    assert entry.kind == NATIVE_TURN_KIND
    assert entry.context_hash == MANIFEST_SHA
    assert entry.dimensions["board"] == "Ac8s6d4h"
    assert entry.rows == 128 and entry.rows_with_ev == 0
    assert entry.evidence["Producer target reached"] == "False"
    assert entry.evidence["Economic grading"] == "Unavailable"
    assert filter_analyses([entry], {"dimension:board": "Ac8s6d4h", "dimension:actor": "0"}) == [entry]

    inspection = inspect_native_turn_policy(policy, manifest, trusted_manifest_sha256=MANIFEST_SHA)
    preview = NativeTurnPreviewDialog(inspection, dialog)
    qtbot.addWidget(preview)
    assert preview.table.rowCount() == 100
    assert preview.table.item(0, 3).text() != "Unavailable"
    previews = []
    monkeypatch.setattr(dialog, "show_inspection", lambda entry, result: previews.append(result))
    dialog.start_scan(entry.path, "inspect", entry)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert len(previews) == 1 and isinstance(previews[0], NativeTurnInspection)
    assert previews[0].manifest_sha256 == MANIFEST_SHA

    moved = tmp_path / "moved"
    moved.mkdir()
    shutil.copy(policy, moved / policy.name)
    shutil.copy(manifest, moved / manifest.name)
    scan(moved / policy.name, "relocate", entry, moved / manifest.name)
    (relocated,) = saved_analyses(LayeredConfig(preset, user))
    assert Path(relocated.path) == moved / policy.name
    assert relocated.artifact_sha256 == entry.artifact_sha256
    assert relocated.evidence["Native manifest path"] == str(moved / manifest.name)
    assert relocated.location_status == "available"

    alternate_manifest = moved / "alternate.json"
    alternate_manifest.write_bytes(manifest.read_bytes() + b"\n")
    alternate_digest = hashlib.sha256(alternate_manifest.read_bytes()).hexdigest()
    scan(moved / policy.name, "relocate", relocated, alternate_manifest, alternate_digest)
    assert "differs" in dialog.status.text()
    assert saved_analyses(LayeredConfig(preset, user)) == [relocated]

    (moved / manifest.name).write_text("{}", encoding="utf-8")
    assert relocated.location_status == "manifest changed"
    (moved / manifest.name).unlink()
    assert relocated.location_status == "manifest missing"
    dialog.start_scan(relocated.path, "index", relocated)
    qtbot.waitUntil(lambda: dialog.job is None, timeout=10000)
    assert "unavailable" in dialog.status.text()
    assert saved_analyses(LayeredConfig(preset, user)) == [relocated]


def test_native_turn_inspection_can_be_cancelled():
    with pytest.raises(InterruptedError, match="cancelled"):
        inspect_native_turn_policy(
            FIXTURE / "policy.json",
            FIXTURE / "manifest.json",
            trusted_manifest_sha256=MANIFEST_SHA,
            cancelled=lambda: True,
        )


def test_windows_native_manifest_change_time_is_checked(tmp_path, monkeypatch):
    from preflop_advisor import file_identity
    from preflop_advisor.saved_native_turn import saved_from_native_turn

    policy, manifest = tmp_path / "policy.json", tmp_path / "manifest.json"
    shutil.copy(FIXTURE / "policy.json", policy)
    shutil.copy(FIXTURE / "manifest.json", manifest)
    inspection = inspect_native_turn_policy(policy, manifest, trusted_manifest_sha256=MANIFEST_SHA)
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    change_time = {policy: 123, manifest: 456}
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda path: change_time[path])
    entry = saved_from_native_turn(policy, manifest, inspection)
    assert entry.location_status == "available"
    change_time[manifest] += 1
    assert entry.location_status == "manifest changed"
    change_time[manifest] -= 1
    change_time[policy] += 1
    assert entry.location_status == "changed"


def test_native_manifest_known_change_precedes_unavailable_change_time(tmp_path, monkeypatch):
    from preflop_advisor import file_identity
    from preflop_advisor.saved_native_turn import saved_from_native_turn

    policy, manifest = tmp_path / "policy.json", tmp_path / "manifest.json"
    shutil.copy(FIXTURE / "policy.json", policy)
    shutil.copy(FIXTURE / "manifest.json", manifest)
    inspection = inspect_native_turn_policy(policy, manifest, trusted_manifest_sha256=MANIFEST_SHA)
    monkeypatch.setattr(file_identity, "WINDOWS", True)
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: None)
    entry = saved_from_native_turn(policy, manifest, inspection)
    assert entry.location_status == "verification required"
    manifest.write_bytes(manifest.read_bytes() + b" ")
    assert entry.location_status == "manifest changed"


def test_native_turn_cancellation_interrupts_pair_enumeration():
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks == 4

    with pytest.raises(InterruptedError, match="cancelled"):
        inspect_native_turn_policy(
            FIXTURE / "policy.json",
            FIXTURE / "manifest.json",
            trusted_manifest_sha256=MANIFEST_SHA,
            cancelled=cancelled,
        )
    assert checks == 4
