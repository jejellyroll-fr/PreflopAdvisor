"""Offline consumer checks for the pinned, producer-generated FPDB v1 document."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from preflop_advisor.hand_review import Candidate, NodeMatcher, load_document, review_hands, session_spots
from preflop_advisor.strategy import provider_for as strategy_provider
from preflop_advisor.trainer_filters import family_of

from .test_csv_strategy import provider_for as csv_provider
from .test_csv_strategy import write_table

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "fpdb-v1"


def test_golden_document_matches_its_producer_manifest():
    manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
    fixture = FIXTURE_DIR / manifest["fixture"]
    # Git may check JSON fixtures out with CRLF on Windows. The producer emits
    # UTF-8 JSON with LF line endings, so compare the canonical byte stream.
    contents = fixture.read_bytes().replace(b"\r\n", b"\n")

    assert manifest["producer"] == "jejellyroll-fr/fpdb-3"
    assert manifest["producer_revision"] == "65845ecb697d0a90d6ff25aeb0be84490436fdf8"
    assert manifest["schema"] == "fpdb-3/preflop-hand-review"
    assert manifest["version"] == 1
    assert hashlib.sha256(contents).hexdigest() == manifest["sha256"]


def test_producer_document_loads_with_expected_decision_facts_and_refusals():
    manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
    fixture = FIXTURE_DIR / manifest["fixture"]
    hands, report = load_document(fixture)
    by_id = {hand.hand_id.rsplit("#", 1)[-1]: hand for hand in hands}

    assert report.hands == manifest["expected"]["hands"]
    assert report.problems == ()
    assert set(by_id) == {
        "rfi-after-folds",
        "rfi-mistake",
        "limp-check",
        "rfi-folded-to",
        "nonstandard-blind-ratio",
        "rfi-called",
        "short-all-in-call",
        "iso-after-limp",
        "selected-second-hero-turn",
        "all-in-raise",
    }
    skipped = {entry["hand"].rsplit("#", 1)[-1]: entry["code"] for entry in json.loads(fixture.read_text())["skipped"]}
    assert skipped == manifest["expected"]["skipped"]

    rfi = by_id["rfi-after-folds"].decisions()[0]
    assert rfi.index == manifest["expected"]["selected_decision"]["rfi-after-folds"]
    assert family_of(list(rfi.line), rfi.hero) == "unopened"
    assert rfi.response_kind == "Raise"
    assert rfi.taken.pot_before_bb == 1.5

    folded_first_in = by_id["rfi-mistake"].decisions()[0]
    assert family_of(list(folded_first_in.line), folded_first_in.hero) == "unopened"
    assert folded_first_in.response_kind == "Fold"

    bb_option = by_id["limp-check"].decisions()[0]
    assert bb_option.index == manifest["expected"]["selected_decision"]["limp-check"]
    assert family_of(list(bb_option.line), bb_option.hero) == "bb option"
    assert bb_option.response_kind == "Check"

    nonstandard_blinds = by_id["nonstandard-blind-ratio"].decisions()[0]
    assert nonstandard_blinds.taken.pot_before_bb == 1.4

    iso = by_id["iso-after-limp"].decisions()[0]
    assert family_of(list(iso.line), iso.hero) == "vs iso-raise"

    continuation_ids = ("rfi-folded-to", "rfi-called")
    first_decisions = [by_id[hand_id].decisions()[0] for hand_id in continuation_ids]
    assert [decision.response_kind for decision in first_decisions] == ["Raise", "Raise"]
    assert [decision.line for decision in first_decisions] == [(), ()]
    assert [family_of(list(decision.line), decision.hero) for decision in first_decisions] == [
        "unopened",
        "unopened",
    ]
    assert by_id["rfi-folded-to"].actions[-1].kind == "Fold"
    assert by_id["rfi-called"].actions[-1].kind == "Call"

    short_call = by_id["short-all-in-call"].actions[-1]
    assert short_call.kind == "Call"
    assert short_call.all_in is True
    assert short_call.added_bb == 1.0
    assert short_call.to_bb == 2.0
    assert short_call.to_call_bb == 2.0

    selected = by_id["selected-second-hero-turn"]
    assert selected.selected_decision == manifest["expected"]["selected_decision"]["selected-second-hero-turn"]
    assert [decision.index for decision in selected.decisions()] == [0, 2]

    shove = by_id["all-in-raise"].decisions()[0]
    assert shove.response_kind == "AllIn"


def test_golden_fold_flows_through_csv_review_and_training_selection(tmp_path):
    manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
    hands, _ = load_document(FIXTURE_DIR / manifest["fixture"])
    by_id = {hand.hand_id.rsplit("#", 1)[-1]: hand for hand in hands}
    rows = [
        ("", "SB", "AhKs4h3s", "raise 3bb", "60", "1.2", "1.5"),
        ("", "SB", "AhKs4h3s", "call", "30", "1.1", "1.5"),
        ("", "SB", "AhKs4h3s", "fold", "10", "-0.5", "1.5"),
        ("SB:raise 3bb", "BB", "AhKs4h3s", "raise 9bb", "30", "0.9", "4.5"),
        ("SB:raise 3bb", "BB", "AhKs4h3s", "call", "60", "0.8", "4.5"),
        ("SB:raise 3bb", "BB", "AhKs4h3s", "fold", "10", "-0.5", "4.5"),
    ]
    write_table(tmp_path, rows=rows)
    provider = csv_provider(tmp_path)
    matcher = NodeMatcher(
        [
            Candidate(
                name="golden-csv",
                provider=provider,
                declared={"sb_bb": "0.5", "bb_bb": "1", "context": "cash"},
            )
        ]
    )

    reviewed = review_hands([by_id["rfi-mistake"], by_id["rfi-folded-to"], by_id["rfi-called"]], matcher)
    entries = session_spots(reviewed)

    assert len(reviewed) == 3
    assert all(entry.match.status == "exact" for entry in reviewed)
    assert all(entry.score is not None for entry in reviewed)
    assert reviewed[0].score is not None and reviewed[0].score.loss_bb == 1.7
    folded, called = reviewed[1:]
    assert folded.match.node == called.match.node
    assert folded.mix == called.mix
    assert folded.score == called.score
    assert len(entries) == 1
    assert entries[0].hero == "SB"
    assert entries[0].line == []


def test_golden_rfi_reaches_the_bundled_heads_up_tree(hu_tree, tree_configs):
    manifest = json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
    hands, _ = load_document(FIXTURE_DIR / manifest["fixture"])
    rfi = next(hand for hand in hands if hand.hand_id.endswith("#rfi-mistake"))
    provider = strategy_provider(hu_tree, tree_configs)
    matcher = NodeMatcher(
        [
            Candidate(
                name="bundled-hu",
                provider=provider,
                declared={"sb_bb": "0.5", "bb_bb": "1", "context": "cash"},
            )
        ]
    )

    reviewed = review_hands([rfi], matcher)

    assert len(reviewed) == 1
    assert reviewed[0].match.status == "exact"
    assert reviewed[0].match.node is not None
    assert reviewed[0].match.node.path == ()
