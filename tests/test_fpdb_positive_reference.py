"""Exercise positive reference values on a synthetic extension of the FPDB export."""

import json
import os
import subprocess
from copy import deepcopy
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
from .test_hand_review import FakeSimulation, matcher_over
from .test_observed_opportunities import write_export

FIXTURE = Path(__file__).parent / "fixtures/fpdb-frequency-reference/opportunities.json"


@pytest.fixture
def positive_reference(tmp_path):
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    second = deepcopy(document["decisions"][0])
    second["hand_id"] = 4
    second["review"].update(hand_id="4", fpdb_hand_id=4, hero_cards="2c3d4h5s")
    document["decisions"][1] = second
    for row in document["decisions"]:
        row["spot"] = "bu_unopened" if row["hand_id"] in (1, 4) else row["spot"]
        row["review"].update(tournament=False, rake_percent=5.0, rake_cap=3.0, rake_cap_unit="bb", rake_profile="test")
    path = write_export(tmp_path, document)
    source = tmp_path / "source"
    source.mkdir()
    publish_reference_fixture(source, tmp_path / "published", ("UTG", "MP", "CO", "BU", "SB", "BB"))

    class SyntheticProvider(FakeSimulation):
        def legal_actions(self, node):
            if node.hero != "BU":
                return ()
            return ("Raise3", "Call", "Fold")

        def strategy(self, node, hand):
            actions = self.legal_actions(node)
            if not actions:
                return ()
            probability = 0.8 if hand == "2c3d4h5s" else 0.2
            complement = 0.2 if probability == 0.8 else 0.8
            return (
                StrategyResult(actions[0], probability),
                StrategyResult("Call", 0),
                StrategyResult("Fold", complement),
            )

    provider = SyntheticProvider(
        seats=("UTG", "MP", "CO", "BU", "SB", "BB"),
        sizings={"raise3": Sizing("blinds", 3), "raise4": Sizing("blinds", 4)},
    )
    provider.generation = pin_current_generation(tmp_path / "published")
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(
        entry, meta=replace(entry.meta, context="cash", rake=Rake(5.0, 3.0, "bb", "test"), open_sizings=(3.0,))
    )
    report = load_opportunities(path, matcher)
    response = report.reference.document()
    output = tmp_path / "reference.json"
    write_reference(report.reference, output)
    return Path(path), output, response


def test_synthetic_published_reference_has_two_distinct_exact_probabilities(positive_reference):
    _path, _output, response = positive_reference
    assert response["counts"]["frequency_eligible"] == 2, response
    assert [row["actions"][0]["probability"] for row in response["rows"][:2]] == [0.2, 0.8]


@pytest.mark.parametrize("source_variable", ["FPDB_SOURCE", "FPDB_COMPAT_SOURCE"])
def test_fpdb_comparator_on_positive_reference(positive_reference, source_variable):
    source = os.environ.get(source_variable)
    if not source:
        pytest.skip(f"Set {source_variable} to a prepared FPDB checkout for the cross-reader test")
    path, output, _response = positive_reference
    probe = Path(__file__).with_name("fpdb_reference_probe.py").read_text(encoding="utf-8")
    result = subprocess.run(
        [fpdb_python(source_variable), "-c", probe, str(path), str(output)],
        cwd=source,
        env=fpdb_environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "2 matched; expected count 1.0; coverage 2/3"
