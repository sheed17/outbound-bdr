"""The Friday report: one Slack message at 16:00 Pacific, business days only, off by default."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_workflow import PT, Clock

from bdr.adapters.chat import FakeChat
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Job
from bdr.weekly_job import ensure_results_schedule, results_handlers

ON = Settings(_env_file=None, weekly_report="on")
OFF = Settings(_env_file=None)
TUESDAY = datetime(2027, 2, 2, 10, tzinfo=PT)
FRIDAY = datetime(2027, 2, 5, 16, tzinfo=PT)


def jobs(sf):
    with sf() as s:
        return list(s.scalars(select(Job).where(Job.kind == "weekly_report").order_by(Job.id)))


@pytest.fixture
def job(session_factory):
    chat, clock = FakeChat(), Clock(TUESDAY)

    def run(at, settings=ON):
        clock.now = at.astimezone(UTC)
        return run_due_jobs(
            session_factory, results_handlers(session_factory, chat, settings, clock), clock.now
        )

    return chat, run


def test_it_is_off_by_default(session_factory):
    assert OFF.weekly_report == "off"
    ensure_results_schedule(session_factory, OFF, TUESDAY)
    assert jobs(session_factory) == []


def test_friday_at_four_posts_one_message_and_schedules_the_next(session_factory, job):
    chat, run = job
    ensure_results_schedule(session_factory, ON, TUESDAY)
    ensure_results_schedule(session_factory, ON, TUESDAY)
    assert [j.run_at for j in jobs(session_factory)] == [FRIDAY]
    run(FRIDAY - timedelta(minutes=1))
    assert chat.alerts == []
    run(FRIDAY + timedelta(seconds=2))
    run(FRIDAY + timedelta(hours=1))
    assert len(chat.alerts) == 1 and "Change one thing" in chat.alerts[0]
    # Friday February 12 is a working day; the next one is a week later
    assert jobs(session_factory)[-1].run_at == FRIDAY + timedelta(days=7)


def test_a_quiet_friday_is_skipped(session_factory):
    ensure_results_schedule(session_factory, ON, datetime(2026, 12, 21, 10, tzinfo=PT))
    assert jobs(session_factory)[0].run_at == datetime(2027, 1, 8, 16, tzinfo=PT)


def test_a_worker_that_was_down_on_friday_posts_on_monday_about_friday(session_factory, job):
    chat, run = job
    ensure_results_schedule(session_factory, ON, TUESDAY)
    run(FRIDAY + timedelta(days=1))
    assert chat.alerts == []
    run(datetime(2027, 2, 8, 16, tzinfo=PT))
    assert len(chat.alerts) == 1 and "to Feb 5" in chat.alerts[0]


def test_turning_it_off_stops_a_report_already_scheduled(session_factory, job):
    chat, run = job
    ensure_results_schedule(session_factory, ON, TUESDAY)
    run(FRIDAY, OFF)
    assert chat.alerts == [] and [j.status for j in jobs(session_factory)] == ["done"]


def test_a_slack_error_is_retried_and_still_posts_once(session_factory, job, monkeypatch):
    chat, run = job
    ensure_results_schedule(session_factory, ON, TUESDAY)
    real = chat.post_alert
    monkeypatch.setattr(chat, "post_alert", lambda t: (_ for _ in ()).throw(RuntimeError("slack is down")))
    run(FRIDAY)
    monkeypatch.setattr(chat, "post_alert", real)
    run(FRIDAY + timedelta(minutes=2))
    assert len(chat.alerts) == 1


def test_the_worker_runs_it(session_factory):
    from bdr import worker

    s = Settings(_env_file=None, anthropic_api_key="test-placeholder", weekly_report="on")
    assert "weekly_report" in worker.build_handlers(session_factory, s, now=TUESDAY)
    assert len(jobs(session_factory)) == 1
