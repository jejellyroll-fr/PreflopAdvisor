"""Pilot discovery must use source nodes, including explicit limpers."""

from dataclasses import replace

from preflop_advisor.history import canonical_hand_key
from preflop_advisor.pilot_export import pilot_scenario_for_node
from preflop_advisor.pilot_spots import pilot_spots
from preflop_advisor.strategy import Node, StrategyResult
from preflop_advisor.trainer import Question, Spot
from preflop_advisor.trainer_panel import TrainerPanel

SEATS = ["UTG", "MP", "CO", "BU", "SB", "BB"]
FOLDS = tuple((seat, "Fold") for seat in SEATS[:3])
LIMP = (("UTG", "Call"), ("MP", "Fold"), ("CO", "Call"))


class PilotSource:
    def __init__(self):
        self.nodes = {
            Node("BU", FOLDS): ("Fold", "Raise2.5", "Raise4"),
            Node("BU", LIMP): ("Fold", "Call", "RaisePot"),
            Node("SB", (*FOLDS, ("BU", "Raise2.5"))): ("Fold", "Call"),
            Node("SB", (*FOLDS, ("BU", "Raise4"))): ("Fold",),
            Node("BB", (*FOLDS, ("BU", "Raise2.5"), ("SB", "Fold"))): ("Fold", "Call"),
            Node("BB", (*FOLDS, ("BU", "Raise2.5"), ("SB", "Call"))): ("Fold", "Call"),
            Node("BB", (*FOLDS, ("BU", "Raise4"), ("SB", "Fold"))): ("Fold", "Call"),
        }

    def resolve(self, node):
        return node if node in self.nodes else None

    def has_node(self, node):
        return node in self.nodes

    def legal_actions(self, node):
        return self.nodes[node]


def test_pilot_discovers_only_real_nodes_and_all_open_sizes():
    source = PilotSource()
    spots = pilot_spots(source, SEATS)
    nodes = [Node(spot.hero, tuple(spot.line)) for spot in spots]
    assert set(nodes) <= set(source.nodes)
    scenarios = [pilot_scenario_for_node(node.hero, [list(step) for step in node.path], SEATS) for node in nodes]
    assert scenarios.count("BTN_FIRST_IN") == 1
    assert scenarios.count("BTN_VS_LIMPERS") == 1
    assert scenarios.count("BB_VS_BTN_OPEN") == 3
    assert Node("BU", LIMP) in nodes
    assert pilot_spots(source, SEATS[:2]) == []


def test_pilot_ignores_single_selected_spot_when_building_cohort(qtbot, tree_configs, monkeypatch):
    panel = TrainerPanel(lambda: None, tree_configs, tree_configs, None)
    qtbot.addWidget(panel)
    panel.seats = SEATS
    panel.study_pilot_check.setChecked(True)
    captured = []

    def collect(_provider, spots, _cards):
        captured.extend(spots)
        return []

    monkeypatch.setattr(panel, "study_candidate_questions", collect)
    selected = Spot("unrelated", "BB", [])
    panel.study_candidates(PilotSource(), [selected], "PLO", 19)
    assert selected not in captured
    assert any(spot.hero == "BU" and ("UTG", "Call") in spot.line for spot in captured)


def test_pilot_samples_distinct_families_per_scenario(qtbot, tree_configs, monkeypatch):
    panel = TrainerPanel(lambda: None, tree_configs, tree_configs, None)
    qtbot.addWidget(panel)
    panel.seats = SEATS
    hands = ["AsKsQsJs", "AsKsQsTs", "AsKsJsTs", "AsQsJsTs", "KsQsJsTs", "AsKsQs9s", "AsKsJs9s", "AsQsJs9s"]
    counts = {}

    def candidate(_provider, spot, _cards):
        index = counts.get(spot.label, 0)
        counts[spot.label] = index + 1
        return Question(spot, hands[index % len(hands)], (StrategyResult("Fold", 1.0, 0),))

    monkeypatch.setattr(panel, "candidate", candidate)
    monkeypatch.setattr(panel, "gradable", lambda *_: True)
    questions = panel.pilot_candidate_questions(PilotSource(), pilot_spots(PilotSource(), SEATS), 4)
    for spot in pilot_spots(PilotSource(), SEATS):
        families = {canonical_hand_key(q.hand) for q in questions if q.spot == spot}
        assert len(families) >= 1
    assert max(counts.values()) >= 8


def test_pilot_discovery_respects_spot_filters(qtbot, tree_configs, monkeypatch):
    panel = TrainerPanel(lambda: None, tree_configs, tree_configs, None)
    qtbot.addWidget(panel)
    panel.seats = SEATS
    panel.study_pilot_check.setChecked(True)
    panel.filter = replace(panel.filter, hero="BU")
    captured = []

    def collect(_provider, spots, _cards):
        captured.extend(spots)
        return []

    monkeypatch.setattr(panel, "study_candidate_questions", collect)
    panel.study_candidates(PilotSource(), [], "PLO", 19)
    assert captured and all(spot.hero == "BU" for spot in captured)
    assert all(panel.filter.allows_spot(spot) for spot in captured)


def test_study_excludes_gradeable_but_unrecordable_rounded_targets(qtbot, tree_configs, monkeypatch):
    panel = TrainerPanel(lambda: None, tree_configs, tree_configs, None)
    qtbot.addWidget(panel)
    panel.chips_per_bb = 100
    spot = Spot("test", "BU", [])
    results = tuple(StrategyResult(action, 0.333, 0) for action in ("Fold", "Call", "Raise"))
    question = Question(spot, "AsKsQsJs", results, legal_actions=("Fold", "Call", "Raise"))
    assert panel.gradable(results)
    assert panel.target_frequencies(question) is None
    assert not panel.study_question_recordable(question)
    exact = replace(question, results=(*results[:2], StrategyResult("Raise", 0.334, 0)))
    assert panel.study_question_recordable(exact)
    monkeypatch.setattr(
        panel, "candidate", lambda _provider, candidate_spot, _cards: replace(question, spot=candidate_spot)
    )
    source = PilotSource()
    spots = pilot_spots(source, SEATS)
    assert panel.study_candidate_questions(source, spots, 4) == []
    panel.seats = SEATS
    panel.study_pilot_check.setChecked(True)
    assert panel.study_candidate_questions(source, spots, 4) == []
