"""Analytics handoffs retain the publication used for the survey."""

from types import SimpleNamespace

from preflop_advisor.gui import MainWindow
from preflop_advisor.hand_review import ReviewedTrainingSource
from preflop_advisor.history import default_path
from preflop_advisor.strategy import node_for
from preflop_advisor.strategy_generation import pin_current_generation
from preflop_advisor.trainer import Spot

from .publication_fixtures import declaration, publish, setup_source


def test_survey_handoffs_do_not_silently_switch_to_current(qtbot, tmp_path, monkeypatch):
    main_window = MainWindow(history_path=default_path(tmp_path))
    qtbot.addWidget(main_window)
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    generation = pin_current_generation(repository)
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "ante": 0}
    panel = main_window.analytics
    panel.tree_source = lambda: tree
    main_window.trainer.tree_source = lambda: tree
    main_window.explorer.tree_source = lambda: tree
    panel.survey_tree()
    qtbot.waitUntil(lambda: panel._survey_tree is not None, timeout=10000)
    assert panel._survey_tree["_pinned_generation"].identity == generation.identity

    trainer = main_window.trainer
    assert trainer.prepare_reviewed_training(ReviewedTrainingSource((), generation.identity))
    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    assert pin_current_generation(repository).identity != generation.identity

    drawn = []
    monkeypatch.setattr(trainer, "draw", lambda pinned: drawn.append(pinned) or None)
    trainer.next_hand()
    assert drawn[0]["_pinned_generation"].identity == generation.identity

    spot = Spot("SB first in", "SB", [])
    node = node_for("SB", [])
    monkeypatch.setattr(panel, "selected", lambda: [SimpleNamespace(spot=spot, node=node)])
    requests = []
    panel.trainPublicationRequested.connect(lambda spots, identity: requests.append((spots, identity)))
    panel.train_selected()
    assert requests == [([spot], generation.identity)]
    assert trainer.reviewed_training_tree is None
    assert "publication changed" in trainer.spot_label.text()

    errors = []
    monkeypatch.setattr(main_window, "report_error", errors.append)
    panel.open_selected()
    assert not errors
    explorer = main_window.explorer.explorer
    assert explorer is not None
    assert explorer.provider.generation.identity == generation.identity
    main_window.train_node(spot)
    assert "publication changed" in trainer.spot_label.text()
