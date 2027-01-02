import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.pilot_validation import SCENARIOS, SCHEMA, validate_pilot_data


def pilot_data():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    manifest = {
        "schema": SCHEMA,
        "run_id": "run-1",
        "participant_id": "participant-pseudonym-1",
        "expected_arms": ["fixed", "random", "adaptive"],
        "expected_phases": ["baseline", "training", "delayed_assessment"],
        "export_state": "complete",
        "seed": 7,
        "budget": 3,
        "expected_scenarios": sorted(SCENARIOS),
        "assessment_delay_seconds": 10,
        "training_completed_at": (now + timedelta(seconds=10)).isoformat(),
        "context": {
            "context_id": "ctx",
            "source_id": "source",
            "source_hash": "sha256:test",
            "artifact_id": "artifact-1",
            "variant": "PLO4",
            "players": 6,
            "blinds": "0.5/1",
            "antes": "0",
            "rake": "none",
            "effective_stack": "100bb",
        },
        "items": [
            {
                "item_id": "practice-1",
                "scenario_id": min(SCENARIOS),
                "family_id": "family-1",
                "split": "practice",
                "legal_actions": ["Fold", "RaisePot"],
            },
            {
                "item_id": "holdout-1",
                "scenario_id": min(SCENARIOS),
                "family_id": "family-2",
                "split": "holdout",
                "legal_actions": ["Fold", "RaisePot"],
            },
        ],
    }
    for index, scenario in enumerate(sorted(SCENARIOS - {min(SCENARIOS)})):
        manifest["items"].extend(
            [
                {
                    "item_id": f"practice-extra-{index}",
                    "scenario_id": scenario,
                    "family_id": f"practice-extra-family-{index}",
                    "split": "practice",
                    "legal_actions": ["Fold", "RaisePot"],
                },
                {
                    "item_id": f"holdout-extra-{index}",
                    "scenario_id": scenario,
                    "family_id": f"holdout-extra-family-{index}",
                    "split": "holdout",
                    "legal_actions": ["Fold", "RaisePot"],
                },
            ]
        )
    base = {
        "run_id": "run-1",
        "participant_id": "participant-pseudonym-1",
        "artifact_id": "artifact-1",
        "seed": "7",
        "budget": "3",
        "arm": "fixed",
        "scenario_id": min(SCENARIOS),
        "source_id": "source",
        "source_hash": "sha256:test",
        "context_id": "ctx",
        "eligible": "true",
        "exclusion_reason": "",
        "answered_at": (now + timedelta(seconds=1)).isoformat(),
        "feedback_at": (now + timedelta(seconds=2)).isoformat(),
        "chosen_action": "Fold",
        "chosen_frequencies": '{"Fold":0.6,"RaisePot":0.4}',
        "reference_frequencies": '{"Fold":0.5,"RaisePot":0.5}',
        "frequency_verified": "true",
        "frequency_evidence_id": "freq-evidence-1",
        "reference_evs": '{"Fold":-1,"RaisePot":2}',
        "ev_verified": "true",
        "reach_verified": "true",
        "ev_evidence_id": "ev-evidence-1",
        "reach_evidence_id": "reach-evidence-1",
        "feedback_shown": "true",
        "response_status": "answered",
    }
    rows = [
        dict(
            base,
            presentation_id="present-training-1",
            phase="training",
            item_id="practice-1",
            family_id="family-1",
            prompted_at=now.isoformat(),
        ),
        dict(
            base,
            presentation_id="present-baseline-1",
            phase="baseline",
            item_id="holdout-1",
            family_id="family-2",
            prompted_at=(now - timedelta(days=1)).isoformat(),
            answered_at=(now - timedelta(days=1) + timedelta(seconds=1)).isoformat(),
            feedback_shown="false",
            feedback_at="",
        ),
        dict(
            base,
            presentation_id="present-delayed-1",
            phase="delayed_assessment",
            item_id="holdout-1",
            family_id="family-2",
            prompted_at=(now + timedelta(seconds=20)).isoformat(),
            answered_at=(now + timedelta(seconds=21)).isoformat(),
            feedback_shown="false",
            feedback_at="",
        ),
    ]
    for index, scenario in enumerate(sorted(SCENARIOS - {min(SCENARIOS)})):
        practice_id = f"practice-extra-{index}"
        holdout_id = f"holdout-extra-{index}"
        rows.extend(
            [
                dict(
                    base,
                    presentation_id=f"present-training-extra-{index}",
                    phase="training",
                    item_id=practice_id,
                    family_id=f"practice-extra-family-{index}",
                    scenario_id=scenario,
                    prompted_at=(now + timedelta(seconds=1 + index)).isoformat(),
                    answered_at=(now + timedelta(seconds=2 + index)).isoformat(),
                    feedback_at=(now + timedelta(seconds=3 + index)).isoformat(),
                ),
                dict(
                    base,
                    presentation_id=f"present-baseline-extra-{index}",
                    phase="baseline",
                    item_id=holdout_id,
                    family_id=f"holdout-extra-family-{index}",
                    scenario_id=scenario,
                    prompted_at=(now - timedelta(days=1)).isoformat(),
                    answered_at=(now - timedelta(days=1) + timedelta(seconds=1)).isoformat(),
                    feedback_shown="false",
                    feedback_at="",
                ),
                dict(
                    base,
                    presentation_id=f"present-delayed-extra-{index}",
                    phase="delayed_assessment",
                    item_id=holdout_id,
                    family_id=f"holdout-extra-family-{index}",
                    scenario_id=scenario,
                    prompted_at=(now + timedelta(seconds=20)).isoformat(),
                    answered_at=(now + timedelta(seconds=21)).isoformat(),
                    feedback_shown="false",
                    feedback_at="",
                ),
            ]
        )
    for item in manifest["items"]:
        item.update(
            position="BTN",
            hero_hand="AsKsQsJs",
            action_prefix="[]",
            effective_stack="100bb",
            source_node_id=f"node-{item['item_id']}",
            pot="1.5bb",
            open_size="2.5bb",
        )
    items = {item["item_id"]: item for item in manifest["items"]}
    for row in rows:
        row.update({field: manifest["context"][field] for field in ("variant", "players", "blinds", "antes", "rake")})
        row.update(
            {
                field: items[row["item_id"]][field]
                for field in ("position", "hero_hand", "action_prefix", "effective_stack")
            }
        )
    for arm in ("random", "adaptive"):
        rows.extend(
            dict(row, arm=arm, presentation_id=f"{arm}-{row['presentation_id']}")
            for row in list(rows)
            if row["arm"] == "fixed"
        )
    return manifest, rows


