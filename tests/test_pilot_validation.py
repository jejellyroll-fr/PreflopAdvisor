from datetime import datetime, timedelta, timezone

from preflop_advisor.pilot_validation import SCENARIOS, SCHEMA, validate_pilot_data


def pilot_data():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    manifest = {
        "schema": SCHEMA,
        "run_id": "run-1",
        "participant_id": "participant-pseudonym-1",
        "expected_arms": ["fixed"],
        "expected_phases": ["baseline", "training", "delayed_assessment"],
        "export_state": "complete",
        "seed": 7,
        "budget": 1,
        "assessment_delay_seconds": 10,
        "training_completed_at": now.isoformat(),
        "context": {
            "context_id": "ctx",
            "source_id": "source",
            "source_hash": "sha256:test",
            "artifact_id": "artifact-1",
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
        "budget": "1",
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
            prompted_at=(now + timedelta(seconds=10)).isoformat(),
            answered_at=(now + timedelta(seconds=11)).isoformat(),
            feedback_shown="false",
            feedback_at="",
        ),
    ]
    return manifest, rows


def test_validator_accepts_versioned_provenance_and_keeps_metric_gates_separate():
    manifest, rows = pilot_data()
    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert result.counts["frequency_score_claimed"] == 3
    assert result.counts["economic_claimed_with_evidence_refs"] == 3


def test_validator_refuses_ev_without_verified_reach_and_complete_actions():
    manifest, rows = pilot_data()
    rows[0]["reach_verified"] = "false"
    rows[1]["reference_evs"] = '{"Fold":-1}'

    result = validate_pilot_data(manifest, rows)

    assert result.valid is False
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 1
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
    assert any("training presentations; manifest budget is 1" in error for error in result.errors)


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
    rows[2]["frequency_evidence_id"] = ""
    rows[0]["ev_evidence_id"] = ""

    result = validate_pilot_data(manifest, rows)

    assert not result.valid
    assert any("duplicate presentation_id" in error for error in result.errors)
    assert any("frequency verification requires an evidence reference" in error for error in result.errors)
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 2


def test_v2_partial_export_suppresses_completed_study_metric_counts():
    manifest, rows = pilot_data()
    manifest["export_state"] = "partial"

    result = validate_pilot_data(manifest, rows)

    assert result.valid
    assert any("explicitly partial" in warning for warning in result.warnings)
    assert result.counts.get("frequency_score_claimed", 0) == 0
    assert result.counts.get("economic_claimed_with_evidence_refs", 0) == 0
