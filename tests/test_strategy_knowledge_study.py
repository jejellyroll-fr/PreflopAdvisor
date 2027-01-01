"""Consumer contract tests using a synthetic bundle produced by poker-eval."""

import json
from pathlib import Path

import pytest

from preflop_advisor._vendor.strategy_knowledge import canonical_sha256, verify_bundle
from preflop_advisor.strategy_knowledge import describe_example, load_knowledge_study

FIXTURE = Path(__file__).parent / "fixtures" / "strategy_knowledge" / "synthetic-v1.json"


def reseal(bundle):
    bundle["bundle_sha256"] = None
    bundle["bundle_sha256"] = canonical_sha256(bundle)


def test_producer_bundle_yields_distinct_evidence_linked_pairs():
    bundle = json.loads(FIXTURE.read_text())
    verify_bundle(bundle)
    study = load_knowledge_study(FIXTURE)
    assert study.bundle_digest == bundle["bundle_sha256"]
    assert study.actions == ("check", "bet:5bb")
    assert study.pairs
    evidence = {row["evidence_id"]: row for row in bundle["evidence"]["rows"]}
    for pair in study.pairs:
        assert pair.first.evidence_id != pair.second.evidence_id
        for example in (pair.first, pair.second):
            row = evidence[example.evidence_id]
            assert example.reach_weight > 0
            assert example.probabilities == tuple(row["action_probabilities"])
            assert example.conditional_ev == tuple(row["conditional_action_ev"])
            assert "Local loss:" in describe_example(example, study.actions)
    assert any(p.second.category == "frequency_vs_ev_counterexample" for p in study.pairs)


def test_rejects_tampered_bundle_even_when_resealed(tmp_path):
    bundle = json.loads(FIXTURE.read_text())
    bundle["examples"]["high_local_loss"][0]["local_loss"] += 1
    reseal(bundle)
    path = tmp_path / "tampered.json"
    path.write_text(json.dumps(bundle))
    with pytest.raises(ValueError, match="derived metric"):
        load_knowledge_study(path)


def test_rejects_unsealed_and_duplicate_keys(tmp_path):
    bundle = json.loads(FIXTURE.read_text())
    bundle["context"]["street_id"] += 1
    path = tmp_path / "unsealed.json"
    path.write_text(json.dumps(bundle))
    with pytest.raises(ValueError, match="digest"):
        load_knowledge_study(path)
    path.write_text('{"schema":"one","schema":"two"}')
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        load_knowledge_study(path)


def test_rejects_unsupported_and_malformed(tmp_path):
    path = tmp_path / "invalid.json"
    for content in ("null", "{}", '{"schema":"other"}', '{"schema":'):
        path.write_text(content)
        with pytest.raises(ValueError, match="Invalid strategy knowledge bundle"):
            load_knowledge_study(path)


def test_dialog_switches_pairs(qtbot):
    from preflop_advisor.strategy_knowledge_dialog import StrategyKnowledgeDialog

    study = load_knowledge_study(FIXTURE)
    dialog = StrategyKnowledgeDialog(study)
    qtbot.addWidget(dialog)
    assert dialog.pair_choice.count() == len(study.pairs)
    for index, pair in enumerate(study.pairs):
        dialog.pair_choice.setCurrentIndex(index)
        assert pair.first.evidence_id in dialog.examples[0].toPlainText()
        assert pair.second.evidence_id in dialog.examples[1].toPlainText()


def test_rejects_relabelled_examples_and_units(tmp_path):
    path = tmp_path / "tampered.json"
    for field in ("category", "units"):
        bundle = json.loads(FIXTURE.read_text())
        if field == "category":
            bundle["examples"]["frequency_vs_ev_counterexample"] = bundle["examples"]["high_local_loss"]
        else:
            bundle["source_profile"]["conditional_ev_units"] = "chips"
        reseal(bundle)
        path.write_text(json.dumps(bundle))
        with pytest.raises(ValueError, match="category|units"):
            load_knowledge_study(path)