def test_validator_accepts_versioned_provenance_and_keeps_metric_gates_separate():
    manifest, rows = pilot_data()
    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert result.counts["frequency_score_claimed"] == 27
    assert result.counts["economic_claimed_with_evidence_refs"] == 27


def test_validator_refuses_ev_without_verified_reach_and_complete_actions():
    manifest, rows = pilot_data()
    rows[0]["reach_verified"] = "false"
    rows[1]["reference_evs"] = '{"Fold":-1}'

    result = validate_pilot_data(manifest, rows)

    assert result.valid is False
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 25
    assert any("verified EV must cover every legal action" in error for error in result.errors)


def test_validator_rejects_isomorphic_family_split_leakage_and_early_delay():
    manifest, rows = pilot_data()
    manifest["items"][1]["family_id"] = "family-1"
    rows[2]["prompted_at"] = manifest["training_completed_at"]

    result = validate_pilot_data(manifest, rows)

    assert result.valid is False
    assert any("crosses practice/holdout split" in error for error in result.errors)
    assert any("began before configured delay" in error for error in result.errors)


def test_validator_rejects_feedback_before_answer_and_missing_exclusion_reason():
    manifest, rows = pilot_data()
    rows[0]["answered_at"] = ""
    rows[0]["chosen_action"] = ""
    rows[0]["eligible"] = "false"
    rows[0]["feedback_shown"] = "true"

    result = validate_pilot_data(manifest, rows)

    assert result.valid is False
    assert any("requires exclusion_reason" in error for error in result.errors)
    assert any("training feedback_at must be strictly after answered_at" in error for error in result.errors)


