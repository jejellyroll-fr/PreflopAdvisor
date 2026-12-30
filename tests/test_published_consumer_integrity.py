"""Published mutations must not become scores in downstream consumers."""

import pytest

from preflop_advisor.analytics import StrategySurvey
from preflop_advisor.hand_review import review
from preflop_advisor.node_explorer import NodeExplorer
from preflop_advisor.scoring import score_choice
from preflop_advisor.strategy import node_for, provider_for

from .conftest import REFERENCE_HAND
from .test_hand_review import act, hand_of, matcher_over
from .test_monker_distribution import declaration, publish, setup_source


@pytest.mark.parametrize("use_database", ["yes", "no"])
@pytest.mark.parametrize("changed", ["ev", "manifest"])
def test_published_mutation_is_unavailable_to_consumers(tmp_path, tree_configs, use_database, changed):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = {**dict(tree_configs), "UseDatabase": use_database}
    provider = provider_for({"plrs": 2, "folder": str(repository)}, configs)
    node = node_for("SB", [])
    explorer = NodeExplorer(provider)
    assert explorer.describe(node, REFERENCE_HAND).gradable
    assert StrategySurvey(explorer).read(node).graded
    decisions = hand_of(act("SB", "Fold")).decisions()
    matcher = matcher_over(provider)
    assert review(decisions, matcher)[0].ev_loss_bb is not None

    assert provider.generation is not None
    filename = "2.rng" if changed == "ev" else "generation.json"
    content = "(3K)(4A)\n0.75;100\n" if changed == "ev" else "changed"
    (provider.generation.directory / filename).write_text(content, encoding="utf-8")

    view = explorer.describe(node, REFERENCE_HAND)
    assert not view.gradable
    assert all(action.frequency is None and action.ev_bb is None for action in view.actions)
    assert any("unavailable" in note.lower() for note in view.notes)
    reading = StrategySurvey(explorer).read(node)
    assert not reading.graded and reading.gap_bb is None and not reading.mix
    score = score_choice(provider.strategy(node, REFERENCE_HAND), "Fold", provider.metadata().chips_per_bb)
    assert score.loss_bb is None and score.reason
    reviewed = review(decisions, matcher)
    assert reviewed[0].ev_loss_bb is None
