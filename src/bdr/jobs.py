"""A Postgres job table: timers, retries and leases. Handlers take the job payload."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from bdr.models import Job

log = logging.getLogger(__name__)

LEASE = timedelta(minutes=5)
BACKOFF = [timedelta(minutes=m) for m in (1, 5, 25, 125)]
MAX_ATTEMPTS = 5
OUTAGE_RETRY = timedelta(minutes=30)
OUTAGE_LIMIT = timedelta(days=3)

Handler = Callable[[dict[str, Any]], None]


class ServiceDown(Exception):
    """An outside service is unavailable. Retried every 30 minutes for 3 days without using a retry."""


class Reschedule(Exception):
    """Not now, and not a failure: run again at `run_at`. Used for temporary send blockers."""

    def __init__(self, run_at: datetime, reason: str = ""):
        super().__init__(reason)
        self.run_at = run_at


def enqueue(
    session: Session,
    kind: str,
    payload: dict[str, Any],
    run_at: datetime | None = None,
    dedupe_key: str | None = None,
) -> bool:
    """Adds a job in the caller's transaction. False if a job with this dedupe_key already exists."""
    stmt = (
        insert(Job)
        .values(
            kind=kind,
            payload=payload,
            run_at=run_at or datetime.now(UTC),
            status="pending",
            attempts=0,
            dedupe_key=dedupe_key,
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
        .returning(Job.id)
    )
    return session.execute(stmt).scalar() is not None


def claim_job(session: Session, kinds: list[str], now: datetime) -> Job | None:
    """Takes one due job, or one whose worker died, and leases it. Caller commits."""
    job = session.scalars(
        select(Job)
        .where(
            Job.kind.in_(kinds),
            or_(
                (Job.status == "pending") & (Job.run_at <= now),
                (Job.status == "running") & (Job.locked_until < now),
            ),
        )
        .order_by(Job.run_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if job:
        job.status, job.locked_until = "running", now + LEASE
        session.flush()
    return job


def _finish(session: Session, job: Job, now: datetime, error: Exception | None) -> None:
    job.locked_until = None
    if not isinstance(error, ServiceDown):
        job.down_since = None
    elif job.down_since is None:
        job.down_since = now
    if error is None:
        job.status = "done"
    elif isinstance(error, Reschedule):
        job.status, job.run_at = "pending", error.run_at
    elif isinstance(error, ServiceDown) and now - job.down_since < OUTAGE_LIMIT:
        job.status, job.run_at, job.last_error = "pending", now + OUTAGE_RETRY, repr(error)
    else:
        job.attempts += 1
        job.last_error = repr(error)[:2000]
        if job.attempts < MAX_ATTEMPTS and not isinstance(error, ServiceDown):
            job.status, job.run_at = "pending", now + BACKOFF[job.attempts - 1]
        else:
            job.status = "failed"
            if job.kind != "alert":
                enqueue(
                    session,
                    "alert",
                    {"text": f"Job {job.id} ({job.kind}) failed and needs a person: {job.last_error}"},
                    run_at=now,
                    dedupe_key=f"parked:{job.id}",
                )
            log.error("job %s (%s) parked", job.id, job.kind)


def run_due_jobs(
    session_factory: sessionmaker[Session],
    handlers: dict[str, Handler],
    now: datetime,
    stop: Callable[[], bool] = lambda: False,
) -> int:
    """Runs due jobs one at a time until none are due or `stop()` is true. Returns how many ran."""
    ran = 0
    kinds = list(handlers)
    while not stop():
        with session_factory() as s:
            job = claim_job(s, kinds, now)
            if job is None:
                return ran
            s.commit()
            job_id, kind, payload = job.id, job.kind, dict(job.payload)
        error: Exception | None = None
        try:
            handlers[kind](payload)
        except Exception as e:  # every failure is recorded on the job, never lost
            error = e
        with session_factory() as s:
            job = s.get(Job, job_id, with_for_update=True)
            _finish(s, job, now, error)
            s.commit()
        ran += 1
    return ran
