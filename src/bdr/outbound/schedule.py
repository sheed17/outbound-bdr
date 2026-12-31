"""The day's two jobs: 8:00 Pacific runs the day and posts the brief, 17:00 posts the recap. Business days
only. Each day's jobs and messages have their own key, so a restart or retry never repeats one."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from bdr.clock import PT, is_business_day
from bdr.config import Settings
from bdr.jobs import Handler, enqueue
from bdr.outbound.brief import evening_recap, morning_brief
from bdr.outbound.day import close_day, run_outbound_day

RUN_AT, RECAP_AT = time(8), time(17)
TIMES = {"outbound_day": RUN_AT, "outbound_recap": RECAP_AT}


def _schedule(wf, kind: str, first: date, now: datetime) -> None:
    day = first
    while not is_business_day(day, wf.settings):
        day += timedelta(days=1)
    at = datetime.combine(day, TIMES[kind], PT).astimezone(UTC)
    with wf.sf.begin() as s:
        enqueue(s, kind, {"day": day.isoformat()}, run_at=max(at, now), dedupe_key=f"{kind}:{day}")


def ensure_outbound_schedule(wf, settings: Settings, now: datetime | None = None) -> None:
    """At startup: today's run if the workday isn't over (at once when it's past 8:00), else the next one."""
    if settings.outbound_day != "on":
        return
    now = now or wf.now()
    local = now.astimezone(PT)
    first = local.date() + timedelta(days=1 if local.time() >= RECAP_AT else 0)
    for kind in TIMES:
        _schedule(wf, kind, first, now)


def outbound_handlers(wf, settings: Settings) -> dict[str, Handler]:
    """No handlers when OUTBOUND_DAY is off, so its jobs just wait."""
    if settings.outbound_day != "on":
        return {}

    def todays(p: dict, kind: str) -> date | None:
        """Tomorrow's job first, so a failing run never stops the next one. An older day's job is stale."""
        now = wf.now()
        today = now.astimezone(PT).date()
        day = date.fromisoformat(p["day"])
        _schedule(wf, kind, (day if day == today else today - timedelta(days=1)) + timedelta(days=1), now)
        return day if day == today else None

    def post(day: date, kind: str, words: Callable) -> None:
        with wf.sf.begin() as s:
            text = words(s, wf.now(), settings, wf.company)
            enqueue(s, "alert", {"text": text}, run_at=wf.now(), dedupe_key=f"{kind}_post:{day}")

    def morning(p: dict) -> None:
        day = todays(p, "outbound_day")
        if day and wf.now().astimezone(PT).time() < RECAP_AT:
            run_outbound_day(wf, day)
            post(day, "outbound_day", morning_brief)

    def evening(p: dict) -> None:
        if day := todays(p, "outbound_recap"):
            close_day(wf, day)
            post(day, "outbound_recap", evening_recap)

    return {"outbound_day": morning, "outbound_recap": evening}
