"""Verify checkpoint container inspection without granting resume or grading."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.native_checkpoint import inspect_native_checkpoint, is_native_checkpoint
from preflop_advisor.saved_analysis_catalog import NATIVE_CHECKPOINT_KIND, save_analysis, saved_analyses
from preflop_advisor.saved_analysis_dialog import AnalysisIndexJob, SavedAnalysisDialog
from preflop_advisor.saved_native_checkpoint import saved_from_checkpoint

GOLDEN = Path(__file__).parent / "fixtures/poker-eval/checkpoint/holdem-v6.ckpt"
LEGACY = GOLDEN.with_name("legacy-v2.ckpt")
SOLVE_ARGS = (
    "--game",
    "holdem",
    "--players",
    "2",
    "--iterations",
    "5",
    "--samples",
    "1",
    "--br-samples",
    "1",
    "--ev-samples",
    "2",
    "--algorithm",
    "external-mccfr",
    "--backend",
    "cpu_ref",
    "--precision",
    "f64",
    "--threads",
    "1",
    "--target-mbb",
    "0",
    "--seed",
    "7",
    "--max-ram",
    "512",
    "--desc-limit",
    "64",
    "--report-rows",
    "0",
    "--sb",
    "0.5",
    "--bb",
    "1",
    "--range0",
    "AsAh",
    "--range1",
    "KcKd",
    "--stack",
    "100",
    "--stack",
    "100",
)


def test_windows_checkpoint_change_time_is_bound_to_inspection(monkeypatch):
    from preflop_advisor import file_identity

    monkeypatch.setattr(file_identity, "WINDOWS", True)
    change_time = [123]
    monkeypatch.setattr(file_identity, "_windows_change_time", lambda _: change_time[0])
    inspection = inspect_native_checkpoint(GOLDEN)
    assert inspection.change_time_ns == 123
    entry = saved_from_checkpoint(inspection)
    assert entry.location_status == "available"
    change_time[0] += 1
    assert entry.location_status == "changed"


def test_native_checkpoint_catalog_roundtrip(tmp_path, qtbot):
    assert is_native_checkpoint(GOLDEN)
    inspection = inspect_native_checkpoint(GOLDEN)
    assert inspection.version == 6 and inspection.iteration == 5 and inspection.entries == 2
    assert inspection.game_hash == 0x6D4FFE65C1CCBE4D
    entry = saved_from_checkpoint(inspection)
    assert entry.kind == NATIVE_CHECKPOINT_KIND
    assert entry.evidence["Payload checksum"] == "Verified"
    assert entry.evidence["Header authenticity"] == "Unverified"
    assert entry.evidence["Economic grading"] == "Unavailable"
    config = LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini")
    save_analysis(config, entry)
    assert saved_analyses(config) == [entry]
    dialog = SavedAnalysisDialog(config, None)
    qtbot.addWidget(dialog)
    assert dialog.table.item(0, 1).text() == NATIVE_CHECKPOINT_KIND
    dialog.table.selectRow(0)
    assert not dialog.explore.isEnabled()
    job = AnalysisIndexJob(str(GOLDEN), dialog, preview=True)
    completed = []
    job.completed.connect(lambda *args: completed.append(args))
    job.run()
    assert completed[0][0] == entry and completed[0][1] is None


@pytest.mark.parametrize("mutation", ["payload", "footer", "version", "flag", "truncate"])
def test_checkpoint_rejects_invalid_container(tmp_path, mutation):
    data = bytearray(GOLDEN.read_bytes())
    if mutation == "payload":
        data[75] ^= 1
    elif mutation == "footer":
        data[-16] ^= 1
    elif mutation == "version":
        data[8] = 5
    elif mutation == "flag":
        data[64] = 2
    else:
        del data[-20:]
    path = tmp_path / "bad.ckpt"
    path.write_bytes(data)
    with pytest.raises(ValueError):
        inspect_native_checkpoint(path)


def test_checkpoint_cancellation_and_changed_index(tmp_path):
    path = tmp_path / "copy.ckpt"
    path.write_bytes(GOLDEN.read_bytes())
    with pytest.raises(InterruptedError, match="cancelled"):
        inspect_native_checkpoint(path, cancelled=lambda: True)
    inspection = inspect_native_checkpoint(path)
    path.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="changed"):
        saved_from_checkpoint(inspection)


def test_legacy_checkpoint_has_no_weighted_flag(tmp_path):
    inspection = inspect_native_checkpoint(LEGACY)
    assert inspection.version == 2
    assert inspection.iteration == 42 and inspection.entries == 1
    assert inspection.game_hash == 0x11112222
    assert inspection.tree_hash == 0x33334444
    assert not inspection.weighted_priors
    assert inspection.sha256 == hashlib.sha256(LEGACY.read_bytes()).hexdigest()
    entry = saved_from_checkpoint(inspection)
    assert entry.evidence["Payload checksum"] == "Verified"
    assert entry.evidence["Economic grading"] == "Unavailable"
    corrupted = bytearray(LEGACY.read_bytes())
    corrupted[64] ^= 1
    path = tmp_path / "corrupted.ckpt"
    path.write_bytes(corrupted)
    with pytest.raises(ValueError, match="checksum"):
        inspect_native_checkpoint(path)
    with pytest.raises(InterruptedError, match="cancelled"):
        inspect_native_checkpoint(LEGACY, cancelled=lambda: True)


def test_native_solver_can_resume_golden_when_available(tmp_path):
    solver = os.environ.get("POKER_EVAL_SOLVE")
    if not solver:
        pytest.skip("Set POKER_EVAL_SOLVE to the built poker-eval solver")
    original = GOLDEN.read_bytes()
    result = subprocess.run(
        [solver, *SOLVE_ARGS, "--resume", str(GOLDEN), "--output", str(tmp_path / "report.json")],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "resumed_checkpoint=1" in result.stdout
    changed = list(SOLVE_ARGS)
    for index, value in enumerate(changed):
        if value == "--stack":
            changed[index + 1] = "50"
    rejected = subprocess.run(
        [solver, *changed, "--resume", str(GOLDEN), "--output", str(tmp_path / "wrong-game.json")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert not (tmp_path / "wrong-game.json").exists()
    assert GOLDEN.read_bytes() == original
