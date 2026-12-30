"""Booking rules with no side effects: which times can be booked, which two to offer, who gets credit,
and the call-prep note that goes on the deal."""

from datetime import UTC, datetime, time, timedelta

from bdr.adapters.calendar import is_free
from bdr.adapters.crm import Credit
from bdr.agents.writer import format_slot
from bdr.clock import PT, add_business_days, is_business_day
from bdr.config import Settings

DAY_STARTS, DAY_ENDS = time(9), time(17)  # Pacific; a meeting must fit inside
SOONEST = timedelta(hours=3)  # time for the account executive to see it and prepare
LATEST_DAYS = 30  # further out than this, a person agrees the date
OFFER_TIMES = (time(10), time(14))
OFFER_FROM_DAY, OFFER_TO_DAY = 2, 10  # business days from now


def bookable(when: datetime | None, now: datetime, settings: Settings, minutes: int) -> bool:
    """A time ALF may book by itself: a business day, inside working hours, not too soon or too far."""
    if when is None:
        return False
    local = when.astimezone(PT)
    ends = (local + timedelta(minutes=minutes)).time()
    return (
        is_business_day(local.date(), settings)
        and DAY_STARTS <= local.time()
        and ends <= DAY_ENDS
        and local.date() == (local + timedelta(minutes=minutes)).date()
        and now + SOONEST <= when <= now + timedelta(days=LATEST_DAYS)
    )


def search_window(now: datetime, settings: Settings, proposed: datetime | None) -> tuple[datetime, datetime]:
    end = add_business_days(now, OFFER_TO_DAY + 1, settings)
    if proposed is not None:
        end = max(end, proposed + timedelta(days=1))
    return now, end


def free_offer(
    now: datetime, busy: list[tuple[datetime, datetime]] | None, settings: Settings, minutes: int
) -> tuple[datetime, datetime] | None:
    """Two free times on different days, 10:00 and 14:00 PT first. None if the calendar is too full.
    `busy=None` means the calendar could not be read: the usual two times, unchecked."""
    candidates = []
    for n in range(OFFER_FROM_DAY, OFFER_TO_DAY + 1):
        day = add_business_days(now, n, settings).astimezone(PT).date()
        for t in OFFER_TIMES if n % 2 == 0 else reversed(OFFER_TIMES):
            candidates.append(datetime.combine(day, t, PT).astimezone(UTC))
    if busy is None:
        return candidates[0], candidates[2]
    picked: list[datetime] = []
    for c in candidates:
        if is_free(busy, c, minutes) and all(
            c.astimezone(PT).date() != p.astimezone(PT).date() for p in picked
        ):
            picked.append(c)
            if len(picked) == 2:
                return picked[0], picked[1]
    return None


def credit_for(company_row, bdrs, deals_so_far: int, trigger: str) -> Credit:
    """The BDR who already has the account; if nobody does, the next one in turn (locked 2026-12-30)."""
    if not bdrs:
        raise RuntimeError("No BDR is listed under `bdrs` in the company file; a deal needs a person.")
    owner = next((b for b in bdrs if b.value == company_row.bdr), None)
    owner = owner or bdrs[deals_so_far % len(bdrs)]
    return Credit(bdr=owner.value, bdr_owner_id=owner.owner_id, alf_sourced=True, trigger=trigger)


def call_prep_note(
    *, contact, company_row, starts_at: datetime, how: str, trigger: str, platform: str, people: list[tuple]
) -> str:
    """The note on the deal for the account executive (Henry's layout). `people` is everyone emailed at the
    company: (name, title, email, state, what they last said)."""
    name = " ".join(x for x in (contact.first_name, contact.last_name) if x)
    lines = [
        f"Booked: {format_slot(starts_at)}, {platform or 'meeting'}. {how}",
        f"Attending: {name}{f', {contact.title}' if contact.title else ''} ({contact.email})",
        f"Phone for a no-show: {contact.phone or 'none on file'}",
        f"Company: {company_row.name}{f', {company_row.city}' if company_row.city else ''}"
        f"{f' ({company_row.domain})' if company_row.domain else ''}",
        f"Why now: {trigger or 'no trigger on file'}",
        "Everyone contacted:",
    ]
    for who, title, email, state, said in people:
        lines.append(f"- {who}{f', {title}' if title else ''} ({email}), {state}: {said or 'no reply'}")
    lines += [
        "Who decides: unknown, ask on the call",
        "Current coffee setup: unknown, ask on the call",
        "Open questions: what they use today, how many people are in the office, timing",
    ]
    return "\n".join(lines)
