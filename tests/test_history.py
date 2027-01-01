#!/usr/bin/env python3
"""The training history: what it stores, what it says back, and what it must not break.

Everything here runs without Qt: the history is a service over an SQLite file, and the
tests open it the way the application does, close it, and read it again.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from preflop_advisor.history import (
    MIGRATIONS,
    SCHEMA_VERSION,
    TODAY,
    HistoryFilter,
    Snapshot,
    TrainingAnswer,
    TrainingHistory,
    daily_since,
    default_path,
    new_session_id,
    now,
    period_since,
)
from preflop_advisor.practice_study import StudyAssignment, StudyCandidate, StudyProgress
from preflop_advisor.scoring import SCORING_VERSION


def answer(
    hand: str = "AhKs4h3s",
    hero: str = "BB",
    line: list[tuple[str, str]] | None = None,
    chosen: str = "Call",
    best: str = "Raise",
    ev_loss: float = 0.30,
    verdict: str = "Mistake",
    simulation: str = "HU-100bb",
    pot: float | None = 8.0,
    **extra: object,
) -> TrainingAnswer:
    return TrainingAnswer(
        hero=hero,
        line=[("SB", "Raise")] if line is None else line,
        hand=hand,
        chosen=chosen,
        best=best,
        ev_loss=ev_loss,
        verdict=verdict,
        simulation=simulation,
        pot=pot,
        chosen_ev=10.0,
        best_ev=610.0,
        **extra,  # type: ignore[arg-type]
    )


@pytest.fixture
def history(tmp_path):
    store = TrainingHistory(default_path(tmp_path), session_id="session-1")
    store.open()
    yield store
    store.close()


# --------------------------------------------------------------------------------------
# What one answer carries


def test_an_answer_names_its_node_by_its_line_of_play():
    """The identity is what history keys on, so it is spelled out, not derived from a file."""
    recorded = answer(line=[("SB", "Raise"), ("BB", "Call")])

    assert recorded.node_id == "BB:SB Raise;BB Call"
    assert recorded.line_text == "SB Raise BB Call"
    assert recorded.family == "vs open"
    assert recorded.family_version == 4
    assert recorded.response == "Call"


def test_the_hand_is_stored_concretely_and_canonically():
    """Two questions, two answers: which cards were held, and what the tree calls them."""
    recorded = answer(hand="AhKs4h3s")

    assert recorded.hand == "AhKs4h3s"
    assert recorded.hand_key == "(3K)(4A)"
    assert "double-suited" in recorded.hand_classes
    assert answer(hand="AdKc4d3c").hand_key == recorded.hand_key


def test_an_unreadable_hand_is_kept_rather_than_refused():
    """A hand that does not convert still happened; its key falls back to what was dealt."""
    assert answer(hand="nonsense").hand_key == "nonsense"


def test_attempt_summary_separates_repeats_and_revisions_before_period_filter(history):
    context = {"identity_status": "verified", "strategy_revision": "generation-a", "economic_context_id": "context-a"}
    history.record(answer(answered_at="2026-08-01T10:00:00+00:00", ev_loss=0.6, **context))
    history.record(answer(hand="AdKc4d3c", answered_at="2026-08-02T10:00:00+00:00", ev_loss=0.2, **context))
    history.record(
        answer(
            answered_at="2026-08-03T10:00:00+00:00", ev_loss=0.4, **(context | {"strategy_revision": "generation-b"})
        )
    )
    history.record(answer(answered_at="2026-08-04T10:00:00+00:00", ev_loss=1.0))

    all_attempts = history.attempt_summary()
    assert (all_attempts.first_answers, all_attempts.repeat_answers) == (2, 1)
    assert all_attempts.first_mean_loss == pytest.approx(0.5)
    assert all_attempts.repeat_mean_loss == pytest.approx(0.2)
    recent = history.attempt_summary(HistoryFilter(since="2026-08-02T00:00:00+00:00"))
    assert (recent.first_answers, recent.repeat_answers) == (1, 1)
    assert recent.first_mean_loss == pytest.approx(0.4)


def test_first_answer_is_shared_across_practice_modes_and_source_decisions(history):
    context = {"identity_status": "verified", "strategy_revision": "generation-a", "economic_context_id": "context-a"}
    for mode, source in (("node", "a"), ("replay", "b"), ("node", "c")):
        history.record(answer(exercise_mode=mode, source_decision_id=source, **context))
    summary = history.attempt_summary()
    assert (summary.first_answers, summary.repeat_answers) == (1, 2)


def test_a_verdict_the_grader_cannot_produce_is_refused(history):
    with pytest.raises(ValueError, match="not one of"):
        history.record(answer(verdict="Almost"))


# --------------------------------------------------------------------------------------
# Persistence


def test_an_answer_survives_a_restart(tmp_path):
    path = default_path(tmp_path)
    with TrainingHistory(path) as first:
        first.record(answer())
        first.close()

    with TrainingHistory(path) as second:
        stored = second.answers()

    assert len(stored) == 1
    assert stored[0].hand == "AhKs4h3s"
    assert stored[0].chosen == "Call"
    assert stored[0].best == "Raise"
    assert stored[0].ev_loss == 0.30
    assert stored[0].verdict == "Mistake"
    assert stored[0].node_id == "BB:SB Raise"


def test_frequency_estimate_and_target_mix_survive_a_restart(tmp_path):
    path = default_path(tmp_path)
    estimate = {"Call": 0.55, "Raise": 0.45}
    target = {"Call": 0.65, "Raise": 0.35}
    with TrainingHistory(path) as first:
        first.record(answer(frequency_estimate=estimate, target_frequencies=target))

    with TrainingHistory(path) as second:
        stored = second.answers()[0]
        snapshot = second.frequency_brier()

    assert dict(stored.frequency_estimate or ()) == estimate
    assert dict(stored.target_frequencies) == target
    assert stored.frequency_brier == pytest.approx(0.02)
    assert snapshot.scored_answers == 1
    assert snapshot.mean_loss == pytest.approx(0.02)


def test_mix_fidelity_uses_only_repeated_same_hand_and_strategy_context(history):
    target = {"Call": 0.5, "Raise": 0.5}
    context = {"target_frequencies": target, "strategy_revision": "policy-a", "economic_context_id": "context-a"}
    history.record(answer(chosen="Call", **context))

    assert history.mix_fidelity().mean_total_variation is None
    assert history.mix_fidelity().contexts == 0

    history.record(answer(chosen="Call", **context))
    snapshot = history.mix_fidelity()
    assert snapshot.contexts == 1
    assert snapshot.mean_total_variation == pytest.approx(0.5)

    history.record(answer(chosen="Raise", **context))
    snapshot = history.mix_fidelity()
    assert snapshot.contexts == 1
    assert snapshot.mean_total_variation == pytest.approx(1 / 6)

    history.record(answer(chosen="Call", **(context | {"strategy_revision": "policy-b"})))
    assert history.mix_fidelity().contexts == 1, "a different policy must not reuse prior choices"


def test_the_session_of_an_answer_is_written_with_it(tmp_path):
    """The sitting is what a trend buckets by, so an answer keeps the one it was made in."""
    path = default_path(tmp_path)
    with TrainingHistory(path, session_id="monday") as monday:
        monday.record(answer())
    with TrainingHistory(path, session_id="tuesday") as tuesday:
        tuesday.record(answer())

    with TrainingHistory(path) as history:
        assert history.sessions() == ["tuesday", "monday"]


def test_the_file_is_created_beside_the_configuration(tmp_path):
    """A history is the user's, not one simulation's: deleting a tree keeps what was learned."""
    assert default_path(tmp_path) == str(tmp_path / "training.db")


def test_a_session_id_is_not_the_same_twice():
    assert new_session_id() != new_session_id()


def test_the_timestamp_is_written_in_utc():
    assert now().endswith("+00:00")


# --------------------------------------------------------------------------------------
# Migrations


def test_a_database_of_an_older_schema_is_migrated_in_place(tmp_path):
    """The rows are the user's history and cannot be regenerated, so nothing is rebuilt."""
    path = default_path(tmp_path)
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATIONS[0])
    conn.executescript(MIGRATIONS[1])
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        """INSERT INTO answers(
            answered_at, session_id, simulation, node_id, line, hero, family, hand,
            hand_key, chosen, best, ev_loss, verdict, chips_per_bb
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "2026-01-01T00:00:00+00:00",
            "old-session",
            "HU-100bb",
            "BB:SB Raise",
            "SB Raise",
            "BB",
            "defend",
            "AhKs4h3s",
            "(3K)(4A)",
            "Call",
            "Raise",
            0.30,
            "Mistake",
            100.0,
        ),
    )
    conn.commit()
    conn.close()

    with TrainingHistory(path) as history:
        stored = history.answers()[0]
        assert stored.family == "defend"
        assert stored.family_version == 1
        assert stored.game is None
        assert stored.stack_bb is None
        assert stored.strategy_revision is None
        assert stored.identity_status == "unverified"
        assert history.weaknesses("family")[0].key == "Legacy family: defend"

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 1
    finally:
        conn.close()


def test_migrating_a_history_is_idempotent(tmp_path):
    path = default_path(tmp_path)
    with TrainingHistory(path) as history:
        history.record(answer())
    with TrainingHistory(path) as history:
        assert history.snapshot().hands == 1


def test_study_arm_survives_restart_and_can_be_forgotten(tmp_path):
    path = default_path(tmp_path)
    assignment = StudyAssignment.create(
        (
            StudyCandidate("item-a", "family-a"),
            StudyCandidate("item-b", "family-b"),
            StudyCandidate("item-c", "family-c"),
        ),
        seed=17,
        budget=2,
        assessment_delay=timedelta(0),
    )
    progress = StudyProgress.start(assignment, "adaptive")
    first_item = progress.next_item_id()
    assert first_item is not None
    progress.record(0.25, frequency_brier=0.5)
    progress.next_item_id()
    progress.record(0.5)
    for item_id in progress.assessment_ids(datetime.now(timezone.utc)):
        progress.record_assessment(item_id, 0.75)

    with TrainingHistory(path) as store:
        store.save_study("tree:revision:adaptive", progress)

    with TrainingHistory(path) as store:
        restored = store.load_study("tree:revision:adaptive")
        assert restored is not None
        assert restored.to_json() == progress.to_json()
        assert restored.next_item_id() == progress.next_item_id()
        store.delete_study("tree:revision:adaptive")
        assert store.load_study("tree:revision:adaptive") is None


def test_a_history_written_by_a_newer_build_is_refused_rather_than_mangled(tmp_path):
    path = default_path(tmp_path)
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()

    with pytest.raises(sqlite3.DatabaseError, match="newer version"):
        TrainingHistory(path).open()


def test_the_indexes_the_queries_lean_on_exist(tmp_path):
    """Aggregates are meant to stay fast over hundreds of thousands of answers."""
    path = default_path(tmp_path)
    with TrainingHistory(path) as history:
        names = {row[0] for row in history.connection.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}

    assert {
        "idx_answers_time",
        "idx_answers_node",
        "idx_answers_session",
        "idx_answers_simulation_id_node",
        "idx_answers_context",
        "idx_answers_training_context",
        "idx_answers_mix_context",
    } <= names


def test_answers_keep_the_known_training_context_and_unverified_identity(history):
    history.record(
        answer(
            game="PLO5",
            chips_per_bb=100.0,
            simulation_id="table-1",
            stack_bb=150.0,
            table_size=6,
            ante_bb=0.1,
            grading_version=SCORING_VERSION,
            exercise_mode="source-retraining",
        )
    )

    stored = history.answers()[0]
    assert (stored.game, stored.stack_bb, stored.table_size, stored.ante_bb) == ("PLO5", 150.0, 6, 0.1)
    assert stored.grading_version == SCORING_VERSION
    assert stored.exercise_mode == "source-retraining"
    assert stored.strategy_revision is None
    assert stored.economic_context_id is None
    assert stored.source_decision_id is None
    assert stored.identity_status == "unverified"


def test_context_filters_isolate_game_depth_and_economic_identity(history):
    history.record(answer(game="PLO", stack_bb=40.0, economic_context_id="cash-rake-5"))
    history.record(answer(game="PLO", stack_bb=100.0, economic_context_id="cash-rake-5"))
    history.record(answer(game="PLO8", stack_bb=40.0, economic_context_id="cash-rake-5"))
    history.record(answer(game="PLO", stack_bb=40.0, economic_context_id="cash-rake-10"))

    selected = HistoryFilter(
        game="PLO",
        stack_bb=40.0,
        economic_context_id="cash-rake-5",
    )
    assert history.snapshot(selected).hands == 1
    assert history.answers(selected)[0].economic_context_id == "cash-rake-5"


def test_context_filters_keep_revision_and_each_economic_decision_separate(history):
    common = {
        "game": "PLO",
        "stack_bb": 40.0,
        "table_size": 6,
        "ante_bb": 0.0,
        "simulation_id": "catalogue:table-1",
        "identity_status": "verified",
        "strategy_revision": "sha256:solution-v1",
        "economic_context_id": "cash:rake-5",
    }
    history.record(answer(ev_loss=0.0, **common))
    history.record(answer(ev_loss=1.0, **{**common, "stack_bb": 100.0}))
    history.record(answer(ev_loss=3.0, **{**common, "game": "PLO8"}))
    history.record(answer(ev_loss=5.0, **{**common, "economic_context_id": "cash:rake-8"}))
    history.record(answer(ev_loss=7.0, **{**common, "strategy_revision": "sha256:solution-v2"}))

    def selected(**changes: object) -> HistoryFilter:
        return HistoryFilter(**{**common, **changes})

    assert history.snapshot(selected()).ev_loss_per_hand == pytest.approx(0.0)
    assert history.snapshot(selected(stack_bb=100.0)).ev_loss_per_hand == pytest.approx(1.0)
    assert history.snapshot(selected(game="PLO8")).ev_loss_per_hand == pytest.approx(3.0)
    assert history.snapshot(selected(economic_context_id="cash:rake-8")).ev_loss_per_hand == pytest.approx(5.0)
    assert history.snapshot(selected(strategy_revision="sha256:solution-v2")).ev_loss_per_hand == pytest.approx(7.0)


def test_native_feature_taxonomy_is_versioned_in_history_without_backfilling_legacy_rows(history):
    history.record(answer(hand_feature_taxonomy="poker-eval-hand-features/v1"))
    history.record(answer())

    selected = HistoryFilter(hand_feature_taxonomy="poker-eval-hand-features/v1")
    assert history.snapshot(selected).hands == 1
    stored = history.answers()
    assert {row.hand_feature_taxonomy for row in stored} == {None, "poker-eval-hand-features/v1"}


def test_context_query_uses_the_composite_training_index(history):
    plan = history.connection.execute(
        """
        EXPLAIN QUERY PLAN
        SELECT a.node_id FROM answers a
        WHERE a.simulation_id = ? AND a.game = ? AND a.stack_bb = ?
          AND a.table_size = ? AND a.ante_bb = ? AND a.strategy_revision = ?
          AND a.economic_context_id = ? AND a.identity_status = ?
        """,
        ("table-1", "PLO", 40.0, 6, 0.0, "sha256:solution-v1", "cash:rake-5", "verified"),
    ).fetchall()

    assert any("idx_answers_training_context" in row[3] for row in plan)


@pytest.mark.parametrize("version", [2, 3])
def test_prior_family_versions_are_kept_separate_from_current_labels(history, tmp_path, version):
    history.record(answer())
    with sqlite3.connect(tmp_path / "training.db") as conn:
        conn.execute("UPDATE answers SET family_version = ?", (version,))

    assert history.weaknesses("family")[0].key == f"Legacy family v{version}: vs open"


# --------------------------------------------------------------------------------------
# What the history says


def test_the_snapshot_counts_hands_losses_and_verdicts(history):
    history.record(answer(ev_loss=0.30, verdict="Mistake"))
    history.record(answer(ev_loss=0.00, verdict="Correct"))
    history.record(answer(ev_loss=1.20, verdict="Blunder"))

    snapshot = history.snapshot()

    assert snapshot.hands == 3
    assert snapshot.ev_loss == pytest.approx(1.50)
    assert snapshot.ev_loss_per_hand == pytest.approx(0.50)
    assert snapshot.accuracy == pytest.approx(1 / 3)
    assert snapshot.counts == {"Correct": 1, "Inaccuracy": 0, "Mistake": 1, "Blunder": 1}


def test_an_empty_history_says_nothing_rather_than_dividing_by_zero(history):
    assert history.snapshot() == Snapshot(counts={"Correct": 0, "Inaccuracy": 0, "Mistake": 0, "Blunder": 0})


def test_a_hand_whose_pot_is_unknown_does_not_drag_the_ratio_down(history):
    """The tree could not be costed, so the loss is counted but the ratio abstains."""
    history.record(answer(ev_loss=0.40, pot=None))
    history.record(answer(ev_loss=0.20, pot=10.0))

    snapshot = history.snapshot()

    assert snapshot.hands == 2
    assert snapshot.costed_hands == 1
    assert snapshot.pot_loss == pytest.approx(0.02)


def test_the_worst_nodes_are_ranked_per_hand_not_per_total(history):
    """A node asked once and answered badly is a leak; one asked fifty times is not."""
    for _ in range(5):
        history.record(answer(line=[("SB", "Raise")], ev_loss=0.10))
    history.record(answer(line=[], hero="SB", ev_loss=1.00))

    worst = history.weaknesses("node")

    assert worst[0].key == "SB:"
    assert worst[0].per_hand == pytest.approx(1.00)
    assert worst[1].key == "BB:SB Raise"
    assert worst[1].hands == 5


def test_a_grouping_answered_too_rarely_to_rank_is_left_out(history):
    history.record(answer(hero="SB", line=[], ev_loss=1.00))
    for _ in range(3):
        history.record(answer(hero="BB", ev_loss=0.10))

    ranked = history.weaknesses("position", min_hands=3)

    assert [entry.key for entry in ranked] == ["BB"]


def test_the_breakdowns_read_positions_families_and_hand_classes(history):
    history.record(answer(hero="BB", line=[("SB", "Raise")], ev_loss=0.60, hand="AhKs4h3s"))
    history.record(answer(hero="SB", line=[], ev_loss=0.00, verdict="Correct", hand="2c2d7h8s"))

    assert history.weaknesses("position")[0].key == "BB"
    assert history.weaknesses("family")[0].key == "vs open"
    assert history.weaknesses("hand_class")[0].key == "double-suited"


def test_legacy_family_rows_are_labeled_and_not_mixed_with_new_rows(history):
    history.record(answer())
    history.connection.execute("UPDATE answers SET family_version = 1")
    history.record(answer())

    tally = history.tally("family")

    assert set(tally) == {"Legacy family: vs open", "vs open"}
    assert history.answers()[0].family_version == 4
    assert history.answers()[1].family_version == 1


def test_a_grouping_that_does_not_exist_is_refused(history):
    with pytest.raises(ValueError, match="not one of"):
        history.weaknesses("astrology")


def test_every_grouping_can_be_tallied_at_once(history):
    """The sampler weighs every node it may ask, not the ten worst, so it reads them all."""
    history.record(answer(hero="BB", ev_loss=0.60))
    history.record(answer(hero="BB", ev_loss=0.20, verdict="Correct"))
    history.record(answer(hero="SB", line=[], ev_loss=0.10))

    by_position = history.tally("position")

    assert set(by_position) == {"BB", "SB"}
    assert by_position["BB"].hands == 2
    assert by_position["BB"].ev_loss == pytest.approx(0.80)
    assert by_position["BB"].per_hand == pytest.approx(0.40)
    assert by_position["BB"].correct == 1
    assert by_position["SB"].hands == 1


def test_the_ranking_is_the_tally_ordered_worst_first(history):
    """One query behind both readings, so a grouping cannot mean two things."""
    history.record(answer(hero="BB", ev_loss=0.60))
    history.record(answer(hero="BB", ev_loss=0.20))
    history.record(answer(hero="SB", line=[], ev_loss=0.05))

    ranked = sorted(history.tally("position").values(), key=lambda entry: (-entry.per_hand, entry.key))

    assert history.weaknesses("position") == ranked
    assert [entry.key for entry in ranked] == ["BB", "SB"]


def test_the_ranking_still_honours_its_filters_and_its_floor(history):
    history.record(answer(hero="BB", ev_loss=0.60, simulation="HU-100bb"))
    history.record(answer(hero="SB", line=[], ev_loss=0.90, simulation="6max-100bb"))

    only_one = history.weaknesses("position", HistoryFilter(simulation="HU-100bb"))

    assert [entry.key for entry in only_one] == ["BB"]
    assert history.weaknesses("position", min_hands=2) == []


def test_a_tally_by_a_grouping_that_does_not_exist_is_refused(history):
    with pytest.raises(ValueError, match="not one of"):
        history.tally("astrology")


def test_the_trend_runs_from_the_oldest_sitting_to_the_newest(tmp_path):
    path = default_path(tmp_path)
    for session, loss in (("first", 0.50), ("second", 0.20)):
        with TrainingHistory(path, session_id=session) as history:
            history.record(answer(ev_loss=loss))
            history.record(answer(ev_loss=loss))

    with TrainingHistory(path) as history:
        points = history.trend()

    assert [point.bucket for point in points] == ["first", "second"]
    assert points[0].per_hand == pytest.approx(0.50)
    assert points[1].per_hand == pytest.approx(0.20)


def test_the_trend_can_bucket_a_day_sitting(tmp_path):
    path = default_path(tmp_path)
    with TrainingHistory(path, session_id="a") as history:
        history.record(answer(answered_at="2026-08-01T10:00:00+00:00"))
        history.record(answer(answered_at="2026-08-02T10:00:00+00:00"))
    with TrainingHistory(path) as history:
        points = history.trend(by="day")

    assert [point.bucket for point in points] == ["2026-08-01", "2026-08-02"]


def test_a_trend_bucketed_weekly_is_not_a_thing(history):
    with pytest.raises(ValueError, match="session or by day"):
        history.trend(by="week")


# --------------------------------------------------------------------------------------
# Reading part of it


def test_the_history_can_be_read_one_simulation_at_a_time(history):
    history.record(answer(simulation="HU-100bb", ev_loss=1.00))
    history.record(answer(simulation="6max-100bb", ev_loss=0.00, verdict="Correct"))

    filtered = history.snapshot(HistoryFilter(simulation="HU-100bb"))

    assert filtered.hands == 1
    assert filtered.ev_loss == pytest.approx(1.00)
    assert history.simulations() == ["6max-100bb", "HU-100bb"]


def test_the_history_can_be_read_by_date(history):
    history.record(answer(answered_at="2026-08-01T10:00:00+00:00", ev_loss=1.00))
    history.record(answer(answered_at="2026-09-10T10:00:00+00:00", ev_loss=0.10))

    # Measured from a fixed day: from today, both answers age out of the window and the
    # test starts failing a month after the dates above were written.
    reference = datetime(2026, 9, 22, 18, 0, tzinfo=timezone.utc)
    recent = history.snapshot(HistoryFilter(since=daily_since(30, reference)))

    assert recent.hands == 1
    assert recent.ev_loss == pytest.approx(0.10)


def test_today_is_the_calendar_day_and_not_the_last_twenty_four_hours():
    """The two periods are different things, and just after midnight they differ by a day.

    Read as a rolling window, a period labelled *Today* would count yesterday evening and
    its totals would not match its name.
    """
    reference = datetime.now(timezone.utc).astimezone().replace(hour=0, minute=30, second=0, microsecond=0)

    day_start = datetime.fromisoformat(period_since(TODAY, reference))
    rolling = datetime.fromisoformat(daily_since(1, reference))

    assert rolling == reference - timedelta(days=1)
    assert day_start > rolling, "the day begins half an hour back, not twenty-four hours back"
    assert day_start <= reference


def test_the_periods_that_are_not_today_are_still_rolling_windows():
    reference = datetime(2026, 9, 22, 18, 0, tzinfo=timezone.utc)

    assert period_since(None) is None, "everything is not a timestamp"
    assert period_since(7, reference) == daily_since(7, reference)


def test_the_today_filter_leaves_out_an_answer_made_just_before_midnight(history):
    """The boundary is the one the reader had, and the comparison is still made in UTC."""
    local_now = datetime.now(timezone.utc).astimezone()
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = (midnight - timedelta(minutes=10)).astimezone(timezone.utc).isoformat(timespec="seconds")
    today = (midnight + timedelta(minutes=10)).astimezone(timezone.utc).isoformat(timespec="seconds")
    history.record(answer(hand="2c2d7h8s", answered_at=yesterday))
    history.record(answer(hand="AhKs4h3s", answered_at=today))

    counted = history.snapshot(HistoryFilter(since=period_since(TODAY, local_now)))

    assert counted.hands == 1
    assert history.answers()[0].hand == "AhKs4h3s"


def test_the_history_can_be_read_by_sitting(history):
    history.record(answer(session_id="monday", ev_loss=1.00))
    history.record(answer(session_id="tuesday", ev_loss=0.10))

    assert history.snapshot(HistoryFilter(session_id="monday")).hands == 1


def test_an_answer_keeps_its_own_session_when_it_brings_one(history):
    """A script importing an older session's answers says which session they were made in."""
    history.record(answer(session_id="imported"))

    assert history.answers()[0].session_id == "imported"


