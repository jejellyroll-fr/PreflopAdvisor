"""Exercise the actual FPDB opportunity export and optional upstream reader."""

import os
import subprocess
from pathlib import Path

import pytest

from preflop_advisor.hand_review import NodeMatcher
from preflop_advisor.observed_opportunities import load_opportunities
from preflop_advisor.reference_export import write_reference

from .fpdb_subprocess import fpdb_environment, fpdb_python

FIXTURE = Path(__file__).parent / "fixtures" / "fpdb-frequency-reference"
ROW_IDS = (
    "sha256:33be1ab37a3181ab0697e767cb348a6fb5ca5219f433691530756ec1828144d0",
    "sha256:9a2a7474d0fce93d5f27d93d0614c5175117f8ddf0b9db729eb93c3622b1d767",
    "sha256:7db473e7ac1e091eb416593f9af80bd0ffe197d7e6b2239ae78ba3f78cdf867c",
)


def test_real_fpdb_export_preserves_opportunity_identity_and_refuses_missing_strategy():
    report = load_opportunities(FIXTURE / "opportunities.json", NodeMatcher([]))
    assert report.exported_decisions == report.eligible_decisions == 3
    assert report.reference is not None
    response = report.reference.document()
    assert (
        response["source_manifest_digest"] == "sha256:3156124e3aff80754a72d027a8baa7df809f80d5780db7a82576e9937e739d1a"
    )
    assert tuple(row["row_reference"] for row in response["rows"]) == ROW_IDS
    assert [row["action_index"] for row in response["rows"]] == [3, 3, 5]
    assert response["counts"]["unmatched"] == 3
    assert response["counts"]["frequency_eligible"] == 0
    assert all(not row["actions"] and row["exclusion_reason"] for row in response["rows"])


@pytest.mark.parametrize("source_variable", ["FPDB_SOURCE", "FPDB_COMPAT_SOURCE"])
def test_real_fpdb_reader_agrees_on_exported_row_identities(tmp_path, source_variable):
    source = os.environ.get(source_variable)
    if not source:
        pytest.skip(f"Set {source_variable} to a prepared FPDB checkout to run the cross-reader test")
    report = load_opportunities(FIXTURE / "opportunities.json", NodeMatcher([]))
    assert report.reference is not None
    response = tmp_path / "response.json"
    write_reference(report.reference, response)
    script = """
import json, sys
from decimal import Decimal
from fpdb_3_legacy.research_matched_frequency import (
    ActionDescriptor, DecisionRules, compare_matched_frequency, observed_from_export,
)
from pathlib import Path
folder = Path(sys.argv[1])
document = json.loads((folder / "opportunities.json").read_text())
manifest = json.loads((folder / "manifest.json").read_text())
response = json.loads(Path(sys.argv[2]).read_text())
legal = (ActionDescriptor("Fold"), ActionDescriptor("Call"),
         ActionDescriptor("Raise", Decimal(3)), ActionDescriptor("Raise", Decimal(4)))
observed = observed_from_export(document, manifest, rules_for=lambda facts: DecisionRules(legal, "synthetic"))
assert [(r.context.row_ref, r.context.action_index) for r in observed] == [
    (r["row_reference"], r["action_index"]) for r in response["rows"]
]
comparison = compare_matched_frequency(observed, [], manifest_digest=manifest["content_hash"],
                                       generation="unavailable", target="Raise")
assert comparison.matched_count == 0 and comparison.expected_rate is None
print(len(observed))
"""
    result = subprocess.run(
        [fpdb_python(source_variable), "-c", script, str(FIXTURE.resolve()), str(response)],
        cwd=source,
        env=fpdb_environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "3"
