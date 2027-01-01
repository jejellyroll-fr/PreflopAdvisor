"""Exact replay must retain the publication used for the reviewed decision."""

from dataclasses import replace

import pytest

from preflop_advisor.hand_review import review
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import provider_for
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import declaration, publish, setup_source
from .test_hand_review import act, hand_of, matcher_over


@pytest.mark.parametrize("use_database", ["yes", "no"])
def test_exact_replay_rejects_republication_even_when_node_values_are_unchanged(
    tmp_path, tree_configs, qtbot, use_database
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    configs = dict(tree_configs) | {"usedatabase": use_database}
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "test"}
    provider = provider_for(tree, configs)
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, context="cash", rake=Rake(5, 3, "bb", "test")))
    hand = hand_of(
        replace(act("SB", "Fold"), to_call_bb=0.5),
        seats=("SB", "BB"),
        rake_percent=5,
        rake_cap=3,
        rake_cap_unit="bb",
        rake_profile="test",
    )
    reviewed = review(hand.decisions(), matcher)[0]
    assert reviewed.generation_identity is not None, reviewed.match
    assert reviewed.mix, reviewed.match.note
    panel = TrainerPanel(lambda: tree, configs, configs)
    qtbot.addWidget(panel)
    try:
        assert panel.replay_decision(reviewed), panel.spot_label.text()
        assert not panel.replay_decision(replace(reviewed, generation_identity=None))
        assert "publication changed" in panel.spot_label.text()
        publish(source, repository, declaration(source) | {"export_id": "run-2"})
        assert not panel.replay_decision(reviewed)
        assert "publication changed" in panel.spot_label.text()
        assert panel.question is None
    finally:
        panel.close()
