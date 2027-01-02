#!/usr/bin/env python3
"""Validate pilot provenance/metric eligibility or rehearse with synthetic data."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from preflop_advisor.pilot_validation import SCENARIOS, SCHEMA, validate_pilot_data
from preflop_advisor.practice_study import (
    POLICIES,
    StudyAssignment,
    StudyComparison,
    StudyGenerationContext,
    StudyPolicy,
    StudyProgress,
)


def _synthetic_rehearsal() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Produce contract-shaped fixture data only; never saved as human outcomes."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    scenarios = sorted(SCENARIOS)
    items = _synthetic_items(scenarios)
    manifest = _synthetic_manifest(items, now)
    rows = _synthetic_rows(items, scenarios, now, manifest)
    return manifest, rows


def _synthetic_items(scenarios: list[str]) -> list[dict[str, Any]]:
    items = []
    for index, scenario in enumerate(scenarios):
        for repetition in range(2):
            items.append(
                {
                    "item_id": f"synthetic-practice-{index}-{repetition}",
                    "scenario_id": scenario,
                    "family_id": f"synthetic-practice-family-{index}-{repetition}",
                    "split": "practice",
                    "legal_actions": ["Fold", "RaisePot"],
                }
            )
        items.append(
            {
                "item_id": f"synthetic-holdout-{index}",
                "scenario_id": scenario,
                "family_id": f"synthetic-holdout-family-{index}",
                "split": "holdout",
                "legal_actions": ["Fold", "RaisePot"],
            }
        )
    for item in items:
        item.update(
            position="BTN",
            hero_hand="AsKsQsJs",
            action_prefix="[]",
            effective_stack="100bb",
            source_node_id=f"synthetic-{item['item_id']}",
            pot="1.5bb",
            open_size="2.5bb",
        )
    return items


def _synthetic_manifest(items: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "run_id": "synthetic-rehearsal",
        "participant_id": "synthetic-participant",
        "expected_arms": list(POLICIES),
        "expected_phases": ["baseline", "training", "delayed_assessment"],
        "expected_scenarios": sorted(SCENARIOS),
        "export_state": "complete",
        "seed": 19,
        "budget": 6,
        "assessment_delay_seconds": 7 * 24 * 60 * 60,
        "training_completed_at": (now + timedelta(seconds=40)).isoformat(),
        "context": {
            "context_id": "synthetic-context",
            "source_id": "synthetic-source",
            "source_hash": "synthetic-only",
            "artifact_id": "synthetic-artifact",
            "variant": "PLO4",
            "players": 6,
            "blinds": "0.5/1",
            "antes": "0",
            "rake": "none",
            "effective_stack": "100bb",
        },
        "items": items,
    }


def _synthetic_rows(
    items: list[dict[str, Any]], scenarios: list[str], now: datetime, manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = []
    for index, scenario in enumerate(scenarios):
        phase_items = [
            ("training", f"synthetic-practice-{index}-0", now + timedelta(seconds=repetition * 20))
            for repetition in range(2)
        ] + [
            ("baseline", f"synthetic-holdout-{index}", now - timedelta(days=8)),
            ("delayed_assessment", f"synthetic-holdout-{index}", now + timedelta(days=8)),
        ]
        for phase, item_id, prompt in phase_items:
            item = next(candidate for candidate in items if candidate["item_id"] == item_id)
            rows.append(_synthetic_row(manifest, item, phase, prompt))
    return _expand_synthetic_rows(rows, items, manifest)


def _expand_synthetic_rows(
    rows: list[dict[str, Any]], items: list[dict[str, Any]], manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    by_id = {item["item_id"]: item for item in items}
    for row in rows:
        item = by_id[row["item_id"]]
        row.update({field: item[field] for field in ("position", "hero_hand", "action_prefix", "effective_stack")})
        row.update({field: manifest["context"][field] for field in ("variant", "players", "blinds", "antes", "rake")})
    return [
        dict(row, arm=policy, presentation_id=f"{policy}-{row['presentation_id']}")
        for policy in POLICIES
        for row in rows
    ]


def _synthetic_row(manifest: dict[str, Any], item: dict[str, Any], phase: str, prompt: datetime) -> dict[str, Any]:
    item_id = item["item_id"]
    scenario = item["scenario_id"]
    return {
        "run_id": manifest["run_id"],
        "participant_id": manifest["participant_id"],
        "presentation_id": f"{phase}-{item_id}-{prompt.isoformat()}",
        "artifact_id": "synthetic-artifact",
        "seed": str(manifest["seed"]),
        "budget": str(manifest["budget"]),
        "arm": "fixed",
        "phase": phase,
        "item_id": item_id,
        "scenario_id": scenario,
        "family_id": item["family_id"],
        "source_id": "synthetic-source",
        "source_hash": "synthetic-only",
        "context_id": "synthetic-context",
        "eligible": "true",
        "exclusion_reason": "",
        "prompted_at": prompt.isoformat(),
        "answered_at": (prompt + timedelta(seconds=12)).isoformat(),
        "feedback_at": (prompt + timedelta(seconds=13)).isoformat() if phase == "training" else "",
        "chosen_action": "Fold",
        "chosen_frequencies": '{"Fold":0.5,"RaisePot":0.5}',
        "reference_frequencies": '{"Fold":0.5,"RaisePot":0.5}',
        "frequency_verified": "true",
        "frequency_evidence_id": "synthetic-frequency-reference",
        "reference_evs": "",
        "ev_verified": "false",
        "reach_verified": "false",
        "ev_evidence_id": "",
        "reach_evidence_id": "",
        "feedback_shown": "true" if phase == "training" else "false",
        "response_status": "answered",
    }


def _rehearse_trainer_plan() -> None:
    """Exercise seeded schedules, JSON resume, equal budget, and the blind delay."""
    practice = tuple(f"p-{scenario}-{repeat}" for scenario in sorted(SCENARIOS) for repeat in range(2))
    holdout = tuple(f"h-{scenario}" for scenario in sorted(SCENARIOS))
    assignment = StudyAssignment(
        seed=19, budget=6, practice_ids=practice, holdout_ids=holdout, assessment_delay_seconds=60
    )
    moment = datetime.now(timezone.utc).replace(microsecond=0)
    arms = {policy: _complete_policy_assignment(assignment, policy, moment) for policy in POLICIES}
    comparison = StudyComparison.from_delayed_assessments(arms)
    if comparison.budget != assignment.budget or comparison.holdout_ids != assignment.holdout_ids:
        raise RuntimeError("delayed comparison did not preserve the shared assignment")


def _complete_policy_assignment(assignment: StudyAssignment, policy: StudyPolicy, moment: datetime) -> StudyProgress:
    progress = StudyProgress.start(assignment, policy)
    # This context identifies the synthetic fixture only. It makes no claim about a real publication.
    progress.generation_context = StudyGenerationContext(
        "synthetic", "0" * 64, "synthetic-context", "synthetic", "synthetic", "synthetic", True, True
    )
    for attempt in range(assignment.budget):
        item_id = progress.next_item_id()
        if item_id is None:
            raise RuntimeError(f"{policy} ended before its budget")
        progress.record(
            0.0,
            frequency_brier=0.0,
            item_id=item_id,
            chosen_action="Fold",
            target_frequencies={"Fold": 0.5, "RaisePot": 0.5},
            answered_at=moment + timedelta(seconds=attempt + 1),
        )
        if attempt == 0:
            progress = StudyProgress.from_json(progress.to_json())
    _complete_blind_assessment(progress, assignment, policy, moment)
    return progress


def _complete_blind_assessment(
    progress: StudyProgress, assignment: StudyAssignment, policy: StudyPolicy, moment: datetime
) -> None:
    if progress.completed != assignment.budget or not progress.completed_at:
        raise RuntimeError(f"{policy} did not complete its equal budget")
    if progress.assessment_ids(moment + timedelta(seconds=59)):
        raise RuntimeError("held-out assessment opened before the configured delay")
    available = datetime.fromisoformat(progress.completed_at) + timedelta(seconds=60)
    if progress.assessment_ids(available) != assignment.holdout_ids:
        raise RuntimeError("held-out assessment did not open after the configured delay")
    for item_id in assignment.holdout_ids:
        progress.record_assessment(item_id, 0.0, frequency_brier=0.0, answered_at=available)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="versioned input manifest JSON")
    parser.add_argument("--responses", type=Path, help="item-level CSV export")
    parser.add_argument("--rehearse", action="store_true", help="validate a synthetic end-to-end fixture")
    args = parser.parse_args(argv)
    if args.rehearse:
        if args.manifest or args.responses:
            parser.error("--rehearse cannot be combined with --manifest or --responses")
        manifest, rows = _synthetic_rehearsal()
        _rehearse_trainer_plan()
        synthetic = True
    elif args.manifest and args.responses:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        with args.responses.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        synthetic = False
    else:
        parser.error("provide --manifest and --responses, or --rehearse")
    result = validate_pilot_data(manifest, rows)
    print(
        json.dumps(
            {
                "valid": result.valid,
                "mode": "synthetic rehearsal" if synthetic else "pilot export validation",
                "trainer_plan_rehearsal": "passed" if synthetic else "not run",
                "human_outcomes_present": False if synthetic else "not assessed by validator",
                "reference_certification": "not independently certified; evidence IDs are traceability references",
                "counts": result.counts,
                "warnings": result.warnings,
                "errors": result.errors,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if result.valid else 1


if __name__ == "__main__":
    sys.exit(main())
