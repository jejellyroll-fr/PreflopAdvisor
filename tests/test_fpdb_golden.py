"""Read the synthetic export produced by the FPDB contract tests."""

import json
import shutil
from pathlib import Path

import pytest

from preflop_advisor.hand_review import NodeMatcher
from preflop_advisor.observed_opportunities import load_opportunities
from preflop_advisor.reference_export import write_reference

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
    assert len({row["row_reference"] for row in reference["rows"]}) == 3
    assert all(not row["actions"] for row in reference["rows"])


def test_fpdb_golden_rejects_modified_decision(tmp_path):
    for name in ("opportunities.json", "manifest.json"):
        shutil.copyfile(FIXTURE / name, tmp_path / name)
    path = tmp_path / "opportunities.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["decisions"][0]["action_index"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match="content_hash"):
        load_opportunities(str(path), NodeMatcher([]))