def test_the_answers_come_back_newest_first(history):
    history.record(answer(answered_at="2026-08-01T10:00:00+00:00", hand="2c2d7h8s"))
    history.record(answer(answered_at="2026-08-02T10:00:00+00:00", hand="AhKs4h3s"))

    stored = history.answers()

    assert [entry.hand for entry in stored] == ["AhKs4h3s", "2c2d7h8s"]


def test_an_answer_can_be_read_back_whole(history):
    history.record(answer())

    stored = history.answers()[0]

    assert stored.hero == "BB"
    assert stored.line == "SB Raise"
    assert stored.family == "vs open"
    assert stored.family_version == 4
    assert stored.hand_key == "(3K)(4A)"
    assert stored.best == "Raise"
    assert stored.best_ev == 610.0
    assert stored.pot == 8.0


def test_a_deleted_simulation_still_has_its_history(history):
    """The history never reads a range folder, so a folder that moved cannot break it."""
    history.record(answer(simulation="/gone/HU-100bb"))

    assert history.simulations() == ["/gone/HU-100bb"]
    assert history.snapshot(HistoryFilter(simulation="/gone/HU-100bb")).hands == 1


def test_a_session_drilled_for_a_reviewed_hand_keeps_the_link(history):
    """What a real mistake produced is readable back: the answers it was drilled for."""
    history.record(answer(source="2024-05-01 #1234", ev_loss=1.20))
    history.record(answer(source="", ev_loss=0.10))

    linked = history.snapshot(HistoryFilter(source="2024-05-01 #1234"))

    assert linked.hands == 1
    assert linked.ev_loss == pytest.approx(1.20)
    assert history.answers(HistoryFilter(source="2024-05-01 #1234"))[0].source == "2024-05-01 #1234"


