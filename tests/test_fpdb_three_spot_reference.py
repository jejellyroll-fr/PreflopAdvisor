"""Verify exact synthetic references for the three scoped PLO4 spots."""

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from preflop_advisor.observed_opportunities import load_opportunities
from preflop_advisor.reference_export import write_reference
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.sizings import Sizing
from preflop_advisor.strategy import StrategyResult
from preflop_advisor.strategy_generation import pin_current_generation

from .fpdb_subprocess import fpdb_environment, fpdb_python
from .reference_publication_fixture import publish_reference_fixture
from .test_fpdb_positive_reference import FIXTURE
from .test_hand_review import FakeSimulation, matcher_over
from .test_observed_opportunities import write_export


def build_three_spot_reference(tmp_path, *, priced=False):
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for row in document["decisions"]:
        row["review"].update(tournament=False, rake_percent=5.0, rake_cap=3.0, rake_cap_unit="bb", rake_profile="test")
    path = write_export(tmp_path, document)
    source = tmp_path / "source"
    source.mkdir()
    publish_reference_fixture(source, tmp_path / "published", ("UTG", "MP", "CO", "BU", "SB", "BB"))

    class SyntheticProvider(FakeSimulation):
        def legal_actions(self, node):
            if node.hero == "BU":
                raises = ("Raise4",) if any(action == "Call" for _, action in node.path) else ("Raise3", "Raise3.5")
            elif node.hero == "BB":
                raises = ("Raise10.5",)
            else:
                return ()
            return (*raises, "Call", "Fold")

        def strategy(self, node, hand):
            legal = self.legal_actions(node)
            if not legal:
                return ()
            probability = 0.6 if node.hero == "BB" else 0.8 if "Raise4" in legal else 0.2
            return tuple(
                StrategyResult(
                    action,
                    probability if action == legal[0] else round(1 - probability, 2) if action == "Call" else 0,
                    (100 if action == legal[0] else 50 if action == "Call" else 0) if priced else None,
                )
                for action in legal
            )

    provider = SyntheticProvider(
        seats=("UTG", "MP", "CO", "BU", "SB", "BB"),
        sizings={
            **{f"raise{size}": Sizing("blinds", size) for size in (3, 3.5, 4, 10.5)},
            "call": Sizing("call"),
            "fold": Sizing("fold"),
        },
    )
    provider.generation = pin_current_generation(tmp_path / "published")
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(
        entry, meta=replace(entry.meta, context="cash", rake=Rake(5.0, 3.0, "bb", "test"), open_sizings=(3.0, 3.5))
    )
    report = load_opportunities(path, matcher)
    response = report.reference.document()
    output = tmp_path / "reference.json"
    write_reference(report.reference, output)
    return Path(path), output, response, provider.generation.identity, report, provider, matcher


@pytest.fixture
def three_spot_reference(tmp_path):
    return build_three_spot_reference(tmp_path)[:4]


def test_three_spots_export_exact_complete_references(three_spot_reference):
    _, _, response, _ = three_spot_reference
    assert response["counts"]["frequency_eligible"] == 3, [
        (r["compatibility"], r["exclusion_reason"], r["actions"], r["action_descriptors"]) for r in response["rows"]
    ]
    assert response["counts"]["ev_eligible"] == 0
    assert [row["actions"][0]["probability"] for row in response["rows"]] == [0.2, 0.8, 0.6]
    for row, expected in zip(response["rows"], ((0.2, 0, 0.8, 0), (0.8, 0.2, 0), (0.6, 0.4, 0)), strict=True):
        assert tuple(action["probability"] for action in row["actions"]) == expected


@pytest.mark.parametrize("source_variable", ["FPDB_SOURCE", "FPDB_COMPAT_SOURCE"])
def test_fpdb_compares_three_spot_references(three_spot_reference, source_variable):
    source = os.environ.get(source_variable)
    if not source:
        pytest.skip(f"Set {source_variable} to a prepared FPDB checkout for the cross-reader test")
    path, output, _, generation = three_spot_reference
    context_id = pin_current_generation(path.parent / "published").context_id
    probe = Path(__file__).with_name("fpdb_three_spot_probe.py").read_text(encoding="utf-8")
    result = subprocess.run(
        [fpdb_python(source_variable), "-c", probe, str(path), str(output), generation, context_id],
        cwd=source,
        env=fpdb_environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "3 matched; expected count 1.6; coverage 3/3"
