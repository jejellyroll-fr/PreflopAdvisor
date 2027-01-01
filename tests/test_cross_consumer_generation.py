"""One publication remains pinned across review, export and study identity."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from preflop_advisor import sqlite_store
from preflop_advisor.hand_review import review
from preflop_advisor.history import TrainingHistory
from preflop_advisor.practice_study import StudyAssignment, StudyCandidate, StudyProgress
from preflop_advisor.published_explorer import published_explorer
from preflop_advisor.reference_export import reference_snapshot, write_reference
from preflop_advisor.saved_analysis_catalog import saved_from_publication
from preflop_advisor.simulation_catalog import Rake
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import (
    GenerationError,
    _context_id,
    pin_monker_tree,
    pin_saved_generation,
    publish_generation,
)
from preflop_advisor.trainer_panel import TrainerPanel

from .conftest import REFERENCE_HAND
from .publication_fixtures import CONTEXT, PROVENANCE, declaration, publish, setup_source
from .reference_publication_fixture import REFERENCE_RAKE
from .test_hand_review import act, hand_of, matcher_over


def publish_with_rake(source, repository):
    context = CONTEXT | {"rake": REFERENCE_RAKE}
    completion = declaration(source) | {"context_id": _context_id(context)}
    return publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("change_at", ["before", "during"])
def test_reference_rejects_changed_published_action_before_replacing_output(
    tmp_path, tree_configs, database, change_at, monkeypatch
):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    context = CONTEXT | {"rake": {"percent": 5.0, "cap": 3.0, "cap_unit": "bb", "profile": "test"}}
    completion = declaration(source) | {"context_id": _context_id(context)}
    publish_generation(source, repository, context=context, provenance=PROVENANCE, completion=completion)
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    pinned_tree, generation = pin_monker_tree(tree)
    assert generation is not None
    provider = provider_for(pinned_tree, dict(tree_configs) | {"usedatabase": database})
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}
    reviewed = review(hand_of(act("SB", "Fold"), **rake).decisions(), matcher)
    snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
    assert snapshot.rows[0]["frequency_eligible"], reviewed[0].match.note
    output = tmp_path / "reference.json"
    write_reference(snapshot, output)
    previous = output.read_bytes()

    def change_action():
        (generation.directory / "0.rng").write_text("changed after review", encoding="utf-8")

    if change_at == "before":
        change_action()
    else:
        original_document = type(snapshot).document

        def changing_document(self):
            change_action()
            return original_document(self)

        monkeypatch.setattr(type(snapshot), "document", changing_document)
    try:
        with pytest.raises(GenerationError, match="action file changed"):
            write_reference(snapshot, output)
        assert output.read_bytes() == previous
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("database", ["yes", "no"])
@pytest.mark.parametrize("eviction", ["clear", "concurrent_forget"])
def test_real_provider_keeps_one_generation_across_consumers(tmp_path, tree_configs, database, eviction):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_with_rake(source, repository)
    configs = dict(tree_configs) | {"usedatabase": database}
    selected = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(selected.path, selected.artifact_sha256)
    explorer = published_explorer(generation, manifest, configs)
    pinned_tree = explorer.tree
    provider = provider_for(pinned_tree, configs)
    matcher = matcher_over(provider)
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    panel = SimpleNamespace(
        simulation_id="sim0",
        strategy_revision=pinned_tree["strategy_revision"],
        study_generation=generation,
        economic_context_id=generation.context_id,
        identity_status="verified",
        game="PLO",
        stack=100,
        seats=["SB", "BB"],
        ante=0,
        filter="all",
        spot_choice=SimpleNamespace(currentText=lambda: "SB"),
    )
    study_key = TrainerPanel.study_context_key(panel, 123, 10)
    history_path = str(tmp_path / "history.db")
    history = TrainingHistory(history_path)
    history.open()
    assignment = StudyAssignment.create((StudyCandidate("a", "a"), StudyCandidate("b", "b")), seed=123, budget=10)
    progress = StudyProgress.start(assignment, "fixed")
    history.save_study(study_key, progress)
    history.close()
    node = node_for("SB", [])
    original = provider.strategy(node, REFERENCE_HAND)
    assert original
    fold = act("SB", "Fold")
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}
    first = hand_of(fold, **rake).decisions()[0]
    second = hand_of(fold, hand_id="h2", **rake).decisions()[0]

    def publish_mid_batch():
        yield first
        (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
        publish_with_rake(source, repository)
        if eviction == "clear":
            sqlite_store.clear_stores()
        else:
            folder = sqlite_store.canonical_resource_path(pinned_tree["folder"])
            store = sqlite_store._STORES.get(sqlite_store._store_key(folder, ".rng"))
            if database == "yes":
                assert store is not None and store.is_open
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(sqlite_store.forget, folder, store).result(timeout=5)
            if store is not None:
                assert not store.is_open
        generation.check_available()
        yield second

    try:
        reviewed = review(publish_mid_batch(), matcher)
        snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
        assert [row["generation"] for row in snapshot.rows] == [generation.identity] * 2
        assert all(row["frequency_eligible"] for row in snapshot.rows), [item.match.note for item in reviewed]
        assert snapshot.rows[0]["actions"] == snapshot.rows[1]["actions"]
        assert provider.strategy(node, REFERENCE_HAND) == original
        assert TrainerPanel.study_context_key(panel, 123, 10) == study_key
        newer_entry = saved_from_publication(repository)
        newer, newer_manifest = pin_saved_generation(newer_entry.path, newer_entry.artifact_sha256)
        newer_explorer = published_explorer(newer, newer_manifest, configs)
        assert newer.identity != generation.identity
        assert provider_for(newer_explorer.tree, configs).strategy(node, REFERENCE_HAND) != original
        panel.study_generation = newer
        newer_key = TrainerPanel.study_context_key(panel, 123, 10)
        assert newer_key != study_key
        history = TrainingHistory(history_path)
        history.open()
        try:
            assert history.load_study(study_key) == progress
            assert history.load_study(newer_key) is None
        finally:
            history.close()
        write_reference(snapshot, tmp_path / "reference.json")

        output = tmp_path / "reference.json"
        previous = output.read_bytes()
        manifest_path = generation.directory / "generation.json"
        original_manifest = manifest_path.read_bytes()
        changed_manifest = json.loads(original_manifest)
        changed_manifest["annotation"] = "same generation label, changed bytes"
        manifest_path.write_text(json.dumps(changed_manifest), encoding="utf-8")
        with pytest.raises(GenerationError, match="manifest changed"):
            write_reference(snapshot, output)
        assert output.read_bytes() == previous

        manifest_path.write_bytes(original_manifest)
        generation.directory.rename(generation.directory.with_name("moved-generation"))
        with pytest.raises(GenerationError, match="unavailable"):
            write_reference(snapshot, output)
        assert output.read_bytes() == previous
    finally:
        sqlite_store.clear_stores()


@pytest.mark.parametrize("database", ["yes", "no"])
def test_study_restart_restores_only_the_matching_publication(tmp_path, tree_configs, qtbot, monkeypatch, database):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    configs = dict(tree_configs) | {"usedatabase": database}
    history_path = str(tmp_path / "history.db")
    candidates = {str(i): StudyCandidate(str(i), str(i)) for i in range(6)}

    def open_panel():
        history = TrainingHistory(history_path)
        history.open()
        panel = TrainerPanel(lambda: tree, configs, configs, history)
        qtbot.addWidget(panel)
        monkeypatch.setattr(panel, "study_candidates", lambda *_: candidates)
        monkeypatch.setattr(panel, "next_hand", lambda: None)
        panel.study_seed.setValue(123)
        panel.study_budget.setValue(2)
        return panel, history

    first, history = open_panel()
    first.start_study()
    assert first.study_progress is not None, first.study_status_label.text()
    key = first.study_key
    assert first.study_progress.next_item_id() is not None
    first.study_progress.record(0.25)
    pending = first.study_progress.next_item_id()
    assert pending is not None
    presented = list(first.study_progress.presented_ids)
    history.save_study(f"{key}:{first.study_progress.policy}", first.study_progress)
    history.close()

    restored, history = open_panel()
    try:
        restored.start_study()
        assert restored.study_key == key
        assert restored.study_progress is not None
        assert restored.study_progress.next_item_id() == pending
        assert restored.study_progress.losses_bb == [0.25]
        assert restored.study_progress.presented_ids == presented

        (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
        (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
        publish(source, repository, declaration(source))
        restored.start_study()
        assert restored.study_progress is None
        assert "different generation" in restored.study_status_label.text()
        restored.study_seed.setValue(124)
        restored.start_study()
        assert restored.study_key != key
        assert restored.study_progress is not None
        assert restored.study_progress.presented_ids == []
        previous = history.load_study(f"{key}:fixed")
        assert previous is not None
        assert previous.next_item_id() == pending
        assert previous.losses_bb == [0.25]
    finally:
        history.close()
        sqlite_store.clear_stores()


@pytest.mark.parametrize("database", ["yes", "no"])
def test_failed_reference_replace_preserves_previous_export_and_pinned_generation(
    tmp_path, tree_configs, monkeypatch, database
):
    """An interrupted final publish can be retried without losing the previous export."""
    import os
    from pathlib import Path

    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish_with_rake(source, repository)
    selected = saved_from_publication(repository)
    generation, manifest = pin_saved_generation(selected.path, selected.artifact_sha256)
    configs = dict(tree_configs) | {"usedatabase": database}
    explorer = published_explorer(generation, manifest, configs)
    matcher = matcher_over(provider_for(explorer.tree, configs))
    entry = matcher.catalog.entries[0]
    matcher.catalog.entries[0] = replace(entry, meta=replace(entry.meta, rake=Rake(5.0, 3.0, "bb", "test")))
    rake = {"rake_percent": 5.0, "rake_cap": 3.0, "rake_cap_unit": "bb", "rake_profile": "test"}
    reviewed = review(hand_of(act("SB", "Fold"), **rake).decisions(), matcher)
    snapshot = reference_snapshot({"content_hash": "sha256:" + "a" * 64}, reviewed, matcher)
    assert snapshot.rows[0]["frequency_eligible"]
    destination = tmp_path / "reference.json"
    destination.write_text("previous export", encoding="utf-8")
    attempted = []

    def interrupted_replace(temporary, target):
        assert Path(target) == destination
        attempted.append(json.loads(Path(temporary).read_text(encoding="utf-8")))
        raise OSError("simulated interruption before replacement")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", interrupted_replace)
            with pytest.raises(OSError, match="simulated interruption"):
                write_reference(snapshot, destination)
        assert len(attempted) == 1
        assert destination.read_text(encoding="utf-8") == "previous export"
        assert not list(tmp_path.glob(".frequency-reference-*"))
        generation.check_available()
        write_reference(snapshot, destination)
        assert json.loads(destination.read_text(encoding="utf-8")) == attempted[0]
        assert not list(tmp_path.glob(".frequency-reference-*"))
    finally:
        sqlite_store.clear_stores()
