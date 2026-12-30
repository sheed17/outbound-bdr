from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from bdr.jobs import ServiceDown, claim_job, enqueue, run_due_jobs
from bdr.models import Job

NOW = datetime(2027, 2, 9, 19, tzinfo=UTC)


def _jobs(db):
    db.expire_all()
    return db.scalars(select(Job).order_by(Job.id)).all()


def test_dedupe_key_enqueues_once(db):
    assert enqueue(db, "send", {"m": 1}, dedupe_key="send:1") is True
    assert enqueue(db, "send", {"m": 1}, dedupe_key="send:1") is False
    db.commit()
    assert len(_jobs(db)) == 1


def test_job_runs_once_and_is_done(db, session_factory):
    seen = []
    enqueue(db, "send", {"m": 1}, run_at=NOW)
    db.commit()
    assert run_due_jobs(session_factory, {"send": seen.append}, NOW) == 1
    assert run_due_jobs(session_factory, {"send": seen.append}, NOW) == 0
    assert seen == [{"m": 1}] and _jobs(db)[0].status == "done"


def test_future_job_waits(db, session_factory):
    enqueue(db, "send", {}, run_at=NOW + timedelta(minutes=1))
    db.commit()
    assert run_due_jobs(session_factory, {"send": lambda p: None}, NOW) == 0


def test_failed_job_retries_then_parks(db, session_factory):
    def boom(payload):
        raise RuntimeError("nope")

    enqueue(db, "send", {}, run_at=NOW)
    db.commit()
    t, waits = NOW, []
    for _ in range(5):
        run_due_jobs(session_factory, {"send": boom}, t)
        job = _jobs(db)[0]
        waits.append(job.run_at - t)
        t = job.run_at
    job = _jobs(db)[0]
    assert job.status == "failed" and job.attempts == 5 and "nope" in job.last_error
    assert waits[:4] == [timedelta(minutes=m) for m in (1, 5, 25, 125)]


def test_parked_job_alerts_once(db, session_factory):
    def boom(payload):
        raise RuntimeError("nope")

    enqueue(db, "send", {}, run_at=NOW)
    db.commit()
    for i in range(8):
        run_due_jobs(session_factory, {"send": boom}, NOW + timedelta(days=i))
    alerts = [j for j in _jobs(db) if j.kind == "alert"]
    assert len(alerts) == 1 and "send" in alerts[0].payload["text"]


def test_two_workers_never_take_the_same_job(db, session_factory):
    enqueue(db, "send", {"n": 1}, run_at=NOW)
    enqueue(db, "send", {"n": 2}, run_at=NOW)
    db.commit()
    a, b = session_factory(), session_factory()
    try:
        ja = claim_job(a, ["send"], NOW)  # A holds its row lock, uncommitted
        jb = claim_job(b, ["send"], NOW)
        assert ja and jb and ja.id != jb.id
        assert claim_job(session_factory(), ["send"], NOW) is None
    finally:
        a.rollback(), b.rollback()


def test_expired_lease_is_reclaimed(db, session_factory):
    enqueue(db, "send", {}, run_at=NOW)
    db.commit()
    s = session_factory()
    assert claim_job(s, ["send"], NOW)
    s.commit()  # the worker took it, then died
    assert claim_job(session_factory(), ["send"], NOW + timedelta(minutes=1)) is None
    seen = []
    assert run_due_jobs(session_factory, {"send": seen.append}, NOW + timedelta(minutes=10)) == 1
    assert seen and _jobs(db)[0].status == "done"


def test_four_hour_outage_does_not_park_job(db, session_factory):
    calls = []

    def flaky(payload):
        calls.append(1)
        if len(calls) <= 8:
            raise ServiceDown("smartlead 503")

    enqueue(db, "send", {}, run_at=NOW)
    db.commit()
    t = NOW
    for _ in range(9):
        run_due_jobs(session_factory, {"send": flaky}, t)
        job = _jobs(db)[0]
        if job.status == "pending":
            assert job.run_at - t == timedelta(minutes=30)
            t = job.run_at
    job = _jobs(db)[0]
    assert job.status == "done" and job.attempts == 0 and len(calls) == 9


def test_outage_longer_than_three_days_parks(db, session_factory):
    def down(payload):
        raise ServiceDown("still down")

    enqueue(db, "send", {}, run_at=NOW)
    db.commit()
    run_due_jobs(session_factory, {"send": down}, NOW)
    run_due_jobs(session_factory, {"send": down}, NOW + timedelta(days=3, minutes=1))
    assert _jobs(db)[0].status == "failed"


def test_unknown_job_kinds_are_left_alone(db, session_factory):
    enqueue(db, "mystery", {}, run_at=NOW)
    db.commit()
    assert run_due_jobs(session_factory, {"send": lambda p: None}, NOW) == 0
    assert _jobs(db)[0].status == "pending"


def test_stop_finishes_current_job_and_takes_no_more(db, session_factory):
    enqueue(db, "send", {"n": 1}, run_at=NOW)
    enqueue(db, "send", {"n": 2}, run_at=NOW)
    db.commit()
    stopping = []
    ran = run_due_jobs(session_factory, {"send": stopping.append}, NOW, stop=lambda: bool(stopping))
    assert ran == 1 and [j.status for j in _jobs(db)] == ["done", "pending"]