def test_validator_enforces_blind_assessments_feedback_order_and_equal_budget():
    manifest, rows = pilot_data()
    rows[0]["feedback_at"] = rows[0]["answered_at"]
    rows[1]["feedback_shown"] = "true"
    rows[1]["feedback_at"] = rows[1]["answered_at"]
    rows.append(dict(rows[0], item_id="practice-1", prompted_at="2027-01-01T00:00:00+00:00"))

    result = validate_pilot_data(manifest, rows)

    assert result.valid is False
    assert any("strictly after answered_at" in error for error in result.errors)
    assert any("blind baseline cannot show feedback" in error for error in result.errors)
    assert any("training presentations; manifest budget is 3" in error for error in result.errors)


def test_validator_rejects_malformed_timestamps_with_row_field():
    manifest, rows = pilot_data()
    rows[0]["prompted_at"] = "garbage"

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("row 2: prompted_at must be a timezone-aware ISO-8601 timestamp" in error for error in result.errors)


def test_validator_rejects_exports_with_no_training_presentations():
    manifest, rows = pilot_data()
    rows = [row for row in rows if row["phase"] != "training"]

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert "completed study requires training presentations" in result.errors


def test_validator_requires_delayed_prompt_timestamp_before_answer():
    manifest, rows = pilot_data()
    rows[2]["prompted_at"] = ""
    rows[2]["answered_at"] = (
        datetime.fromisoformat(manifest["training_completed_at"]) + timedelta(seconds=1)
    ).isoformat()

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("delayed assessment requires prompted_at" in error for error in result.errors)


def test_validator_excludes_ineligible_frequency_rows_from_mix_contexts():
    manifest, rows = pilot_data()
    rows[0]["eligible"] = "false"
    rows[0]["exclusion_reason"] = "unverified scenario"
    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert result.counts["mix_tv_eligible_item_contexts"] == 0


def test_validator_rejects_conflicting_valid_references_for_repeated_training_item():
    manifest, rows = pilot_data()
    manifest["budget"] = 2
    for row in rows:
        row["budget"] = "2"
    repeated = dict(rows[0])
    repeated["prompted_at"] = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    repeated["answered_at"] = (datetime.now(timezone.utc) + timedelta(seconds=6)).isoformat()
    repeated["reference_frequencies"] = '{"Fold":0.7,"RaisePot":0.3}'
    rows.append(repeated)

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("verified frequency reference contradicts prior responses" in error for error in result.errors)
    assert result.counts["mix_tv_eligible_item_contexts"] == 0


def test_v2_requires_expected_arm_phases_and_pseudonymous_identity():
    manifest, rows = pilot_data()
    manifest["expected_arms"] = ["fixed", "random"]
    rows[0]["participant_id"] = "different-person"

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("participant_id differs" in error for error in result.errors)
    assert any("missing an expected arm or phase" in error for error in result.errors)


def test_v2_rejects_boolean_seed_and_budget_and_requires_timezone_aware_answers():
    manifest, rows = pilot_data()
    manifest["seed"] = True
    manifest["budget"] = True
    rows[0]["answered_at"] = "2026-12-22T13:00:00"

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("integer seed" in error for error in result.errors)
    assert any("positive integer" in error for error in result.errors)
    assert any("answered_at must be a timezone-aware" in error for error in result.errors)


def test_v2_requires_unique_presentation_id_and_evidence_references():
    manifest, rows = pilot_data()
    rows[1]["presentation_id"] = rows[0]["presentation_id"]
    rows[2]["frequency_evidence_id"] = " \t "
    rows[0]["ev_evidence_id"] = " \t "

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("duplicate presentation_id" in error for error in result.errors)
    assert any("frequency verification requires an evidence reference" in error for error in result.errors)
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 26


def test_v2_partial_export_suppresses_completed_study_metric_counts():
    manifest, rows = pilot_data()
    manifest["export_state"] = "partial"

    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert any("explicitly partial" in warning for warning in result.warnings)
    assert result.counts.get("frequency_score_claimed", 0) == 0
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 0


