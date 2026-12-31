import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_outbound_day import AUTO, add, lead
from test_workflow import PT, Harness

from bdr import worker
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Job
from bdr.outbound.brief import evening_recap, morning_brief
from bdr.outbound.demo_day import DemoDay, scratch_factory
from bdr.outbound.schedule import ensure_outbound_schedule, outbound_handlers


@pytest.fixture
def h(session_factory):
    h = Harness(session_factory, autonomy=AUTO, outbound_day="on")
    at(h, 9, 7)
    return h


def at(h, day, hour, month=2):
    h.clock.now = datetime(2027, month, day, hour, tzinfo=PT).astimezone(UTC)


def go(h):
    handlers = {**h.wf.handlers(), **outbound_handlers(h.wf, h.settings)}
    for _ in range(20):
        if not run_due_jobs(h.sf, handlers, h.clock.now) + h.deliver():
            return


def ensure(h):
    ensure_outbound_schedule(h.wf, h.settings, h.clock.now)


def jobs(h, kind, status="pending"):
    with h.sf() as s:
        return list(s.scalars(select(Job).where(Job.kind == kind, Job.status == status).order_by(Job.id)))


def briefs(h):
    return [a for a in h.chat.alerts if "Nothing needed" in a or "One thing" in a]


def recaps(h):
    return [a for a in h.chat.alerts if "Today:" in a]


def test_the_day_runs_itself_and_says_so_once(h):
    ensure(h)
    ensure(h)  # a restart
    assert jobs(h, "outbound_day")[0].run_at == datetime(2027, 2, 9, 8, tzinfo=PT)
    add(h, lead())
    at(h, 9, 8)
    go(h)
    at(h, 9, 9)
    ensure(h)
    go(h)
    assert len(briefs(h)) == 1 and "Northlake (new office)" in briefs(h)[0]
    assert len(h.mailer.sends) == 1
    at(h, 9, 17)
    go(h)
    assert len(recaps(h)) == 1 and "1 company started, 1 email sent" in recaps(h)[0]
    assert [j.payload["day"] for j in jobs(h, "outbound_day")] == ["2027-02-10"]


def test_a_failed_run_is_retried_without_repeating_anything(h, monkeypatch):
    from bdr.outbound import schedule

    real, tries = schedule.run_outbound_day, []

    def dies_after_starting(wf, day):
        real(wf, day)
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("the worker died")

    monkeypatch.setattr(schedule, "run_outbound_day", dies_after_starting)
    ensure(h)
    add(h, lead())
    at(h, 9, 8)
    go(h)
    at(h, 9, 9)
    go(h)
    assert len(tries) == 2 and len(h.mailer.sends) == 1 and len(briefs(h)) == 1


def test_weekends_and_quiet_days_are_skipped(h):
    at(h, 12, 18)  # Friday evening; Monday the 15th is a quiet day
    ensure(h)
    assert [j.payload["day"] for j in jobs(h, "outbound_day")] == ["2027-02-16"]


def test_a_worker_that_was_down_for_days_does_not_replay_them(h):
    ensure(h)
    at(h, 11, 10)
    go(h)
    assert len(briefs(h)) == 1 and recaps(h) == []  # today's run happens late; Tuesday's never does
    assert [j.payload["day"] for j in jobs(h, "outbound_day")] == ["2027-02-12"]


def test_turned_on_mid_morning_it_starts_at_once(h):
    at(h, 9, 11)
    ensure(h)
    go(h)
    assert len(briefs(h)) == 1


def test_it_is_off_by_default(session_factory):
    off = Settings(_env_file=None, anthropic_api_key="test-placeholder")
    handlers = worker.build_handlers(session_factory, off, now=datetime(2027, 2, 9, 7, tzinfo=PT))
    assert off.outbound_day == "off" and "outbound_day" not in handlers
    with session_factory() as s:
        assert not s.scalars(select(Job).where(Job.kind == "outbound_day")).all()


def test_the_worker_runs_it_when_it_is_on(session_factory):
    on = Settings(_env_file=None, anthropic_api_key="test-placeholder", outbound_day="on")
    handlers = worker.build_handlers(session_factory, on, now=datetime(2027, 2, 9, 7, tzinfo=PT))
    assert {"outbound_day", "outbound_recap"} <= set(handlers)


def test_on_approve_the_brief_asks_for_one_thing(session_factory):
    h = Harness(session_factory, outbound_day="on")
    at(h, 9, 8)
    ensure(h)
    add(h, lead())
    go(h)
    (brief,) = briefs(h)
    assert brief.splitlines()[-1].startswith("One thing for you") and h.mailer.sends == []
    at(h, 9, 17)
    go(h)
    assert recaps(h)[0].splitlines()[-1].startswith("One thing for you: can I send my email to Dana")


def test_a_day_off_says_so(h):
    with h.sf() as s:
        text = morning_brief(s, datetime(2027, 2, 15, 8, tzinfo=PT), h.settings, h.wf.company)
        assert "day off" in text
        quiet = evening_recap(s, h.clock.now, h.settings, h.wf.company)
    assert "0 companies started, 0 emails sent" in quiet


def test_two_simulated_weeks_end_in_the_right_places(session_factory):
    said = []
    demo = DemoDay(session_factory, said.append)
    assert demo.run(), "\n".join(demo.problems)
    assert said[-1].startswith("All good")


def test_demo_day_notices_when_something_ends_in_the_wrong_place(session_factory, monkeypatch):
    from bdr.outbound import demo_day

    monkeypatch.setitem(demo_day.EXPECTED, "Dana", None)
    assert not DemoDay(session_factory, lambda _: None).run()


def test_demo_day_refuses_a_database_on_another_machine():
    with pytest.raises(SystemExit, match="local"):
        scratch_factory("postgresql+psycopg://u:p@db.example.com/bdr")
    assert os.environ["DATABASE_URL"]
