"""Study provenance survives restart and is checked before resuming."""

import json
import shutil
from dataclasses import replace

import pytest

from preflop_advisor.history import TrainingHistory
from preflop_advisor.practice_study import StudyCandidate, StudyProgress
from preflop_advisor.strategy import node_for, provider_for
from preflop_advisor.strategy_generation import pin_monker_tree, pin_saved_generation
from preflop_advisor.trainer_panel import TrainerPanel, same_study_publication

from .conftest import REFERENCE_HAND
from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("database", ["yes", "no"])
def test_study_resumes_identical_relocated_publication(tmp_path, tree_configs, qtbot, monkeypatch, database):
    configs = dict(tree_configs) | {"usedatabase": database}
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree, original = pin_monker_tree({"folder": str(repository), "table_key": "stable", "plrs": 2, "game": "PLO"})
    assert original is not None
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
    assert first.study_progress and first.study_key
    key = first.study_key
    progress = first.study_progress
    recorded = progress.generation_context
    assert recorded is not None
    progress.next_item_id()
    progress.record(0.25)
    history.save_study(f"{key}:{progress.policy}", progress)
    with history.connection:
        history.connection.execute("DELETE FROM study_progress WHERE study_key=?", (f"{key}:adaptive",))
    history.close()

    moved = tmp_path / "archive" / "renamed"
    moved.parent.mkdir()
    shutil.move(str(original.directory), moved)
    relocated, _ = pin_saved_generation(moved / "generation.json", original.manifest_digest)
    tree.update(folder=str(moved), _pinned_generation=relocated)
    assert provider_for(tree, configs).strategy(node_for("SB", []), REFERENCE_HAND)
    restored, history = open_panel()
    try:
        restored.start_study()
        assert restored.study_progress is not None, restored.study_status_label.text()
        assert restored.study_key == key
        assert restored.study_progress.losses_bb == [0.25]
        assert restored.study_progress.generation_context == recorded
        assert restored.study_generation == relocated
        assert "Resumed matching study" in restored.study_status_label.text()
        assignment = restored.load_study_assignment(key, candidates, 123, 2)
        assert assignment is not None
        restored.activate_study(key, assignment[0], assignment[1], "adaptive", 2, 123, resumed=True)
        adaptive = history.load_study(f"{key}:adaptive")
        assert adaptive is not None and adaptive.generation_context == recorded
    finally:
        history.close()

    assert same_study_publication(recorded, replace(recorded, provider_directory=str(moved)))
    for changed in (
        replace(recorded, manifest_digest="0" * 64),
        replace(recorded, generation_id="other"),
        replace(recorded, context_id="other"),
        replace(recorded, source="other"),
        replace(recorded, validator_status="unverified"),
        replace(recorded, source_complete=False),
        replace(recorded, economic_context_verified=False),
    ):
        assert not same_study_publication(recorded, changed)


