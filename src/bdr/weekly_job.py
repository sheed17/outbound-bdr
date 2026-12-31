"""The weekly report in Slack: Fridays at 16:00 Pacific, once, when WEEKLY_REPORT=on. A Friday that is a
quiet day is skipped."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.adapters.chat import Chat
from bdr.clock import PT, add_business_days, is_business_day
from bdr.config import Settings
from bdr.jobs import Handler, Reschedule, enqueue
from bdr.metrics import weekly_report
from bdr.models import ExternalRef

KIND = "weekly_report"
FRIDAY, POST_AT = 4, time(16)


def _next_post(now: datetime, settings: Settings) -> datetime:
    """The next working Friday at 16:00 Pacific, strictly after now."""
    day = now.astimezone(PT).date()
    while True:
        at = datetime.combine(day, POST_AT, PT)
        if day.weekday() == FRIDAY and at > now and is_business_day(day, settings):
            return at.astimezone(UTC)
        day += timedelta(days=1)


def ensure_results_schedule(
    session_factory: sessionmaker[Session], settings: Settings, now: datetime | None = None
) -> None:
    """Schedules the next report once. Safe to call at every start."""
    if settings.weekly_report != "on":
        return
    at = _next_post(now or datetime.now(UTC), settings)
    day = at.astimezone(PT).date().isoformat()
    with session_factory.begin() as s:
        enqueue(s, KIND, {"friday": day}, run_at=at, dedupe_key=f"{KIND}:{day}")


def results_handlers(
    session_factory: sessionmaker[Session],
    chat: Chat,
    settings: Settings,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Handler]:
    def post(p: dict) -> None:
        if settings.weekly_report != "on":  # turned off after this one was scheduled
            return
        now = clock() if clock else datetime.now(UTC)
        ensure_results_schedule(session_factory, settings, now)  # first: a failed post never ends the series
        if not is_business_day(now.astimezone(PT).date(), settings):  # the worker was down on Friday
            raise Reschedule(add_business_days(now, 1, settings), "not a business day")
        friday = datetime.combine(date.fromisoformat(p["friday"]), POST_AT, PT).astimezone(UTC)
        key = f"{KIND}:{p['friday']}"
        with session_factory.begin() as s:
            if s.scalar(select(exists().where(ExternalRef.key == key))):
                return
            text = weekly_report(s, friday, settings)
            s.add(ExternalRef(key=key, external_id="posted", created_at=now))  # before posting: never twice
        try:
            chat.post_alert(text)
        except Exception:
            with session_factory.begin() as s:
                s.execute(delete(ExternalRef).where(ExternalRef.key == key))
            raise

    return {KIND: post}
