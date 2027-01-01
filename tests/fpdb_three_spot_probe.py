"""Test-only FPDB bridge for three synthetic, explicitly specified PLO4 spots."""

import json
import sys
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from fpdb_3_legacy.research_advisor_reference import AdvisorRake, read_advisor_response, references_from_advisor
from fpdb_3_legacy.research_matched_frequency import (
    ActionDescriptor,
    DecisionRules,
    compare_matched_frequency,
)

folder = Path(sys.argv[1]).parent
document = json.loads((folder / "opportunities.json").read_text())
manifest = json.loads((folder / "manifest.json").read_text())
response = read_advisor_response(Path(sys.argv[2]))
assert response["source_manifest_digest"] == manifest["content_hash"]
assert response["schema"] == "preflopadvisor.fpdb-frequency-reference" and response["schema_version"] == 2


def rules(facts):
    prefix = [(a["seat"], a["action"]) for a in facts["prefix"]]
    if facts["position"] == "BU" and prefix == [("UTG", "Fold"), ("MP", "Fold"), ("CO", "Fold")]:
        sizes = ("3", "3.5")
    elif facts["position"] == "BU" and prefix == [("UTG", "Fold"), ("MP", "Fold"), ("CO", "Call")]:
        sizes = ("4",)
    elif (
        facts["position"] == "BB"
        and prefix == [("UTG", "Fold"), ("MP", "Fold"), ("CO", "Fold"), ("BU", "Raise"), ("SB", "Fold")]
        and facts["prefix"][3]["to_bb"] == 3.5
    ):
        sizes = ("10.5",)
    else:
        raise ValueError("unsupported synthetic decision")
    return DecisionRules(
        (
            *[ActionDescriptor("Raise", Decimal(size)) for size in sizes],
            ActionDescriptor("Call"),
            ActionDescriptor("Fold"),
        ),
        "test",
    )


generation, context_id = sys.argv[3:5]
rake = AdvisorRake(Decimal(5), Decimal(3), "bb", "test")


def validate(candidate):
    return references_from_advisor(
        document,
        manifest,
        candidate,
        rules_for=rules,
        rake_for=lambda _ctx: rake,
        generation=generation,
        context_id=context_id,
    )


reordered = deepcopy(response)
reordered["rows"].reverse()
observed, references = validate(reordered)
by_ref = {row.context.row_ref: row for row in observed}
assert len(by_ref) == len(observed) == 3
hands = {row["hand_id"]: row["review"] for row in document["decisions"]}
for reply in reversed(response["rows"]):
    observation = by_ref[reply["row_reference"]]
    context = observation.context
    hand = hands[context.hand_id]
    source = reply["source_context"]
    assert reply["frequency_eligible"] and reply["action_index"] == context.action_index
    assert source["game"] == "PLO" and source["seats"] == hand["seats"]
    assert source["actor"] == context.actor and source["stack_bb"] == hand["effective_stack_bb"]
    assert source["ante_bb"] == hand["ante_bb"]
    assert source["rake"] == {"percent": 5.0, "cap": 3.0, "cap_unit": "bb", "profile": "test"}
    prefix = [a for a in hand["actions"] if a["index"] < context.action_index]
    assert len(source["prefix"]) == len(prefix)
    for (seat, action), actual in zip(source["prefix"], prefix, strict=True):
        assert seat == actual["seat"]
        if action.startswith("Raise"):
            assert actual["action"] == "Raise" and Decimal(action[5:]) == Decimal(str(actual["to_bb"]))
        else:
            assert action == actual["action"]
    descriptors = {
        item["action"]: ActionDescriptor(item["kind"], Decimal(str(item["to_bb"])) if item["to_bb"] else None)
        for item in reply["action_descriptors"]
    }
    assert set(descriptors.values()) == set(context.legal_actions)
    probabilities = tuple((descriptors[a["action"]], Decimal(str(a["probability"]))) for a in reply["actions"])
    raise_probability = (
        Decimal("0.6")
        if context.actor == "BB"
        else Decimal("0.8")
        if len(prefix) and prefix[-1]["action"] == "Call"
        else Decimal("0.2")
    )
    first_raise = next(action for action in context.legal_actions if action.kind == "Raise")
    expected = {
        action: raise_probability
        if action == first_raise
        else 1 - raise_probability
        if action.kind == "Call"
        else Decimal(0)
        for action in context.legal_actions
    }
    assert len(probabilities) == len(expected) and dict(probabilities) == expected


def invalid_responses():
    for field in ("generation", "context_id", "action_index"):
        changed = deepcopy(response)
        changed["rows"][0][field] = -1 if field == "action_index" else "foreign"
        yield field, changed
    changed = deepcopy(response)
    changed["source_manifest_digest"] = "sha256:" + "0" * 64
    yield "manifest", changed
    changed = deepcopy(response)
    changed["rows"].append(deepcopy(changed["rows"][0]))
    yield "duplicate", changed
    changed = deepcopy(response)
    changed["counts"]["frequency_eligible"] -= 1
    yield "counts", changed
    changed = deepcopy(response)
    changed["rows"][0]["action_descriptors"][0]["to_bb"] = "999"
    yield "sizing", changed
    changed = deepcopy(response)
    changed["rows"][0]["action_index"] = True
    yield "boolean index", changed
    changed = deepcopy(response)
    changed["rows"][0]["chosen_action"] = "unknown"
    yield "chosen action", changed
    changed = deepcopy(response)
    changed["rows"][0]["actions"][0]["probability"] = -0.1
    yield "negative probability", changed


for label, invalid in invalid_responses():
    try:
        validate(invalid)
    except ValueError:
        continue
    raise AssertionError(f"FPDB accepted invalid response: {label}")

partial = deepcopy(response)
partial["rows"][0]["actions"].pop()
partial_observed, partial_references = validate(partial)
assert sum(reference.compatibility == "unmatched" for reference in partial_references) == 1
partial_result = compare_matched_frequency(
    partial_observed,
    partial_references,
    manifest_digest=manifest["content_hash"],
    generation=generation,
    target="Raise",
)
assert partial_result.matched_count == 2


result = compare_matched_frequency(
    observed, references, manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert result.matched_count == 3 and result.coverage == 1
assert result.expected_count == Decimal("1.6") and result.matched_observed_count == 2
assert result.expected_rate == Decimal("1.6") / 3
print(f"{result.matched_count} matched; expected count {result.expected_count}; coverage 3/3")
