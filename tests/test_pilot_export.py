"""Synthetic contract tests for conversion of captured study presentations."""

import json
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.history import canonical_hand_key
from preflop_advisor.pilot_export import build_pilot_export
from preflop_advisor.pilot_validation import SCENARIOS, SCHEMA, validate_pilot_data
from preflop_advisor.practice_study import POLICIES, StudyAssignment
from scripts.export_trainer_pilot import main as export_main
from scripts.validate_trainer_pilot import main as validate_main


def pilot_inputs():
    items = []
    for scenario in sorted(SCENARIOS):
        for split, hand in (("practice", "AsKsQsJs"), ("holdout", "AhKdQcJh")):
            hero = "BB" if scenario == "BB_VS_BTN_OPEN" else "BU"
            line = [["UTG", "Fold"], ["MP", "Fold"], ["CO", "Fold"]]
            if scenario == "BTN_VS_LIMPERS":
                line[0][1] = "Call"
            elif scenario == "BB_VS_BTN_OPEN":
                line += [["BU", "Raise2.5"], ["SB", "Fold"]]
            item_id = json.dumps({"hero": hero, "hand": hand, "line": line}, sort_keys=True, separators=(",", ":"))
            items.append(
                {
                    "item_id": item_id,
                    "scenario_id": scenario,
                    "family_id": canonical_hand_key(hand),
                    "split": split,
                    "position": hero,
                    "hero_hand": hand,
                    "action_prefix": json.dumps(line, separators=(",", ":")),
                    "effective_stack": "100bb",
                    "source_node_id": f"synthetic-{scenario}",
                    "pot": "synthetic",
                    "open_size": "2.5bb",
                    "legal_actions": ["Fold", "RaisePot"],
                    "evidence": {"frequency_id": "synthetic-ref", "frequency": {"Fold": 0.5, "RaisePot": 0.5}},
                }
            )
    assignment = StudyAssignment(
        0,
        3,
        tuple(item["item_id"] for item in items if item["split"] == "practice"),
        tuple(item["item_id"] for item in items if item["split"] == "holdout"),
        60,
        True,
    )
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    arms = {}
    for arm in POLICIES:
        rows = []
        for phase, split, offset in (
            ("baseline", "holdout", 0),
            ("training", "practice", 30),
            ("delayed_assessment", "holdout", 120),
        ):
            for index, item in enumerate(item for item in items if item["split"] == split):
                prompt = start + timedelta(seconds=offset + index * 3)
                rows.append(
                    {
                        "presentation_id": f"{arm}-{phase}-{index}",
                        "item_id": item["item_id"],
                        "phase": phase,
                        "prompted_at": prompt.isoformat(),
                        "answered_at": (prompt + timedelta(seconds=1)).isoformat(),
                        "feedback_at": (prompt + timedelta(seconds=2)).isoformat() if phase == "training" else None,
                        "chosen_action": "Fold",
                        "chosen_frequencies": {"Fold": 1.0, "RaisePot": 0.0},
                        "target_frequencies": {"Fold": 0.5, "RaisePot": 0.5},
                        "reference_evs_bb": None,
                        "interrupted": False,
                    }
                )
        arms[arm] = rows
    study = {
        "schema": "preflopadvisor-study-presentations/v1",
        "assignment": assignment.__dict__,
        "arm_order": assignment.arm_order,
        "arms": arms,
        "generation_context": {
            "generation_id": "gen",
            "manifest_digest": "digest",
            "source": "source",
            "context_id": "ctx",
        },
    }
    manifest = {
        "schema": SCHEMA,
        "run_id": "synthetic",
        "participant_id": "synthetic-pseudonym",
        "environment": {"app_commit": "synthetic", "os": "synthetic", "python": "synthetic", "qt": "synthetic"},
        "expected_arms": list(POLICIES),
        "expected_phases": ["baseline", "training", "delayed_assessment"],
        "expected_scenarios": sorted(SCENARIOS),
        "context": {
            "context_id": "ctx",
            "source_id": "source",
            "source_hash": "digest",
            "artifact_id": "gen",
            "variant": "PLO4",
            "players": 6,
            "seat_order": ["UTG", "MP", "CO", "BU", "SB", "BB"],
            "effective_stack": "100bb",
            "blinds": "0.5/1",
            "antes": "0",
            "rake": "none",
        },
        "items": items,
    }
    return study, manifest


