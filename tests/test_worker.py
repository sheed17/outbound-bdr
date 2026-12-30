from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bdr import worker
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Contact, Job
from bdr.states import State

PT = ZoneInfo("America/Los_Angeles")
NOW = datetime(2027, 2, 9, 10, tzinfo=PT).astimezone(UTC)
S = Settings(_env_file=None)


def _jobs(session_factory, kind):
    with session_factory() as s:
        return list(s.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)))


def test_worker_runs_the_real_workflow_on_fakes(session_factory):
    handlers = worker.build_handlers(session_factory, S, now=NOW)
    assert {"draft", "send", "classify", "follow_up", "nightly_check", "alert"} <= set(handlers)


def test_nightly_check_is_scheduled_once(session_factory):
    worker.build_handlers(session_factory, S, now=NOW)
    worker.build_handlers(session_factory, S, now=NOW)
    (job,) = [j for j in _jobs(session_factory, "nightly_check") if j.status == "pending"]
    assert job.run_at == datetime(2027, 2, 10, 2, tzinfo=PT).astimezone(UTC)


def test_nightly_check_alerts_and_schedules_the_next_night(session_factory, db):
    from bdr.models import Company

    co = Company(name="Stuck", domain="stuck.test")
    db.add(co)
    db.flush()
    db.add(Contact(company_id=co.id, first_name="Pat", email="pat@stuck.test", state=State.WAITING, step=1))
    db.commit()
    handlers = worker.build_handlers(session_factory, S, now=NOW)
    night = datetime(2027, 2, 10, 2, 1, tzinfo=PT).astimezone(UTC)
    run_due_jobs(session_factory, handlers, night)
    nightly = _jobs(session_factory, "nightly_check")
    assert [j.status for j in nightly] == ["done", "pending"]
    assert nightly[1].run_at == datetime(2027, 2, 11, 2, tzinfo=PT).astimezone(UTC)
    alerts = [j for j in _jobs(session_factory, "alert")]
    assert alerts and "no next step" in alerts[0].payload["text"]
    run_due_jobs(session_factory, handlers, night + timedelta(minutes=1))
    assert all(j.status == "done" for j in _jobs(session_factory, "alert"))


def test_worker_refuses_live_mode_until_real_adapters_exist(session_factory):
    with pytest.raises(RuntimeError):
        worker.build_handlers(session_factory, Settings(_env_file=None, mode="live", company="acme"), now=NOW)
