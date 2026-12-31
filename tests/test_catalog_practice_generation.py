"""Catalogue practice and FPDB references retain the same publication after a swap."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QDialog

from preflop_advisor import sqlite_store
from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.hand_review import review
from preflop_advisor.history import TrainingHistory
from preflop_advisor.node_explorer_panel import NodeExplorerPanel
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.reference_export import reference_snapshot, write_reference
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.saved_analysis_dialog import SavedAnalysisDialog
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import _context_id, pin_saved_generation, publish_generation
from preflop_advisor.trainer_panel import TrainerPanel

from .conftest import REFERENCE_HAND
from .publication_fixtures import PROVENANCE, declaration, setup_source
from .reference_publication_fixture import REFERENCE_RAKE
from .test_hand_review import act, hand_of, matcher_over


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("eviction", ["clear", "concurrent_forget"])
def test_catalogue_training_and_reference_share_generation_after_republication(
    tmp_path, tree_configs, output_configs, qtbot, monkeypatch, database, eviction
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    context = {
        "game": "PLO4",
        "seats": 2,
        "seat_order": ["SB", "BB"],
        "stack_bb": 100,
        "chips_per_bb": 2000,
        "ante_bb": 0,
        "rake": REFERENCE_RAKE,
    }

    def publish():
        completion = declaration(source) | {"context_id": _context_id(context)}
        publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)

    publish()
    saved = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(saved.path, saved.artifact_sha256)
    preview = published_explorer(generation, manifest, tree_configs)
    configs = preview.configs | {"usedatabase": database}
    provider = provider_for(preview.tree, configs)
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    original = provider.strategy(node_for("SB", []), REFERENCE_HAND)
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}

    def decisions():
        yield hand_of(act("SB", "Fold"), **rake).decisions()[0]
        (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
        publish()
        if eviction == "clear":
            sqlite_store.clear_stores()
        else:
            folder = sqlite_store.canonical_resource_path(preview.tree["folder"])
            store = sqlite_store._STORES.get(sqlite_store._store_key(folder, ".rng"))
            if database == "yes":
                assert store is not None and store.is_open
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(sqlite_store.forget, folder, store).result(timeout=5)
            if store is not None:
                assert not store.is_open
        generation.check_available()
        yield hand_of(act("SB", "Fold"), hand_id="h2", **rake).decisions()[0]

    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    dialog = SavedAnalysisDialog(
        LayeredConfig(tmp_path / "preset.ini", tmp_path / "user.ini"),
        None,
        tree_reader_configs=configs,
        output_configs=output_configs,
        history=history,
    )
    qtbot.addWidget(dialog)
    trained = []

    def execute(window):
        if window.windowTitle() == "Published strategy Explorer":
            explorer = window.findChild(NodeExplorerPanel)
            assert explorer is not None
            explorer.refresh()
            assert explorer.train_button.isEnabled()
            explorer.request_train()
        else:
            assert window.windowTitle() == "Published strategy practice"
            trainer = window.findChild(TrainerPanel)
            assert trainer is not None and trainer.pinned_spot is not None
            assert trainer.tree_source()["_pinned_generation"].identity == generation.identity
            pinned_provider = provider_for(trainer.tree_source(), configs)
            assert pinned_provider.strategy(node_for("SB", []), REFERENCE_HAND) == original
            trained.append(trainer.pinned_spot)
        return 0

    monkeypatch.setattr(QDialog, "exec", execute)
    try:
        reviewed = review(decisions(), matcher)
        snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
        assert len(snapshot.rows) == 2
        assert all(row["generation"] == generation.identity and row["frequency_eligible"] for row in snapshot.rows)
        output = tmp_path / "response.json"
        output.write_bytes(b"previous response")
        checks = 0

        def cancel_export():
            nonlocal checks
            checks += 1
            return checks >= 4

        with pytest.raises(InterruptedError, match="export cancelled"):
            write_reference(snapshot, output, cancelled=cancel_export)
        assert output.read_bytes() == b"previous response"
        assert not list(tmp_path.glob(".frequency-reference-*"))
        write_reference(snapshot, output)
        dialog.show_published_explorer(preview)
        assert len(trained) == 1
        newer = saved_from_publication(repository)
        assert newer.artifact_sha256 != saved.artifact_sha256
    finally:
        history.close()
        sqlite_store.clear_stores()
