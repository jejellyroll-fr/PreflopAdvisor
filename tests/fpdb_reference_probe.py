"""Test-only FPDB bridge for the synthetic positive reference fixture.

Executed in a prepared FPDB checkout. This deliberately handles only the
fixture's declared PLO4 cash rules and does not provide a production adapter.
"""

import json
import sys
from dataclasses import replace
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
assert response["schema"] == "preflopadvisor.fpdb-frequency-reference" and response["schema_version"] == 2
assert response["source_manifest_digest"] == manifest["content_hash"]
legal = (ActionDescriptor("Raise", Decimal(3)), ActionDescriptor("Call"), ActionDescriptor("Fold"))
observed = observed_from_export(document, manifest, rules_for=lambda facts: DecisionRules(legal, "test"))
by_ref = {row.context.row_ref: row for row in observed}
assert len(by_ref) == len(observed) == 3
generation = response["rows"][0]["generation"]
references = []
for reply in reversed(response["rows"]):
    observation = by_ref[reply["row_reference"]]
    context = observation.context
    assert reply["action_index"] == context.action_index
    if not reply["frequency_eligible"]:
        continue
    hand = next(row["review"] for row in document["decisions"] if row["hand_id"] == context.hand_id)
    prefix = [[a["seat"], a["action"]] for a in hand["actions"] if a["index"] < context.action_index]
    source = reply["source_context"]
    assert source["game"] == "PLO" and context.variant == "PLO4"
    assert source["seats"] == ["UTG", "MP", "CO", "BU", "SB", "BB"]
    assert source["actor"] == context.actor and source["prefix"] == prefix
    assert source["stack_bb"] == hand["effective_stack_bb"] and source["ante_bb"] == hand["ante_bb"]
    assert source["rake"] == {"percent": 5.0, "cap": 3.0, "cap_unit": "bb", "profile": "test"}
    descriptors = {
        item["action"]: ActionDescriptor(item["kind"], Decimal(str(item["to_bb"])) if item["to_bb"] else None)
        for item in reply["action_descriptors"]
    }
    assert set(descriptors.values()) == set(legal)
    probabilities = tuple((descriptors[item["action"]], Decimal(str(item["probability"]))) for item in reply["actions"])
    references.append(ReferenceDecision(context, reply["generation"], reply["compatibility"], probabilities))
result = compare_matched_frequency(
    observed, references, manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert result.expected_count == Decimal("1.0") and result.expected_rate == Decimal("0.5")
assert result.matched_count == 2 and result.coverage == Decimal(2) / 3
assert result.matched_observed_count == 2 and result.matched_rate == 1 and result.delta == Decimal("0.5")
unmatched = compare_matched_frequency(
    observed, [], manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert unmatched.matched_count == 0 and unmatched.expected_rate is None and unmatched.delta is None
try:
    compare_matched_frequency(
        observed,
        [references[0], references[0]],
        manifest_digest=manifest["content_hash"],
        generation=generation,
        target="Raise",
    )
except ValueError as error:
    assert "duplicate reference identity" in str(error)
else:
    raise AssertionError("duplicate references must be rejected")
stale = [replace(references[0], generation="old"), references[1]]
rechecked = compare_matched_frequency(
    observed, stale, manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert rechecked.matched_count == 1 and rechecked.exclusions["stale_generation"] == 1
partial = [replace(references[0], probabilities=references[0].probabilities[:-1]), references[1]]
rechecked = compare_matched_frequency(
    observed, partial, manifest_digest=manifest["content_hash"], generation=generation, target="Raise"
)
assert rechecked.matched_count == 1 and rechecked.exclusions["incomplete_strategy"] == 1
wrong_context = replace(references[0], context=replace(references[0].context, prefix_digest="changed"))
rechecked = compare_matched_frequency(
    observed,
    [wrong_context, references[1]],
    manifest_digest=manifest["content_hash"],
    generation=generation,
    target="Raise",
)
assert rechecked.matched_count == 1 and rechecked.exclusions["incompatible_context"] == 1
print(f"{result.matched_count} matched; expected count {result.expected_count}; coverage 2/3")