def test_study_checks_persisted_generation_before_resume(tmp_path, tree_configs, qtbot, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    history_path = str(tmp_path / "history.db")
    candidates = {str(i): StudyCandidate(str(i), str(i)) for i in range(6)}

    def open_panel():
        history = TrainingHistory(history_path)
        history.open()
        panel = TrainerPanel(lambda: tree, tree_configs, tree_configs, history)
        qtbot.addWidget(panel)
        monkeypatch.setattr(panel, "study_candidates", lambda *_: candidates)
        monkeypatch.setattr(panel, "next_hand", lambda: None)
        panel.study_seed.setValue(123)
        panel.study_budget.setValue(2)
        return panel, history

    panel, history = open_panel()
    panel.start_study()
    assert panel.study_progress is not None, panel.study_status_label.text()
    key = panel.study_key
    assert key is not None
    progress = history.load_study(f"{key}:fixed")
    assert progress is not None and progress.generation_context is not None
    context = progress.generation_context
    assert panel.study_generation is not None
    assert context.generation_id == panel.study_generation.generation_id
    assert context.manifest_digest == panel.study_generation.manifest_digest
    assert context.context_id == panel.study_generation.context_id
    assert context.economic_context_verified == panel.study_generation.economic_eligible
    assert context.economic_context_verified
    assert context.provider_directory == str(panel.study_generation.directory)
    assert StudyProgress.from_json(progress.to_json()).generation_context == context
    progress.next_item_id()
    progress.record(0.25)
    history.save_study(f"{key}:fixed", progress)
    history.close()

    restored, history = open_panel()
    try:
        restored.start_study()
        assert restored.study_progress is not None
        assert restored.study_key == key
        assert restored.study_status_label.text().startswith("Resumed matching study")
        assert restored.study_progress.generation_context == context
        history.save_study(f"{key}:fixed", replace(progress, generation_context=replace(context, source="other")))
        restarted, other_history = open_panel()
        try:
            restarted.start_study()
            assert restarted.study_progress is None
            assert "incompatible" in restarted.study_status_label.text()
        finally:
            other_history.close()
    finally:
        history.close()


def test_invalid_saved_generation_context_is_rejected():
    from preflop_advisor.practice_study import StudyAssignment

    assignment = StudyAssignment.create((StudyCandidate("a", "a"), StudyCandidate("b", "b")), seed=1, budget=1)
    payload = json.loads(StudyProgress.start(assignment, "fixed").to_json())
    payload["generation_context"] = {
        "generation_id": "id",
        "manifest_digest": "bad",
        "context_id": "context",
        "source": "source",
        "provider_directory": "directory",
        "validator_status": "verified",
        "source_complete": True,
    }
    with pytest.raises(ValueError, match="manifest digest"):
        StudyProgress.from_json(json.dumps(payload))


def test_missing_arm_is_recreated_with_generation_provenance(tmp_path, tree_configs, qtbot, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    history_path = str(tmp_path / "history.db")
    candidates = {str(i): StudyCandidate(str(i), str(i)) for i in range(6)}

    def open_panel():
        history = TrainingHistory(history_path)
        history.open()
        panel = TrainerPanel(lambda: tree, tree_configs, tree_configs, history)
        qtbot.addWidget(panel)
        monkeypatch.setattr(panel, "study_candidates", lambda *_: candidates)
        monkeypatch.setattr(panel, "next_hand", lambda: None)
        panel.study_seed.setValue(123)
        panel.study_budget.setValue(2)
        return panel, history

    panel, history = open_panel()
    panel.start_study()
    key = panel.study_key
    assert key and panel.study_progress and panel.study_progress.generation_context
    context = panel.study_progress.generation_context
    policy = panel.study_progress.policy
    with history.connection:
        history.connection.execute("DELETE FROM study_progress WHERE study_key=?", (f"{key}:{policy}",))
    history.close()

    restored, history = open_panel()
    try:
        restored.start_study()
        assert restored.study_progress is not None, restored.study_status_label.text()
        assert restored.study_progress.generation_context == context
        saved = history.load_study(f"{key}:{policy}")
        assert saved is not None and saved.generation_context == context
    finally:
        history.close()
    restarted, history = open_panel()
    try:
        restarted.start_study()
        assert restarted.study_progress is not None, restarted.study_status_label.text()
        assert restarted.study_progress.generation_context == context
    finally:
        history.close()


def test_older_study_requires_explicit_new_session(tmp_path, tree_configs, qtbot, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, declaration(source))
    tree = {"folder": str(repository), "plrs": 2, "game": "PLO", "bb": 100, "infos": "no Rake"}
    history = TrainingHistory(str(tmp_path / "history.db"))
    history.open()
    panel = TrainerPanel(lambda: tree, tree_configs, tree_configs, history)
    qtbot.addWidget(panel)
    candidates = {str(i): StudyCandidate(str(i), str(i)) for i in range(6)}
    monkeypatch.setattr(panel, "study_candidates", lambda *_: candidates)
    monkeypatch.setattr(panel, "next_hand", lambda: None)
    panel.start_study()
    assert panel.study_progress is not None
    old_key = panel.study_context_key(panel.study_seed.value(), panel.study_budget.value(), legacy=True)
    history.save_study(f"{old_key}:fixed", replace(panel.study_progress, generation_context=None))
    new_key = panel.study_key
    assert new_key is not None
    panel.pause_study("test")
    with history.connection:
        history.connection.execute("DELETE FROM study_progress WHERE study_key LIKE ?", (f"{new_key}:%",))
    try:
        panel.start_study()
        assert panel.study_progress is None
        assert "Older study lacks provider provenance" in panel.study_status_label.text()
        panel.study_seed.setValue(panel.study_seed.value() + 1)
        panel.start_study()
        assert panel.study_progress is not None
        assert history.load_study(f"{old_key}:fixed") is not None
    finally:
        history.close()
