"""Test-only FPDB bridge for three synthetic, explicitly specified PLO4 spots."""

import json
import sys
from decimal import Decimal
from pathlib import Path

from fpdb_3_legacy.research_matched_frequency import (
    ActionDescriptor,
    DecisionRules,
    ReferenceDecision,
    compare_matched_frequency,
    observed_from_export,
)

folder = Path(sys.argv[1]).parent
document = json.loads((folder / "opportunities.json").read_text())
manifest = json.loads((folder / "manifest.json").read_text())
response = json.loads(Path(sys.argv[2]).read_text())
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


observed = observed_from_export(document, manifest, rules_for=rules)
by_ref = {row.context.row_ref: row for row in observed}
assert len(by_ref) == len(observed) == 3
hands = {row["hand_id"]: row["review"] for row in document["decisions"]}
generation = sys.argv[3]
references = []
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
    references.append(ReferenceDecision(context, reply["generation"], reply["compatibility"], probabilities))

result = compare_matched_frequency(
    observed, references, manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert result.matched_count == 3 and result.coverage == 1
assert result.expected_count == Decimal("1.6") and result.matched_observed_count == 2
assert result.expected_rate == Decimal("1.6") / 3
print(f"{result.matched_count} matched; expected count {result.expected_count}; coverage 3/3")
