"""Survey cancellation must interrupt publication verification before a provider opens."""

import pytest

from preflop_advisor import background_jobs, strategy_generation

from .publication_fixtures import publish, setup_source


def test_survey_cancels_while_hashing_a_publication(tmp_path, monkeypatch):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, None)
    job = background_jobs.StrategySurveyJob(7, {"folder": str(repository)}, {}, None)
    cancelled = False
    events = []
    job.cancelled.connect(lambda request: events.append(("cancelled", request)))
    job.failed.connect(lambda request, _message: events.append(("failed", request)))
    job.pinned.connect(lambda request, _tree: events.append(("pinned", request)))
    job.completed.connect(lambda request, _survey: events.append(("completed", request)))
    monkeypatch.setattr(job, "isInterruptionRequested", lambda: cancelled)
    original_hash = strategy_generation._sha256

    def interrupt_hash(path, callback=None):
        nonlocal cancelled
        cancelled = True
        return original_hash(path, callback)

    monkeypatch.setattr(strategy_generation, "_sha256", interrupt_hash)
    job.run()
    assert events == [("cancelled", 7)]


def test_interrupted_verification_is_not_reported_as_user_cancellation(monkeypatch):
    job = background_jobs.StrategySurveyJob(8, {"folder": "unused"}, {}, None)
    events = []
    job.failed.connect(lambda request, message: events.append((request, message)))

    def fail(_tree, *, cancelled):
        assert not cancelled()
        raise InterruptedError("read interrupted")

    monkeypatch.setattr(background_jobs, "pin_monker_tree", fail)
    job.run()
    assert events == [(8, "read interrupted")]


def test_pinning_respects_an_already_cancelled_request(tmp_path):
    source = setup_source(tmp_path)
    repository = tmp_path / "published"
    publish(source, repository, None)
    with pytest.raises(InterruptedError):
        strategy_generation.pin_current_generation(repository, cancelled=lambda: True)
    with pytest.raises(InterruptedError):
        strategy_generation.pin_monker_tree({"folder": str(repository)}, cancelled=lambda: True)