def test_v2_allows_explicit_unanswered_interruption_without_counting_it():
    manifest, rows = pilot_data()
    rows[0]["response_status"] = "interrupted"
    rows[0]["answered_at"] = ""
    rows[0]["chosen_action"] = ""
    rows[0]["chosen_frequencies"] = ""
    rows[0]["feedback_at"] = ""
    rows[0]["feedback_shown"] = "false"
    rows[0]["frequency_verified"] = "false"
    rows[0]["ev_verified"] = "false"
    rows[0]["reach_verified"] = "false"

    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert result.counts["presented"] == 27
    assert result.counts["answered"] == 26
    assert result.counts["eligible"] == 26


def test_v2_rejects_malformed_boolean_and_training_before_baseline_completion():
    manifest, rows = pilot_data()
    rows[0]["eligible"] = "garbage"
    rows[0]["prompted_at"] = rows[1]["prompted_at"]

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("eligible must be a boolean value" in error for error in result.errors)
    assert any("training began before baseline assessment completed" in error for error in result.errors)


def test_v2_requires_training_completion_after_latest_training_event():
    manifest, rows = pilot_data()
    manifest["training_completed_at"] = rows[0]["prompted_at"]

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("no earlier than the latest training event" in error for error in result.errors)


def test_v2_complete_export_requires_each_arm_phase_scenario():
    manifest, rows = pilot_data()
    rows[:] = [row for row in rows if row["presentation_id"] != "present-delayed-extra-1"]

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("missing an expected arm/phase/scenario" in error for error in result.errors)


def test_v2_requires_nonblank_string_presentation_id():
    manifest, rows = pilot_data()
    rows[0]["presentation_id"] = None
    rows[1]["presentation_id"] = "   "

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert sum("presentation_id must be a nonblank string" in error for error in result.errors) == 2


def test_v2_rejects_unhashable_manifest_assignment_values_without_crashing():
    for field in ("expected_arms", "expected_phases", "expected_scenarios"):
        manifest, rows = pilot_data()
        manifest[field] = [{}]

        result = validate_pilot_data(manifest, rows)

        assert not result.valid
        assert any(field in error for error in result.errors)


def test_v2_rejects_unhashable_export_state_and_nonstring_context_ids():
    manifest, rows = pilot_data()
    manifest["export_state"] = {}
    manifest["context"]["source_hash"] = []

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("export_state must be partial or complete" in error for error in result.errors)
    assert any("context requires context_id" in error for error in result.errors)


def test_v2_rejects_duplicate_or_blank_legal_actions():
    manifest, rows = pilot_data()
    manifest["items"][0]["legal_actions"] = ["Fold", "Fold"]

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("requires at least two unique legal actions" in error for error in result.errors)


def test_v2_rejects_unhashable_item_scenario_and_split_without_crashing():
    manifest, rows = pilot_data()
    manifest["items"][0]["scenario_id"] = {}
    manifest["items"][0]["split"] = {}

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("unknown scenario_id" in error for error in result.errors)
    assert any("split must be practice or holdout" in error for error in result.errors)


def test_v2_rejects_overflowing_verified_ev_without_crashing():
    manifest, rows = pilot_data()
    rows[0]["reference_evs"] = {"Fold": 10**10000, "RaisePot": 1}

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("verified EV must cover every legal action" in error for error in result.errors)


def test_complete_export_rejects_repeated_assessment_and_missing_provenance():
    manifest, rows = pilot_data()
    rows.append(dict(rows[1], presentation_id="another-baseline"))
    rows[0]["hero_hand"] = "different hand"
    result = validate_pilot_data(manifest, rows)
    assert not result.valid
    assert any("duplicate presentation_id or record" in error for error in result.errors)
    assert any("hero_hand differs from manifest" in error for error in result.errors)


def test_complete_export_requires_all_policies_and_heldout_items():
    manifest, rows = pilot_data()
    manifest["expected_arms"] = ["fixed"]
    result = validate_pilot_data(manifest, rows)
    assert not result.valid
    assert any("fixed, random, and adaptive" in error for error in result.errors)
    manifest, rows = pilot_data()
    manifest["items"].append(dict(manifest["items"][1], item_id="unassessed"))
    result = validate_pilot_data(manifest, rows)
    assert not result.valid
    assert any("held-out item assessment" in error for error in result.errors)