def test_convert_complete_and_preserve_inputs():
    study, manifest = pilot_inputs()
    original = deepcopy((study, manifest))
    output, rows = build_pilot_export(study, manifest, complete=True)
    assert validate_pilot_data(output, rows).valid
    assert len(rows) == 27
    assert all(row["frequency_verified"] and not row["ev_verified"] for row in rows)
    assert (study, manifest) == original


@pytest.mark.parametrize("change", ["generation", "evidence", "family", "order", "baseline"])
def test_reject_inconsistent_inputs(change):
    study, manifest = pilot_inputs()
    if change == "generation":
        manifest["context"]["source_hash"] = "different"
    elif change == "evidence":
        manifest["items"][0]["evidence"]["frequency"] = {"Fold": 1, "RaisePot": 0}
    elif change == "family":
        manifest["items"][0]["family_id"] = "different"
    elif change == "order":
        study["arm_order"] = tuple(reversed(study["arm_order"]))
    else:
        study["arms"]["fixed"][0]["answered_at"] = "2026-01-02T00:00:00+00:00"
    with pytest.raises(ValueError):
        build_pilot_export(study, manifest, complete=True)


def test_partial_is_not_completed():
    study, manifest = pilot_inputs()
    study["arms"]["fixed"] = study["arms"]["fixed"][1:]
    output, rows = build_pilot_export(study, manifest)
    assert output["export_state"] == "partial"
    assert validate_pilot_data(output, rows).valid
    with pytest.raises(ValueError):
        build_pilot_export(study, manifest, complete=True)


def test_cli_round_trip_and_refuses_existing_output(tmp_path, monkeypatch):
    study, manifest = pilot_inputs()
    study_path = tmp_path / "study.json"
    manifest_path = tmp_path / "preflight.json"
    output = tmp_path / "pilot"
    study_path.write_text(json.dumps(study), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["export", "--study", str(study_path), "--manifest", str(manifest_path), "--output", str(output), "--complete"],
    )
    export_main()
    assert (
        validate_main(["--manifest", str(output / "manifest.json"), "--responses", str(output / "responses.csv")]) == 0
    )
    original = (output / "responses.csv").read_bytes()
    with pytest.raises(SystemExit):
        export_main()
    assert (output / "responses.csv").read_bytes() == original


def test_rejects_wrong_scenario_and_missing_preflight_metadata():
    study, manifest = pilot_inputs()
    manifest["items"][0]["scenario_id"] = "BTN_FIRST_IN"
    with pytest.raises(ValueError, match="scenario"):
        build_pilot_export(study, manifest, complete=True)
    study, manifest = pilot_inputs()
    del manifest["environment"]
    with pytest.raises(ValueError, match="environment"):
        build_pilot_export(study, manifest, complete=True)


@pytest.mark.parametrize("phase", ["baseline", "training", "delayed_assessment"])
def test_interrupted_retry_is_preserved_without_consuming_another_slot(phase):
    study, manifest = pilot_inputs()
    presentations = study["arms"]["fixed"]
    index = next(i for i, row in enumerate(presentations) if row["phase"] == phase)
    answered = presentations[index]
    interrupted = dict(
        answered,
        presentation_id="interrupted-retry",
        prompted_at=(datetime.fromisoformat(answered["prompted_at"]) - timedelta(seconds=1)).isoformat(),
        answered_at=None,
        feedback_at=None,
        chosen_action=None,
        chosen_frequencies=None,
        interrupted=True,
    )
    presentations.insert(index, interrupted)
    output, rows = build_pilot_export(study, manifest, complete=True)
    assert validate_pilot_data(output, rows).valid
    assert len(rows) == 28
    assert (
        next(row for row in rows if row["presentation_id"] == "interrupted-retry")["response_status"] == "interrupted"
    )
    presentations.remove(answered)
    with pytest.raises(ValueError):
        build_pilot_export(study, manifest, complete=True)


def test_duplicate_answered_assessment_is_still_rejected():
    study, manifest = pilot_inputs()
    presentations = study["arms"]["fixed"]
    presentations.append(dict(presentations[0], presentation_id="duplicate-answer"))
    with pytest.raises(ValueError, match="duplicate presentation"):
        build_pilot_export(study, manifest)