def test_an_answer_the_trainer_drew_itself_has_no_source(history):
    """Empty rather than a word: the ordinary case is that nothing asked for it."""
    history.record(answer())

    assert history.answers()[0].source is None


# --------------------------------------------------------------------------------------
# Clearing it


def test_clearing_the_history_forgets_every_answer(history):
    history.record(answer())
    history.record(answer())

    assert history.clear() == 2
    assert history.snapshot().hands == 0


def test_clearing_one_simulation_leaves_the_others(history):
    history.record(answer(simulation="HU-100bb"))
    history.record(answer(simulation="6max-100bb"))

    assert history.clear(HistoryFilter(simulation="HU-100bb")) == 1
    assert history.simulations() == ["6max-100bb"]


def test_clearing_is_scoped_to_the_whole_filter_not_only_its_simulation(history):
    """A window showing one simulation over one period offers to clear exactly that.

    Clearing by simulation alone deleted the answers the window was not showing, which is
    the kind of surprise an irreversible button must not have.
    """
    history.record(answer(simulation="HU-100bb", answered_at="2020-01-01T10:00:00+00:00"))
    history.record(answer(simulation="HU-100bb", answered_at="2030-01-01T10:00:00+00:00"))

    removed = history.clear(HistoryFilter(simulation="HU-100bb", since="2025-01-01T00:00:00+00:00"))

    assert removed == 1
    assert history.snapshot().hands == 1, "the answer outside the period is still there"