def test_holdout_references_must_agree_across_baseline_and_delayed():
    manifest, rows = pilot_data()
    rows[2]["reference_frequencies"] = '{"Fold":0.8,"RaisePot":0.2}'
    rows[2]["reference_evs"] = '{"Fold":-2,"RaisePot":2}'
    result = validate_pilot_data(manifest, rows)
    assert not result.valid
    assert any("verified frequency reference contradicts" in error for error in result.errors)
    assert any("verified ev reference contradicts" in error for error in result.errors)


def test_partial_export_checks_declared_completion_and_malformed_fields():
    manifest, rows = pilot_data()
    manifest["export_state"] = "partial"
    manifest["training_completed_at"] = rows[0]["prompted_at"]
    manifest["expected_arms"] = None
    manifest["items"][0]["legal_actions"] = None
    result = validate_pilot_data(manifest, rows)
    assert not result.valid
    assert any("no earlier than the latest training event" in error for error in result.errors)


def test_complete_pilot_requires_actual_node_context():
    manifest, rows = pilot_data()
    assert validate_pilot_data(manifest, rows).valid
    item = next(item for item in manifest["items"] if item["scenario_id"] == "BB_VS_BTN_OPEN")
    item.pop("source_node_id")
    item["pot"] = "unknown"
    item["open_size"] = float("nan")
    item["effective_stack"] = "50bb"
    errors = validate_pilot_data(manifest, rows).errors
    assert any("source_node_id" in error for error in errors)
    assert any("positive finite pot" in error for error in errors)
    assert any("positive finite open_size" in error for error in errors)
    assert any("effective_stack differs" in error for error in errors)


def test_partial_pilot_can_omit_unavailable_node_metadata():
    manifest, rows = pilot_data()
    manifest["export_state"] = "partial"
    manifest["context"].pop("effective_stack")
    for item in manifest["items"]:
        for field in ("source_node_id", "pot", "open_size"):
            item.pop(field, None)
    assert validate_pilot_data(manifest, rows).valid


@pytest.mark.parametrize("node", ["", "   ", "\t", None, True])
def test_complete_pilot_rejects_missing_or_blank_node_ids(node):
    manifest, rows = pilot_data()
    manifest["items"][0]["source_node_id"] = node
    assert any("source_node_id" in error for error in validate_pilot_data(manifest, rows).errors)


def test_complete_pilot_accepts_integer_node_id_and_equivalent_amounts():
    manifest, rows = pilot_data()
    manifest["items"][0].update(source_node_id=42, effective_stack="+1e2 BB", pot="+1.5e0bb")
    for row in rows:
        if row["item_id"] == manifest["items"][0]["item_id"]:
            row["effective_stack"] = "+1e2 BB"
    assert validate_pilot_data(manifest, rows).valid


@pytest.mark.parametrize("stack", ["100.0 BB", "1e2bb", "+100bb"])
def test_complete_pilot_compares_stack_amounts_in_the_same_unit(stack):
    manifest, rows = pilot_data()
    manifest["items"][0]["effective_stack"] = stack
    for row in rows:
        if row["item_id"] == manifest["items"][0]["item_id"]:
            row["effective_stack"] = stack
    assert validate_pilot_data(manifest, rows).valid


@pytest.mark.parametrize(
    "stack", ["100chips", "99bb", "100.00000000000000001bb", "nan", "1e999bb", "0bb", "1 " * 10000 + "x"]
)
def test_complete_pilot_rejects_different_or_invalid_stacks(stack):
    manifest, rows = pilot_data()
    manifest["items"][0]["effective_stack"] = stack
    assert any("effective_stack differs" in error for error in validate_pilot_data(manifest, rows).errors)


def test_documented_synthetic_rehearsal_runs():
    result = subprocess.run(
        [sys.executable, "-m", "scripts.validate_trainer_pilot", "--rehearse"],
        capture_output=True,
        text=True,
        check=True,
    )
    output = json.loads(result.stdout)
    assert output["valid"] and output["trainer_plan_rehearsal"] == "passed"
    assert output["human_outcomes_present"] is False
