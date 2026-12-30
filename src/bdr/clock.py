"""Business time. Computed in Pacific time, returned in UTC. Quiet days come from the company profile."""

from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from bdr.company import CompanyProfile, load_company
from bdr.config import Settings, get_settings

PT = ZoneInfo("America/Los_Angeles")
WINDOW_START, WINDOW_END = time(9), time(17)
FOLLOW_UP_BUSINESS_DAYS = 3
DEMO_WAIT = timedelta(seconds=60)


@lru_cache
def _company(slug: str) -> CompanyProfile:
    return load_company(slug)


def is_business_day(day: date, settings: Settings) -> bool:
    return day.weekday() < 5 and day not in _company(settings.company).quiet_dates


def add_business_days(now: datetime, n: int, settings: Settings) -> datetime:
    """Same Pacific wall-clock time, n business days later."""
    local = now.astimezone(PT)
    day = local.date()
    while n > 0:
        day += timedelta(days=1)
        if is_business_day(day, settings):
            n -= 1
    return datetime.combine(day, local.time(), PT).astimezone(UTC)


def in_send_window(now: datetime, settings: Settings) -> bool:
    if settings.demo_mode:
        return True
    local = now.astimezone(PT)
    return is_business_day(local.date(), settings) and WINDOW_START <= local.time() < WINDOW_END


def add_working_hours(now: datetime, hours: float, settings: Settings) -> datetime:
    """Counts only 9:00 to 17:00 Pacific on business days. Demo mode counts clock hours."""
    if settings.demo_mode:
        return (now + timedelta(hours=hours)).astimezone(UTC)
    remaining = timedelta(hours=hours)
    local = now.astimezone(PT)
    while True:
        day = local.date()
        if not is_business_day(day, settings) or local.time() >= WINDOW_END:
            day += timedelta(days=1)
            while not is_business_day(day, settings):
                day += timedelta(days=1)
            local = datetime.combine(day, WINDOW_START, PT)
            continue
        if local.time() < WINDOW_START:
            local = datetime.combine(day, WINDOW_START, PT)
        left_today = datetime.combine(day, WINDOW_END, PT) - local
        if remaining <= left_today:
            return (local + remaining).astimezone(UTC)
        remaining -= left_today
        local = datetime.combine(day, WINDOW_END, PT)


def follow_up_at(now: datetime, settings: Settings) -> datetime:
    if settings.demo_mode:
        return (now + DEMO_WAIT).astimezone(UTC)
    return add_business_days(now, FOLLOW_UP_BUSINESS_DAYS, settings)


def next_send_slot(now: datetime, settings: Settings) -> datetime:
    if in_send_window(now, settings):
        return now.astimezone(UTC)
    local = now.astimezone(PT)
    day = local.date()
    if local.time() >= WINDOW_START or not is_business_day(day, settings):
        day += timedelta(days=1)
        while not is_business_day(day, settings):
            day += timedelta(days=1)
    return datetime.combine(day, WINDOW_START, PT).astimezone(UTC)


def offer_slots(now: datetime, settings: Settings | None = None) -> tuple[datetime, datetime]:
    """Two meeting times: 10:00 PT on the 2nd business day and 14:00 PT on the 3rd."""
    settings = settings or get_settings()
    second, third = (add_business_days(now, n, settings).astimezone(PT).date() for n in (2, 3))
    return (
        datetime.combine(second, time(10), PT).astimezone(UTC),
        datetime.combine(third, time(14), PT).astimezone(UTC),
    )
