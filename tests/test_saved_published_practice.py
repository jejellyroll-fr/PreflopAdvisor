"""Practice from the catalogue stays bound to the selected publication."""

import pytest
from PySide6.QtWidgets import QDialog

from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.history import TrainingHistory
from preflop_advisor.node_explorer_panel import NodeExplorerPanel
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.strategy_generation import _context_id, pin_saved_generation, publish_generation
from preflop_advisor.trainer import Spot
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import PROVENANCE, declaration, setup_source


@pytest.mark.parametrize("game", ["PLO4", "PLO8"])
@pytest.mark.parametrize("complete", [False, True])
def test_catalogue_practice_uses_selected_generation(tmp_path, tree_configs, qtbot, monkeypatch, complete, game):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    context = {"game": game, "seat_order": ["SB", "BB"], "stack_bb": 100, "chips_per_bb": 2000, "ante_bb": 0}
    completion = declaration(source) | {"context_id": _context_id(context)} if complete else None
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    saved = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(saved.path, saved.artifact_sha256)
    preview = published_explorer(generation, manifest, tree_configs)

    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish_generation(repository=repository, source=source, context=context, provenance=PROVENANCE)
    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    dialog = SavedAnalysisDialog(
        LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"),
        None,
        tree_reader_configs=tree_configs,
        history=history,
    )
    qtbot.addWidget(dialog)
    spot = Spot("SB first in", "SB", [])
    opened = []

    def execute(window):
        if window.windowTitle() == "Published strategy Explorer":
            explorer = window.findChild(NodeExplorerPanel)
            assert explorer is not None and explorer.read_only is not (complete and game != "PLO8")
            explorer.trainRequested.emit(spot)
        else:
            assert window.windowTitle() == "Published strategy practice"
            trainer = window.findChild(TrainerPanel)
            assert trainer is not None
            assert trainer.pinned_spot == spot
            assert trainer.tree_source()["_pinned_generation"].identity == generation.identity
            assert trainer.history is history
            opened.append(trainer)
        return 0

    monkeypatch.setattr(QDialog, "exec", execute)
    try:
        dialog.show_published_explorer(preview)
        assert len(opened) == int(complete and game != "PLO8")
        if game == "PLO8":
            dialog.show_published_practice(preview, spot)
            assert not opened
    finally:
        history.close()