def test_clearing_does_not_touch_the_simulations_or_the_configuration(tmp_path):
    """The one thing "clear my history" must not cost the user is their simulations."""
    tree_folder = tmp_path / "ranges" / "HU-100bb"
    tree_folder.mkdir(parents=True)
    (tree_folder / "preflop.db").write_text("a strategy database")
    configuration = tmp_path / "config.ini"
    configuration.write_text("[TreeInfos]\ntable1 = HU-100bb\n")

    history = TrainingHistory(default_path(tmp_path))
    with history:
        history.record(answer(simulation=str(tree_folder)))
        assert history.clear() == 1

    assert (tree_folder / "preflop.db").read_text() == "a strategy database"
    assert configuration.read_text() == "[TreeInfos]\ntable1 = HU-100bb\n"


def test_clearing_one_simulation_removes_its_hand_classes_too(history):
    """The classes hang off the answers; leaving them would rank hands that are gone."""
    history.record(answer(simulation="HU-100bb", hand="2c2d7h8s"))
    history.record(answer(simulation="6max-100bb", hand="AhKs4h3s"))

    history.clear(HistoryFilter(simulation="HU-100bb"))

    classes = {entry.key for entry in history.weaknesses("hand_class")}
    assert "double-suited" in classes
    assert "pocket pair" not in classes


def test_an_unopened_history_says_so_rather_than_raising_something_else(tmp_path):
    history = TrainingHistory(default_path(tmp_path))

    with pytest.raises(sqlite3.ProgrammingError, match="not open"):
        history.record(answer())

    with pytest.raises(sqlite3.ProgrammingError, match="not open"):
        history.snapshot()
