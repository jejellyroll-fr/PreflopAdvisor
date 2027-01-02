"""Import-boundary tests for poker-eval's versioned analysis rows."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from preflop_advisor.poker_eval_analysis import (
    AnalysisImportError,
    inspect_analysis_jsonl,
)


def digest(number: int) -> str:
    return f"{number:064x}"


def context(context_hash: str | None = None) -> dict:
    return {
        "schema": "pe-strategy-context/v1",
        "decision_context_hash": context_hash or digest(1),
        "game_id": 1,
        "variant_id": 1,
        "deck_card_count": 52,
        "street_id": 0,
        "acting_seat": 0,
        "seat_count": 2,
        "board_card_count": 0,
        "board_mask": "0x0000000000000000",
        "legal_action_count": 3,
        "hashes": {
            name: digest(index + 2)
            for index, name in enumerate(
                (
                    "canonical_game",
                    "game_tree",
                    "frozen_policy",
                    "ordered_history",
                    "seat_state",
                    "pot_commitments_stacks",
                    "rules",
                    "payoff",
                    "rake",
                    "antes",
                    "legal_actions",
                    "range_provenance",
                    "chance_provenance",
                )
            )
        },
    }


def row(ordinal: int, **overrides) -> dict:
    result = {
        "schema": "pe-strategy-analysis-row/v1",
        "decision_context": context(),
        "context_identity_status": "complete_references_unverified",
        "source_sha256": digest(30),
        "hand_mapping_sha256": digest(31),
        "weight_provenance_sha256": digest(32),
        "ordinal": ordinal,
        "hand_mapping": "abstraction_key",
        "hand_id": f"0x{ordinal + 1:016x}",
        "weight_kind": "unit_fallback_unverified",
        "weight_semantics_status": "synthetic_unverified_fallback",
        "reach_weight": 1.0,
        "conditional_action_ev_available": False,
        "conditional_action_ev_status": "not_provided_for_row",
        "action_probabilities": [
            {"action": "fold", "probability": 0.1},
            {"action": "call", "probability": 0.2},
            {"action": "raise_to:2bb", "probability": 0.7},
        ],
    }
    result.update(overrides)
    return result


def write_rows(tmp_path, rows) -> str:
    path = tmp_path / "analysis.jsonl"
    path.write_text("".join(json.dumps(item, separators=(",", ":")) + "\n" for item in rows))
    return str(path)


def summary_with_test_replay(inspection):
    # Synthetic proof for arithmetic tests only. Native replay is tested separately.
    from preflop_advisor.poker_eval_replay import ReplayEvidence

    proof = ReplayEvidence(
        inspection.artifact_sha256, inspection.source_sha256, inspection.decision_context_hash, "0" * 64
    )
    return inspection.weighted_summary(replay=proof)


def exact_reach_row(ordinal: int, hand_id: str, reach_weight: float, probabilities: list[float], *, with_ev=False):
    result = row(
        ordinal,
        context_identity_status="component_artifacts_verified",
        context_artifact_manifest_sha256=digest(33),
        hand_mapping="concrete_mask",
        hand_card_count=4,
        hand_id=hand_id,
        weight_kind="realization_reach",
        weight_semantics_status="exact_traversal_for_supplied_game_and_context_artifacts_verified",
        reach_weight=reach_weight,
        conditional_action_ev_available=with_ev,
        conditional_action_ev_status=("bound_to_source_context_and_actions" if with_ev else "not_provided_for_row"),
        action_probabilities=[
            {"action": action, "probability": probability}
            for action, probability in zip(("fold", "call", "raise_to:2bb"), probabilities)
        ],
    )
    if with_ev:
        result["conditional_action_ev_provenance_sha256"] = digest(40)
        result["conditional_action_ev_units"] = "bb"
        result["ev_source_digest_verified"] = True
        for action_row, value in zip(result["action_probabilities"], (1.0, 2.0, 3.0)):
            action_row["conditional_action_ev"] = value
    return result


def producer_eligibility(**overrides) -> dict:
    result = {
        "schema": "pe-strategy-analysis-eligibility/v1",
        "display": True,
        "weighted_aggregation": True,
        "economic_grading": False,
        "full_tree_navigation": False,
        "refusal_reasons": ["partial_conditional_ev", "full_tree_transitions_unverified"],
    }
    result.update(overrides)
    return result


def test_streams_one_context_and_keeps_unverified_unit_weights_diagnostic(tmp_path):
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [row(0), row(1)]))

    assert inspection.row_count == 2
    assert inspection.hand_mapping == "abstraction_key"
    assert inspection.context_artifacts_verified is False
    assert inspection.weight_kind == "unit_fallback_unverified"
    assert inspection.trainer_compatible is False
    assert inspection.scoring_state == "diagnostic-only"
    streamed = list(inspection.iter_rows())
    assert [item.ordinal for item in streamed] == [0, 1]
    assert streamed[0].reach_usable is False
    assert streamed[0].ev_diagnostic_only is False
    assert streamed[0].conditional_ev_units is None


def test_imports_independently_checked_native_plo4_profile_as_diagnostic_rows():
    fixture = Path(__file__).parent / "fixtures" / "poker-eval" / "plo4_profile_native_v1.jsonl"

    inspection = inspect_analysis_jsonl(fixture)

    assert inspection.row_count == 1
    assert inspection.source_sha256 == inspection.frozen_policy_hash
    assert inspection.hand_mapping == "concrete_mask"
    assert inspection.hand_card_count == 4
    assert inspection.context_identity_status == "complete_references_unverified"
    assert inspection.context_artifacts_verified is False
    assert inspection.weight_kind == "realization_reach"
    assert inspection.weight_semantics_status == "caller_declared_unverified"
    assert inspection.trainer_compatible is False
    assert inspection.scoring_state == "diagnostic-only"

    row = next(inspection.iter_rows())
    assert row.hand_id == "0x000c001800000000"
    assert row.reach_usable is False
    assert row.ev_diagnostic_only is True
    assert row.conditional_ev_units == "chips"
    assert [(action.descriptor, action.probability) for action in row.actions] == [
        ("bet:5chips", 0.0),
        ("check", 1.0),
    ]
    assert [action.conditional_ev for action in row.actions] == [6.25, 1.8125000000000009]

    summary = inspection.weighted_summary()
    assert summary.weighted_status == "unavailable_unverified_reach"
    assert summary.weighted_action_probabilities is None
    assert summary.weighted_conditional_action_evs is None
    assert summary.row_mean_action_probabilities == (("bet:5chips", 0.0), ("check", 1.0))


def test_frequency_only_concrete_rows_do_not_invent_action_values(tmp_path):
    item = exact_reach_row(0, "0x000000000000000f", 1.0, [0.2, 0.3, 0.5])

    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    imported = next(inspection.iter_rows())
    assert inspection.weighted_summary().weighted_status == "unavailable_local_replay_required"
    assert inspection.weighted_summary().weighted_action_probabilities is None
    summary = summary_with_test_replay(inspection)

    assert imported.hand_mapping == "concrete_mask"
    assert imported.reach_usable is True
    assert imported.ev_diagnostic_only is False
    assert all(action.conditional_ev is None for action in imported.actions)
    assert summary.weighted_action_probabilities == (
        ("fold", 0.2),
        ("call", 0.3),
        ("raise_to:2bb", 0.5),
    )
    assert summary.weighted_ev_coverage == 0.0
    assert summary.weighted_conditional_action_evs == (
        ("fold", None),
        ("call", None),
        ("raise_to:2bb", None),
    )


def test_weighted_summary_uses_only_verified_exact_reach_and_reports_ev_coverage(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.25, [1.0, 0.0, 0.0]),
        exact_reach_row(1, "0x000000000000001e", 0.75, [0.0, 1.0, 0.0], with_ev=True),
    ]

    summary = summary_with_test_replay(inspect_analysis_jsonl(write_rows(tmp_path, rows)))

    assert summary.weighted_status == "replay_verified_exact_reach_over_supplied_rows"
    assert summary.coverage_scope == "supplied_rows_only"
    assert summary.weight_kind == "realization_reach"
    assert summary.positive_reach_rows == 2
    assert summary.zero_reach_rows == 0
    assert summary.row_mean_action_probabilities == (("fold", 0.5), ("call", 0.5), ("raise_to:2bb", 0.0))
    assert summary.weighted_action_probabilities == (("fold", 0.25), ("call", 0.75), ("raise_to:2bb", 0.0))
    assert summary.weighted_ev_coverage == 0.75
    assert summary.weighted_conditional_action_evs == (("fold", 1.0), ("call", 2.0), ("raise_to:2bb", 3.0))
    assert summary.conditional_ev_status == "diagnostic-only"


@pytest.mark.parametrize("weights", [(1.1,), (1e300,), (0.6, 0.5)])
def test_exact_joint_reach_cannot_exceed_context_probability(tmp_path, weights):
    rows = [exact_reach_row(i, f"0x{15 << i:016x}", weight, [1.0, 0.0, 0.0]) for i, weight in enumerate(weights)]
    with pytest.raises(AnalysisImportError, match="exact joint reach mass exceeds one"):
        inspect_analysis_jsonl(write_rows(tmp_path, rows))


def test_exact_joint_reach_allows_rounding_without_renormalizing(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.4, [1.0, 0.0, 0.0]),
        exact_reach_row(1, "0x000000000000001e", 0.6000000005, [0.0, 1.0, 0.0]),
    ]
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, rows))
    assert [row.reach_weight for row in inspection.iter_rows()] == [0.4, 0.6000000005]


@pytest.mark.parametrize(
    "field, label",
    [
        ("context_artifact_manifest_sha256", "context artifact manifest"),
        ("weight_provenance_sha256", "weight provenance"),
        ("conditional_action_ev_provenance_sha256", "conditional EV provenance"),
    ],
)
def test_single_context_rejects_mixed_provenance(tmp_path, field, label):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.4, [1.0, 0.0, 0.0], with_ev=True),
        exact_reach_row(1, "0x000000000000001e", 0.6, [0.0, 1.0, 0.0], with_ev=True),
    ]
    rows[1][field] = digest(99)
    with pytest.raises(AnalysisImportError, match=label):
        inspect_analysis_jsonl(write_rows(tmp_path, rows))


def test_conditional_ev_provenance_is_pinned_after_missing_rows(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.3, [1.0, 0.0, 0.0]),
        exact_reach_row(1, "0x000000000000001e", 0.3, [0.0, 1.0, 0.0], with_ev=True),
        exact_reach_row(2, "0x000000000000002d", 0.3, [0.0, 1.0, 0.0], with_ev=True),
    ]
    assert inspect_analysis_jsonl(write_rows(tmp_path, rows)).rows_with_ev == 2
    rows[2]["conditional_action_ev_provenance_sha256"] = digest(99)
    with pytest.raises(AnalysisImportError, match="conditional EV provenance"):
        inspect_analysis_jsonl(write_rows(tmp_path, rows))



@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("conditional_action_ev_status", "bound_to_solution_context_and_actions", "EV binding status"),
        ("ev_source_digest_verified", False, "EV source digest status"),
    ],
)
@pytest.mark.parametrize("leading_missing", [False, True])
def test_ev_provenance_status_is_consistent_across_available_rows(tmp_path, field, value, message, leading_missing):
    def with_ev(ordinal):
        return exact_reach_row(ordinal, f"0x{15 << (ordinal * 4):016x}", 0.2, [1.0, 0.0, 0.0], with_ev=True)

    rows = [with_ev(0), with_ev(1)]
    if leading_missing:
        rows.insert(0, exact_reach_row(2, "0x0000000000000f00", 0.2, [1.0, 0.0, 0.0]))
        for ordinal, item in enumerate(rows):
            item["ordinal"] = ordinal
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, rows))
    assert inspection.conditional_ev_status == "bound_to_source_context_and_actions"
    assert inspection.conditional_ev_provenance_sha256 == digest(40)
    assert inspection.ev_source_digest_verified is True
    assert list(inspection.iter_rows())[-1].ev_source_digest_verified is True
    rows[-1][field] = value
    with pytest.raises(AnalysisImportError, match=message):
        inspect_analysis_jsonl(write_rows(tmp_path, rows))


def test_unavailable_ev_has_no_provenance_status(tmp_path):
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [row(0)]))
    assert inspection.conditional_ev_status is None
    assert inspection.conditional_ev_provenance_sha256 is None
    assert inspection.ev_source_digest_verified is None
    assert next(inspection.iter_rows()).ev_source_digest_verified is None

def test_unverified_weights_are_not_treated_as_probabilities(tmp_path):
    item = row(0, weight_kind="range_prior", weight_semantics_status="caller_declared_unverified", reach_weight=3.0)
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    assert next(inspection.iter_rows()).reach_weight == 3.0
    assert inspection.weighted_summary().weighted_action_probabilities is None


def test_producer_scoring_capabilities_are_preserved_without_enabling_grading(tmp_path):
    item = row(0, eligibility=producer_eligibility())

    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))

    assert inspection.producer_eligibility is not None
    assert inspection.producer_eligibility.display is True
    assert inspection.producer_eligibility.weighted_aggregation is True
    assert inspection.producer_eligibility.economic_grading is False
    assert inspection.producer_eligibility.full_tree_navigation is False
    assert inspection.trainer_compatible is False
    assert inspection.scoring_state == "diagnostic-only"


def test_producer_can_disable_weighted_aggregation_for_verified_reach(tmp_path):
    item = exact_reach_row(0, "0x000000000000000f", 1.0, [0.2, 0.3, 0.5])
    item["eligibility"] = producer_eligibility(weighted_aggregation=False, refusal_reasons=["reach_not_complete"])

    summary = inspect_analysis_jsonl(write_rows(tmp_path, [item])).weighted_summary()

    assert summary.weighted_action_probabilities is None
    assert summary.weighted_status == "producer_marks_weighted_aggregation_unsupported"


def test_analysis_rows_must_agree_on_producer_scoring_capabilities(tmp_path):
    first = row(0, eligibility=producer_eligibility())
    second = row(
        1,
        hand_id="0x0000000000000002",
        eligibility=producer_eligibility(economic_grading=True, refusal_reasons=[]),
    )

    with pytest.raises(AnalysisImportError, match="mixed scoring eligibility"):
        inspect_analysis_jsonl(write_rows(tmp_path, [first, second]))


@pytest.mark.parametrize(
    "eligibility_value, message",
    [
        ({"schema": "pe-strategy-analysis-eligibility/v2"}, "unsupported or malformed"),
        ({"schema": "pe-strategy-analysis-eligibility/v1", "display": 1}, "capabilities must be booleans"),
        ({**producer_eligibility(), "refusal_reasons": ["duplicate", "duplicate"]}, "refusal reasons are invalid"),
    ],
)
def test_rejects_malformed_producer_scoring_capabilities(tmp_path, eligibility_value, message):
    item = row(0, eligibility=eligibility_value)

    with pytest.raises(AnalysisImportError, match=message):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


def test_weighted_summary_does_not_promote_unverified_unit_fallback(tmp_path):
    rows = [row(0), row(1, hand_id="0x0000000000000002")]

    summary = inspect_analysis_jsonl(write_rows(tmp_path, rows)).weighted_summary()

    assert summary.weighted_status == "unavailable_unverified_reach"
    assert summary.weighted_action_probabilities is None
    assert summary.weighted_ev_coverage is None
    assert summary.row_mean_action_probabilities == (("fold", 0.1), ("call", 0.2), ("raise_to:2bb", 0.7))


def test_weighted_summary_reports_zero_reach_mass_without_dividing_by_zero(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.0, [1.0, 0.0, 0.0]),
        exact_reach_row(1, "0x000000000000001e", 0.0, [0.0, 1.0, 0.0]),
    ]

    summary = summary_with_test_replay(inspect_analysis_jsonl(write_rows(tmp_path, rows)))

    assert summary.weighted_status == "zero_reach_mass"
    assert summary.positive_reach_rows == 0
    assert summary.zero_reach_rows == 2
    assert summary.weighted_action_probabilities is None
    assert summary.weighted_ev_coverage is None


def test_weighted_conditional_ev_mean_stays_finite_for_large_finite_rows(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 0.5, [1.0, 0.0, 0.0], with_ev=True),
        exact_reach_row(1, "0x000000000000001e", 0.5, [0.0, 1.0, 0.0], with_ev=True),
    ]
    for item in rows:
        for action in item["action_probabilities"]:
            action["conditional_action_ev"] = 1e308

    summary = summary_with_test_replay(inspect_analysis_jsonl(write_rows(tmp_path, rows)))

    assert summary.weighted_conditional_action_evs == (
        ("fold", 1e308),
        ("call", 1e308),
        ("raise_to:2bb", 1e308),
    )


def test_tiny_positive_priced_reach_retains_conditional_evs(tmp_path):
    rows = [
        exact_reach_row(0, "0x000000000000000f", 1e-320, [1.0, 0.0, 0.0], with_ev=True),
        exact_reach_row(1, "0x000000000000001e", 1.0, [0.0, 1.0, 0.0]),
    ]
    summary = summary_with_test_replay(inspect_analysis_jsonl(write_rows(tmp_path, rows)))
    assert summary.weighted_ev_coverage == 1e-320
    assert summary.weighted_conditional_action_evs == (("fold", 1.0), ("call", 2.0), ("raise_to:2bb", 3.0))


def test_ev_coverage_preserves_representable_subnormal_totals():
    from preflop_advisor.poker_eval_analysis import _ev_coverage

    assert 1e-300 / 1e24 == 0
    assert _ev_coverage(1, 20, 1e24, 1e-300) == 2e-323
    assert _ev_coverage(0, 0, 0, 0) is None
    assert _ev_coverage(1, 0, 1, 0) == 0


def test_bound_conditional_ev_is_preserved_but_never_becomes_a_grade(tmp_path):
    item = row(
        0,
        conditional_action_ev_available=True,
        conditional_action_ev_status="bound_to_source_context_and_actions",
        conditional_action_ev_provenance_sha256=digest(40),
        conditional_action_ev_units="bb",
        ev_source_digest_verified=True,
        action_probabilities=[
            {"action": "fold", "probability": 0.1, "conditional_action_ev": 3.0},
            {"action": "call", "probability": 0.2, "conditional_action_ev": 3.0},
            {"action": "raise_to:2bb", "probability": 0.7, "conditional_action_ev": 3.0},
        ],
    )

    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    parsed = next(inspection.iter_rows())

    assert inspection.rows_with_ev == 1
    assert inspection.conditional_ev_units == "bb"
    assert [action.conditional_ev for action in parsed.actions] == [3.0, 3.0, 3.0]
    assert parsed.ev_diagnostic_only is True
    assert parsed.conditional_ev_units == "bb"
    assert inspection.trainer_compatible is False


def test_conditional_ev_units_must_be_uniform_for_one_context(tmp_path):
    first = row(
        0,
        conditional_action_ev_available=True,
        conditional_action_ev_status="bound_to_source_context_and_actions",
        conditional_action_ev_provenance_sha256=digest(40),
        conditional_action_ev_units="bb",
        ev_source_digest_verified=True,
        action_probabilities=[
            {"action": "fold", "probability": 0.1, "conditional_action_ev": 3.0},
            {"action": "call", "probability": 0.2, "conditional_action_ev": 3.0},
            {"action": "raise_to:2bb", "probability": 0.7, "conditional_action_ev": 3.0},
        ],
    )
    second = json.loads(json.dumps(first))
    second["ordinal"] = 1
    second["hand_id"] = "0x0000000000000002"
    second["conditional_action_ev_units"] = "chips"

    with pytest.raises(AnalysisImportError, match="conditional-EV units"):
        inspect_analysis_jsonl(write_rows(tmp_path, [first, second]))


def test_analysis_inspection_can_be_cancelled_at_the_row_boundary(tmp_path):
    path = write_rows(tmp_path, [row(0), row(1)])

    with pytest.raises(InterruptedError, match="cancelled"):
        inspect_analysis_jsonl(path, cancelled=lambda: True)


def test_weighted_summary_can_be_cancelled_before_aggregating_rows(tmp_path):
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [row(0), row(1)]))

    with pytest.raises(InterruptedError, match="cancelled"):
        inspection.weighted_summary(cancelled=lambda: True)


def test_analysis_import_worker_returns_diagnostic_inspection(tmp_path, qtbot):
    from preflop_advisor.background_jobs import StrategyAnalysisImportJob

    path = write_rows(tmp_path, [row(0), row(1)])
    job = StrategyAnalysisImportJob(7, path)
    with qtbot.waitSignal(job.completed, timeout=5000) as result:
        job.start()

    request_id, inspection, summary, preview = result.args
    assert request_id == 7
    assert inspection.row_count == 2
    assert summary.weighted_status == "unavailable_unverified_reach"
    assert inspection.trainer_compatible is False
    assert len(preview) == 2


def test_analytics_renders_imported_analysis_as_diagnostic_rows(tmp_path, qtbot):
    from PySide6.QtWidgets import QLabel, QTableWidget

    from preflop_advisor.analytics_panel import AnalyticsPanel

    inspection = inspect_analysis_jsonl(
        write_rows(
            tmp_path,
            [
                row(0, eligibility=producer_eligibility()),
                row(1, hand_id="0x0000000000000002", eligibility=producer_eligibility()),
            ],
        )
    )
    summary = inspection.weighted_summary()
    preview = tuple(inspection.iter_rows())
    panel = AnalyticsPanel(lambda: None, {})
    qtbot.addWidget(panel)
    panel.show()
    dialog = panel.show_strategy_analysis(inspection, summary, preview)
    qtbot.addWidget(dialog)

    tables = dialog.findChildren(QTableWidget)
    text = "\n".join(label.text() for label in dialog.findChildren(QLabel))
    assert dialog.isVisible()
    assert len(tables) == 2
    assert tables[0].rowCount() == 3
    assert tables[1].rowCount() == 2
    assert "diagnostic-only" in text
    assert "No economic grade" in text
    assert "economic grading=False" in text

    dialog.close()
    panel.close()


def test_analytics_does_not_render_a_producer_refused_context(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from preflop_advisor.analytics_panel import AnalyticsPanel

    eligibility = producer_eligibility(display=False, refusal_reasons=["unsupported_action_mapping"])
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [row(0, eligibility=eligibility)]))
    panel = AnalyticsPanel(lambda: None, {})
    qtbot.addWidget(panel)
    panel._analysis_request_id = 7
    messages = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, title, text: messages.append((title, text)),
    )
    monkeypatch.setattr(
        panel,
        "show_strategy_analysis",
        lambda *_args: pytest.fail("a producer-refused context must not be rendered"),
    )

    panel.finish_strategy_analysis_import(7, inspection, inspection.weighted_summary(), tuple(inspection.iter_rows()))

    assert messages == [
        (
            "Analysis is not display-eligible",
            "Poker-eval marked this context as not eligible for display: unsupported_action_mapping.",
        )
    ]
    panel.close()


def test_optional_ev_rows_can_share_a_context_with_ev_rows(tmp_path):
    with_ev = row(
        1,
        conditional_action_ev_available=True,
        conditional_action_ev_status="bound_to_source_context_and_actions",
        conditional_action_ev_provenance_sha256=digest(40),
        conditional_action_ev_units="bb",
        ev_source_digest_verified=True,
        action_probabilities=[
            {"action": "fold", "probability": 0.1, "conditional_action_ev": 3.0},
            {"action": "call", "probability": 0.2, "conditional_action_ev": 3.0},
            {"action": "raise_to:2bb", "probability": 0.7, "conditional_action_ev": 3.0},
        ],
    )
    with_ev["hand_id"] = "0x0000000000000002"

    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [row(0), with_ev]))

    assert inspection.conditional_ev_units == "bb"
    assert [item.conditional_ev_units for item in inspection.iter_rows()] == [None, "bb"]


def test_hand_mapping_digest_must_be_uniform_for_one_context(tmp_path):
    second = row(1, hand_mapping_sha256=digest(99), hand_id="0x0000000000000002")

    with pytest.raises(AnalysisImportError, match="hand mapping identity"):
        inspect_analysis_jsonl(write_rows(tmp_path, [row(0), second]))


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda item: item.update(schema="pe-strategy-analysis-row/v2"), "schema"),
        (lambda item: item.update(source_sha256="unknown"), "SHA-256"),
        (lambda item: item.update(ordinal=4), "sequential ordinal"),
        (
            lambda item: item.update(
                weight_kind="unit_fallback_unverified",
                weight_semantics_status="exact_traversal_for_supplied_game_and_context_artifacts_verified",
            ),
            "exact reach",
        ),
        (
            lambda item: item.update(
                action_probabilities=[
                    {"action": "fold", "probability": 0.2},
                    {"action": "call", "probability": 0.2},
                    {"action": "raise_to:2bb", "probability": 0.2},
                ]
            ),
            "sum to one",
        ),
    ],
)
def test_rejects_malformed_or_unsupported_rows(tmp_path, mutate, message):
    item = row(0)
    mutate(item)

    with pytest.raises(AnalysisImportError, match=message):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


def test_rejects_swapped_action_columns_between_rows(tmp_path):
    second = row(1)
    second["action_probabilities"][0], second["action_probabilities"][1] = (
        second["action_probabilities"][1],
        second["action_probabilities"][0],
    )

    with pytest.raises(AnalysisImportError, match="ordered action descriptors"):
        inspect_analysis_jsonl(write_rows(tmp_path, [row(0), second]))


def test_rejects_context_drift_duplicate_mapping_and_nonfinite_values(tmp_path):
    stale = row(1, decision_context=context(digest(99)))
    with pytest.raises(AnalysisImportError, match="decision context"):
        inspect_analysis_jsonl(write_rows(tmp_path, [row(0), stale]))

    repeated = row(1, hand_id=row(0)["hand_id"])
    with pytest.raises(AnalysisImportError, match="duplicate hand ID"):
        inspect_analysis_jsonl(write_rows(tmp_path, [row(0), repeated]))

    invalid = row(0)
    invalid["reach_weight"] = float("nan")
    with pytest.raises(AnalysisImportError, match="non-standard numeric constant"):
        inspect_analysis_jsonl(write_rows(tmp_path, [invalid]))


def test_concrete_mask_must_match_card_count_and_not_overlap_board(tmp_path):
    item = row(0, hand_mapping="concrete_mask", hand_card_count=4, hand_id="0x0000000000000001")

    with pytest.raises(AnalysisImportError, match="wrong number of cards"):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))

    board_context = context()
    board_context["board_card_count"] = 1
    board_context["board_mask"] = "0x0000000000000001"
    overlapping = row(
        0,
        decision_context=board_context,
        hand_mapping="concrete_mask",
        hand_card_count=4,
        hand_id="0x000000000000000f",
    )
    with pytest.raises(AnalysisImportError, match="overlaps the board"):
        inspect_analysis_jsonl(write_rows(tmp_path, [overlapping]))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"game_id": 0}, "game_id"),
        ({"game_id": 1 << 32}, "game_id"),
        ({"variant_id": 1 << 32}, "variant_id"),
        ({"deck_card_count": 0}, "deck or seat count"),
        ({"deck_card_count": 65}, "deck or seat count"),
        ({"seat_count": 9}, "deck or seat count"),
        ({"seat_count": 10}, "deck or seat count"),
        ({"acting_seat": 2}, "acting seat"),
        ({"legal_action_count": 257}, "legal action count"),
        ({"board_card_count": 8, "board_mask": "0x00000000000000ff"}, "producer limit"),
    ],
)
def test_rejects_contexts_outside_native_domain_limits(tmp_path, changes, reason):
    item = row(0, decision_context=context() | changes)
    with pytest.raises(AnalysisImportError, match=reason):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


def test_accepts_native_context_dimension_boundaries():
    from preflop_advisor.poker_eval_analysis import _validate_context

    largest = context() | {
        "deck_card_count": 64,
        "seat_count": 8,
        "acting_seat": 7,
        "board_card_count": 7,
        "board_mask": "0x000000000000007f",
        "legal_action_count": 256,
    }
    _validate_context(largest, 1)
    _validate_context(context() | {"deck_card_count": 1}, 1)


@pytest.mark.parametrize("descriptor", ["raise_to:0bb", "raise_to:2", "all_in_bet:2bb", "raise_to:2bb:reopens"])
def test_rejects_malformed_or_ambiguous_action_sizes(tmp_path, descriptor):
    item = row(0)
    item["action_probabilities"][2]["action"] = descriptor

    with pytest.raises(AnalysisImportError, match="action descriptor"):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


def test_stream_uses_the_validated_snapshot_after_the_source_changes(tmp_path):
    path = write_rows(tmp_path, [row(0)])
    inspection = inspect_analysis_jsonl(path)
    with open(path, "a", encoding="utf-8") as source:
        source.write(json.dumps(row(1)) + "\n")

    assert [item.ordinal for item in inspection.iter_rows()] == [0]


def test_disk_snapshot_supports_independent_iterators_and_closes_when_released(tmp_path, monkeypatch):
    import gc

    from preflop_advisor import poker_eval_analysis

    files = []
    temporary_file = poker_eval_analysis.tempfile.TemporaryFile

    def track_file(*args, **kwargs):
        source = temporary_file(*args, **kwargs)
        files.append(source)
        return source

    monkeypatch.setattr(poker_eval_analysis.tempfile, "TemporaryFile", track_file)
    path = write_rows(tmp_path, [row(i) for i in range(3)])
    inspection = inspect_analysis_jsonl(path)
    first, second = inspection.iter_rows(), inspection.iter_rows()
    assert next(first).ordinal == 0
    assert next(first).ordinal == 1
    assert next(second).ordinal == 0
    assert [item.ordinal for item in first] == [2]
    assert [item.ordinal for item in second] == [1, 2]
    assert len(files) == 1 and not files[0].closed
    del first, second, inspection
    gc.collect()
    assert files[0].closed


@pytest.mark.parametrize("cancel_at", [3, 4, 5])
def test_disk_snapshot_closes_on_invalid_or_cancelled_input(tmp_path, monkeypatch, cancel_at):
    from preflop_advisor import poker_eval_analysis

    files = []
    temporary_file = poker_eval_analysis.tempfile.TemporaryFile

    def track_file(*args, **kwargs):
        source = temporary_file(*args, **kwargs)
        files.append(source)
        return source

    monkeypatch.setattr(poker_eval_analysis.tempfile, "TemporaryFile", track_file)
    path = tmp_path / "invalid.jsonl"
    path.write_text("invalid\n", encoding="utf-8")
    with pytest.raises(AnalysisImportError):
        inspect_analysis_jsonl(path)
    assert files[-1].closed

    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= cancel_at

    with pytest.raises(InterruptedError) as failure:
        inspect_analysis_jsonl(path, cancelled=cancelled)
    assert failure.value.__traceback__ is not None
    assert len(files) == 2 and files[-1].closed


def test_rejects_an_oversized_line_with_a_bounded_read(tmp_path):
    path = tmp_path / "oversized.jsonl"
    path.write_bytes(b" " * (1024 * 1024 + 8))

    with pytest.raises(AnalysisImportError, match="1 MiB"):
        inspect_analysis_jsonl(path)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("raise_to:2bb", "raise_to:2.00bb"),
        ("bet:.5pot", "bet:0.500pot"),
        ("bet:5chip", "bet:5.0chips"),
        ("bet:50%pot", "bet:0.5pot"),
        ("all_in_raise_by:25%pot:reopens", "all_in_raise_by:0.25pot:reopens"),
        ("bet:12.345678901234567890123456789%pot", "bet:0.12345678901234567890123456789pot"),
        ("all_in_raise_to:2bb:reopens", "all_in_raise_to:2.0bb:reopens"),
    ],
)
def test_rejects_equivalent_sized_actions_with_different_spellings(tmp_path, first, second):
    item = row(0)
    item["action_probabilities"][1]["action"] = first
    item["action_probabilities"][2]["action"] = second
    with pytest.raises(AnalysisImportError, match="semantically unique"):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


def test_distinct_sizes_and_action_semantics_remain_separate(tmp_path):
    item = row(0)
    descriptors = ("raise_to:2bb", "raise_to:2.01bb", "raise_by:2bb")
    for action, descriptor in zip(item["action_probabilities"], descriptors, strict=True):
        action["action"] = descriptor
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    assert inspection.action_descriptors == descriptors


def test_native_action_descriptor_length_limit(tmp_path):
    item = row(0)
    item["action_probabilities"][2]["action"] = "bet:" + "1" * 54 + "chips"
    assert inspect_analysis_jsonl(write_rows(tmp_path, [item])).action_descriptors[-1].startswith("bet:")
    item["action_probabilities"][2]["action"] = "bet:" + "1" * 55 + "chips"
    with pytest.raises(AnalysisImportError, match="action descriptor"):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


@pytest.mark.parametrize("value", [[], {}, None, 1, True])
@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("weight_kind", "unknown reach-weight semantics"),
        ("weight_semantics_status", "unknown reach-weight verification status"),
    ],
)
def test_invalid_weight_field_types_report_an_import_error(tmp_path, field, reason, value):
    item = row(0, **{field: value})
    with pytest.raises(AnalysisImportError, match=reason) as error:
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    assert error.value.line == 1


@pytest.mark.parametrize("delta", [-0.9e-6, 0.9e-6])
def test_accepts_native_probability_tolerance_without_renormalizing(tmp_path, delta):
    item = row(0)
    item["action_probabilities"][2]["probability"] += delta
    inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
    assert next(inspection.iter_rows()).actions[2].probability == item["action_probabilities"][2]["probability"]


@pytest.mark.parametrize("delta", [-1.1e-6, 1.1e-6])
def test_rejects_probability_sums_outside_native_tolerance(tmp_path, delta):
    item = row(0)
    item["action_probabilities"][2]["probability"] += delta
    with pytest.raises(AnalysisImportError, match="sum to one"):
        inspect_analysis_jsonl(write_rows(tmp_path, [item]))


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("accepted", [True, False])
def test_native_probability_tolerance_at_adjacent_floats(tmp_path, direction, accepted):
    # 1e-6 is not exactly representable as a difference from 1.0. Test the
    # closest representable sums on either side of the native tolerance.
    inside = 1.0 + direction * 1e-6
    if abs(inside - 1.0) > 1e-6:
        inside = math.nextafter(inside, 1.0)
    outside = math.nextafter(inside, math.inf if direction > 0 else -math.inf)
    assert abs(inside - 1.0) <= 1e-6 < abs(outside - 1.0)
    total = inside if accepted else outside
    item = row(0)
    for action, probability in zip(item["action_probabilities"], (total / 2, total / 2, 0), strict=True):
        action["probability"] = probability
    if accepted:
        inspection = inspect_analysis_jsonl(write_rows(tmp_path, [item]))
        assert sum(action.probability for action in next(inspection.iter_rows()).actions) == total
    else:
        with pytest.raises(AnalysisImportError, match="sum to one"):
            inspect_analysis_jsonl(write_rows(tmp_path, [item]))
