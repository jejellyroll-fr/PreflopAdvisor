"""Read the synthetic export produced by the FPDB contract tests."""

import json
import shutil
from pathlib import Path

import pytest

from preflop_advisor.hand_review import NodeMatcher
from preflop_advisor.observed_opportunities import load_opportunities
from preflop_advisor.reference_export import row_reference, write_reference

FIXTURE = Path(__file__).parent / "fixtures" / "fpdb_1280"


def test_fpdb_golden_preserves_coverage_without_inventing_a_match(tmp_path):
    report = load_opportunities(str(FIXTURE / "opportunities.json"), NodeMatcher([]))

    assert (report.candidate_hands, report.eligible_hands, report.eligible_decisions) == (5, 4, 4)
    assert report.exported_decisions == 3
    assert report.matched == report.priced == 0
    assert {spot.spot: spot.exported for spot in report.by_spot} == {
        "bu_unopened": 1,
        "bu_facing_limpers": 1,
        "bb_vs_bu_open": 1,
    }
    assert report.reference is not None
    output = tmp_path / "reference.json"
    write_reference(report.reference, output)
    reference = json.loads(output.read_text(encoding="utf-8"))
    assert reference["counts"]["submitted"] == 3
    assert reference["counts"]["unmatched"] == 3
    assert reference["counts"]["frequency_eligible"] == 0
    manifest = json.loads((FIXTURE / "manifest.json").read_text(encoding="utf-8"))
    assert reference["schema_version"] == 2
    assert reference["source_manifest_digest"] == manifest["content_hash"]
    # Produced by FPDB observed_from_export at dadfe57af88618baa254a274a846e597bb40c025.
    assert [row["row_reference"] for row in reference["rows"]] == [
        "sha256:939f7ac13e971b682d36b762d505b31398dbfa73f2808ac52aba451dd2109958",
        "sha256:66947f18dbf04f74362932be717d3b8160abe1ffb6e97c08f3c380c17cd59016",
        "sha256:51b4365977c57dfb6cf4eef665fb44e9a3cb24f3d3cef3d85e391a686e211f6c",
    ]
    assert all(not row["actions"] for row in reference["rows"])


def test_reference_identity_includes_manifest_and_original_hand_type():
    assert row_reference("a", 1, 0) != row_reference("b", 1, 0)
    assert row_reference("a", 1, 0) != row_reference("a", "1", 0)
    assert row_reference("a", 1, 0) != row_reference("a", 1, 1)


def test_fpdb_golden_rejects_modified_decision(tmp_path):
    for name in ("opportunities.json", "manifest.json"):
        shutil.copyfile(FIXTURE / name, tmp_path / name)
    path = tmp_path / "opportunities.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["decisions"][0]["action_index"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="content_hash"):
        load_opportunities(str(path), NodeMatcher([]))
