"""A repeated study request cannot silently switch publication generations."""

import pytest

from preflop_advisor.history import TrainingHistory
from preflop_advisor.practice_study import StudyCandidate
from preflop_advisor.trainer_panel import TrainerPanel

from .publication_fixtures import declaration, publish, setup_source


@pytest.mark.parametrize("existing_link", [True, False])
def test_restart_refuses_new_generation_for_same_request(tmp_path, tree_configs, qtbot, monkeypatch, existing_link):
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

    first, history = open_panel()
    try:
        first.start_study()
        assert first.study_progress is not None, first.study_status_label.text()
        old_key = first.study_key
        assert old_key is not None
        if not existing_link:
            with history.connection:
                history.connection.execute("DELETE FROM study_links")
    finally:
        history.close()

    (source / "0.rng").write_text("(3K)(4A)\n0.6;-100\n", encoding="utf-8")
    (source / "2.rng").write_text("(3K)(4A)\n0.4;1500\n", encoding="utf-8")
    publish(source, repository, declaration(source))
    second, history = open_panel()
    try:
        second.start_study()
        assert second.study_progress is None
        assert "different generation" in second.study_status_label.text()
        assert history.load_study(f"{old_key}:fixed") is not None
        second.study_seed.setValue(124)
        second.start_study()
        assert second.study_progress is not None, second.study_status_label.text()
        assert second.study_key != old_key
    finally:
        history.close()


def test_recovery_ignores_unrelated_damaged_study_but_validates_selected_study(
    tmp_path, tree_configs, qtbot, monkeypatch
):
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
    try:
        with history.connection:
            history.connection.execute(
                "INSERT INTO study_progress(study_key, payload, updated_at) VALUES (?, ?, ?)",
                ("trainer-study-v2:unrelated:fixed", "{", "2026-01-01"),
            )
        panel.start_study()
        assert panel.study_progress is not None, panel.study_status_label.text()
        with pytest.raises(ValueError):
            history.load_study("trainer-study-v2:unrelated:fixed")
    finally:
        history.close()
