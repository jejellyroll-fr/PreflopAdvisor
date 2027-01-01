"""A saved selection remains the same publication in review, export and study."""

import json
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QWidget

from preflop_advisor import sqlite_store
from preflop_advisor.config_store import LayeredConfig
from preflop_advisor.hand_review import review
from preflop_advisor.history import TrainingHistory
from preflop_advisor.practice_study import StudyCandidate
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.reference_export import reference_snapshot, write_reference
from preflop_advisor.saved_analysis_catalog import save_analysis, saved_analyses, saved_from_publication
from preflop_advisor.saved_analysis_dialog import AnalysisIndexJob
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import GenerationError, _context_id, pin_saved_generation, publish_generation
from preflop_advisor.trainer_panel import TrainerPanel

from .conftest import REFERENCE_HAND
from .publication_fixtures import PROVENANCE, declaration, setup_source
from .reference_publication_fixture import REFERENCE_RAKE
from .test_hand_review import act, hand_of, matcher_over


def open_saved_selection(qtbot, parent, entry, configs):
    job = AnalysisIndexJob(entry.path, parent, explore_target=entry, tree_reader_configs=configs)
    with qtbot.waitSignal(job.completed, timeout=10000) as completed:
        job.start()
    qtbot.waitUntil(lambda: not job.isRunning(), timeout=10000)
    job.deleteLater()
    selected, preview = completed.args
    assert selected == entry
    return preview


def assert_saved_selection_unavailable(qtbot, parent, entry, configs):
    job = AnalysisIndexJob(entry.path, parent, explore_target=entry, tree_reader_configs=configs)
    with qtbot.waitSignal(job.failed, timeout=10000) as failed:
        job.start()
    qtbot.waitUntil(lambda: not job.isRunning(), timeout=10000)
    job.deleteLater()
    assert failed.args[0]


@pytest.mark.parametrize("database", ["yes", "no"])
def test_saved_selection_stays_pinned_across_review_export_and_study(
    tmp_path, tree_configs, output_configs, qtbot, monkeypatch, database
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
    preset, user = tmp_path / "preset.ini", tmp_path / "user.ini"
    save_analysis(LayeredConfig(preset, user), saved)
    (saved,) = saved_analyses(LayeredConfig(preset, user))
    parent = QWidget()
    qtbot.addWidget(parent)
    selection = open_saved_selection(qtbot, parent, saved, tree_configs)
    generation = selection.tree["_pinned_generation"]
    configs = selection.configs | {"usedatabase": database}
    provider = provider_for(selection.tree, configs)
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    panel = TrainerPanel(lambda: selection.tree, configs, output_configs, history)
    qtbot.addWidget(panel)
    item = json.dumps({"hero": "SB", "line": [], "hand": REFERENCE_HAND}, sort_keys=True, separators=(",", ":"))
    candidates = {str(i): StudyCandidate(str(i), str(i)) for i in range(5)}
    candidates[item] = StudyCandidate(item, item)
    monkeypatch.setattr(panel, "study_candidates", lambda *_: candidates)
    monkeypatch.setattr(panel, "next_hand", lambda: None)
    panel.study_seed.setValue(123)
    panel.study_budget.setValue(2)
    panel.start_study()
    assert panel.study_generation is not None and panel.study_generation.identity == generation.identity
    key = panel.study_key
    assert key, panel.study_status_label.text()
    original = provider.strategy(node_for("SB", []), REFERENCE_HAND)
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}

    def decisions():
        yield hand_of(act("SB", "Fold"), **rake).decisions()[0]
        (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
        publish()
        sqlite_store.clear_stores()
        yield hand_of(act("SB", "Fold"), hand_id="h2", **rake).decisions()[0]

    try:
        reviewed = review(decisions(), matcher)
        snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
        assert [row["generation"] for row in snapshot.rows] == [generation.identity] * 2
        assert all(row["frequency_eligible"] for row in snapshot.rows)
        write_reference(snapshot, tmp_path / "response.json")
        question = panel.question_from_study_id(provider, item)
        assert question is not None and question.results == original
        assert panel.study_key == key
        newer = saved_from_publication(repository)
        assert newer.artifact_sha256 != saved.artifact_sha256
        new_generation, new_manifest = pin_saved_generation(newer.path, newer.artifact_sha256)
        new_selection = published_explorer(new_generation, new_manifest, tree_configs)
        assert provider_for(new_selection.tree, configs).strategy(node_for("SB", []), REFERENCE_HAND) != original
        reopened_selection = open_saved_selection(qtbot, parent, saved, tree_configs)
        assert reopened_selection.tree["_pinned_generation"].identity == generation.identity
        assert provider_for(reopened_selection.tree, configs).strategy(node_for("SB", []), REFERENCE_HAND) == original
        history.close()
        reopened = TrainingHistory(str(tmp_path / "history.db"))
        reopened.open()
        try:
            for selected, same_study in ((selection, True), (new_selection, False)):
                restored = TrainerPanel(lambda selected=selected: selected.tree, configs, output_configs, reopened)
                qtbot.addWidget(restored)
                monkeypatch.setattr(restored, "study_candidates", lambda *_: candidates)
                monkeypatch.setattr(restored, "next_hand", lambda: None)
                restored.study_seed.setValue(123)
                restored.study_budget.setValue(2)
                restored.start_study()
                assert restored.study_progress is not None, restored.study_status_label.text()
                assert (restored.study_key == key) is same_study
                assert restored.study_generation is not None
                assert restored.study_generation.identity == (generation if same_study else new_generation).identity
        finally:
            reopened.close()

        output = tmp_path / "response.json"
        previous = output.read_bytes()
        manifest_path = generation.directory / "generation.json"
        original_manifest = manifest_path.read_bytes()
        manifest_path.write_bytes(original_manifest + b" ")
        assert_saved_selection_unavailable(qtbot, parent, saved, tree_configs)
        with pytest.raises(GenerationError, match="manifest changed"):
            write_reference(snapshot, output)
        assert output.read_bytes() == previous

        manifest_path.write_bytes(original_manifest)
        generation.directory.rename(generation.directory.with_name("moved-generation"))
        assert_saved_selection_unavailable(qtbot, parent, saved, tree_configs)
        with pytest.raises(GenerationError, match="unavailable"):
            write_reference(snapshot, output)
        assert output.read_bytes() == previous
    finally:
        history.close()
        sqlite_store.clear_stores()
