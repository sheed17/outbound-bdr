"""When one door is shut, try the next (plan 3, Task 7). Decides from the database what happens next at a
company already in motion. It never goes past an opt-out or a no, and never has over three people at once."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from bdr.clock import PT, add_business_days, is_business_day
from bdr.company import CompanyProfile
from bdr.config import Settings
from bdr.models import CallTask, Company, Contact, Message
from bdr.outbound.day import (
    ROLE_RANK,
    clears_bar,
    inbox_room,
    launch,
    paused,
    role_of,
    start_reason,
    trigger_live,
)
from bdr.outbound.intake import OPEN, find_company
from bdr.outbound.tables import Lead
from bdr.rules import recipient_problems
from bdr.states import SEQUENCE_STATES, State

MAX_PEOPLE = 3
EMAILS_BEFORE_NEXT = 2
QUIET_DAYS = 2  # business days after email 2 before someone else is tried
REST = timedelta(days=90)
LOOK_FOR_DAYS = 5  # business days we ask research for someone new before the company rests
STARTS = ("second_person", "next_role", "come_back")
TALKED = ("meeting", "question", "objection", "referral", "soft_no", "check_back")


@dataclass(frozen=True)
class Move:
    """kind: second_person, next_role, come_back (each starts `lead_id`), call_main_line, find_person
    (research should look for someone), rest, wait (someone is in motion or talking to us), or leave."""

    kind: str
    company_id: int
    why: str
    lead_id: int | None = None
    contact_id: int | None = None


def _next_lead(s: Session, co: Company, tried: list[Contact], today, settings, profile) -> Lead | None:
    """The best person not tried yet, in a role nobody there has been contacted in."""
    roles = {role_of(c.title) for c in tried}
    emails = {c.email.lower() for c in tried}
    good = []
    for lead in s.scalars(select(Lead).where(Lead.status.in_(OPEN)).order_by(Lead.id)):
        if role_of(lead.title) in roles or lead.email in emails:
            continue
        found = find_company(s, lead)
        if found is None or found.id != co.id:
            continue
        # The company already earned its start, so this person needs no reason of their own.
        gaps = set(clears_bar(lead, today, settings, profile).missing) - {"no_reason", "trigger_expired"}
        if gaps or recipient_problems(s, lead.email, settings):
            continue
        if s.scalar(select(exists().where(func.lower(Contact.email) == lead.email))):
            continue
        good.append(lead)
    return min(good, key=lambda x: (ROLE_RANK.get(role_of(x.title), 9), x.id), default=None)


def _last_email(s: Session, contact_id: int) -> datetime | None:
    return s.scalar(
        select(func.max(Message.sent_at)).where(
            Message.contact_id == contact_id, Message.direction == "out", Message.answers_message_id.is_(None)
        )
    )


def next_move(
    s: Session, company_id: int, now: datetime, settings: Settings, profile: CompanyProfile
) -> Move:
    co = s.get(Company, company_id)
    today = now.astimezone(PT).date()
    people = list(s.scalars(select(Contact).where(Contact.company_id == co.id).order_by(Contact.id)))

    def move(kind: str, why: str, **kw) -> Move:
        return Move(kind, co.id, why, **kw)

    if not people:
        return move("wait", "nobody started yet")
    if co.do_not_contact:
        return move("leave", "the company said no")
    if any(c.state is State.SUPPRESSED for c in people):
        return move("leave", "someone there opted out")
    if any(c.state is State.BOOKED for c in people):
        return move("leave", "a meeting is booked")
    if co.bdr:
        return move("leave", f"{co.bdr} has this account")
    ours = ("bounced", "wrong_person", "firm_no")  # any other stop was a person's decision
    if any(c.state is State.STOPPED and (c.state_reason or "") not in ours for c in people):
        return move("leave", "a person stopped this one")
    if any(c.state in (State.CONVERSING, State.HUMAN_HOLD) for c in people):
        return move("wait", "someone there is talking to us")
    if any(c.state is State.PAUSED for c in people):
        return move("wait", "someone there asked us to come back, or is away")

    firm_no = any(c.state_reason == "firm_no" and c.state is State.STOPPED for c in people)
    lead = _next_lead(s, co, people, today, settings, profile)
    last = max((x for c in people if (x := _last_email(s, c.id))), default=None)
    if co.rest_until and co.rest_until > today:
        fresh = (
            lead is not None
            and start_reason(lead, today) == "trigger"
            and trigger_live(lead, today)
            and lead.trigger_date is not None
            and (last is None or lead.trigger_date > last.astimezone(PT).date())
        )
        if fresh and not firm_no:
            return move("come_back", "something new happened there", lead_id=lead.id)
        return move("wait", f"resting until {co.rest_until}")
    if co.rest_until and last and last.astimezone(PT).date() < co.rest_until:
        if lead is not None:
            return move("come_back", "the rest is over", lead_id=lead.id)
        return move("find_person", "the rest is over, and I need someone new to write to")

    active = [c for c in people if c.state in SEQUENCE_STATES]
    bounced = [c for c in people if c.state is State.STOPPED and c.state_reason == "bounced"]
    for c in bounced:
        called = s.scalar(select(exists().where(CallTask.contact_id == c.id, CallTask.reason == "main_line")))
        if c.role == "main" and c.phone and not c.do_not_call and not called:
            return move("call_main_line", f"{c.first_name}'s email bounced", contact_id=c.id)
    if active:
        if len(active) >= MAX_PEOPLE:
            return move("wait", "three people are already in motion")
        for c in active:
            sent = _last_email(s, c.id)
            if c.step < EMAILS_BEFORE_NEXT or sent is None:
                return move("wait", f"{c.first_name} is still early in the emails")
            if add_business_days(sent, QUIET_DAYS, settings).astimezone(PT).date() > today:
                return move("wait", f"giving {c.first_name} time to answer")
    if any(_talked(s, c) for c in people):
        if active:
            return move("wait", "we already had a conversation there")
        return move("rest", "we talked and it went quiet")
    quiet = next((c for c in active), None)
    if quiet:
        why = f"{quiet.first_name} hasn't answered {quiet.step} emails"
        if lead is not None:
            return move("second_person", why, lead_id=lead.id)
        return move("find_person", why)
    if firm_no:
        return move("rest", "they said no")
    shut = people[-1]
    why = {
        "bounced": f"{shut.first_name}'s email bounced",
        "wrong_person": f"{shut.first_name} isn't the right person",
    }.get(shut.state_reason or "", f"{shut.first_name} never answered")
    if lead is not None:
        return move("next_role", why, lead_id=lead.id)
    closed_at = s.scalar(select(func.max(Message.created_at)).where(Message.contact_id == shut.id))
    if (
        shut.state is State.STOPPED
        and closed_at
        and add_business_days(closed_at, LOOK_FOR_DAYS, settings) > now
    ):
        return move("find_person", why)
    return move("rest", "everyone I could reach has been tried")


def _talked(s: Session, c: Contact) -> bool:
    return bool(
        s.scalar(
            select(
                exists().where(
                    Message.contact_id == c.id, Message.direction == "in", Message.category.in_(TALKED)
                )
            )
        )
    )


def run_next_moves(wf, today: date) -> list[dict]:
    """Does each company's next move, before any new company gets a place. Returns what was done, in words
    for the brief. Follow-ups already promised keep their inbox room."""
    settings, profile = wf.settings, wf.company
    if not is_business_day(today, settings):
        return []
    with wf.sf() as s:
        room = 0 if paused(s) else inbox_room(s, today, settings, profile)
        ids = list(s.scalars(select(Contact.company_id).distinct().order_by(Contact.company_id)))
    done = []
    for company_id in ids:
        with wf.sf() as s:
            m = next_move(s, company_id, wf.now(), settings, profile)
            who = s.get(Lead, m.lead_id) if m.lead_id else None
        if m.kind in STARTS:
            if room is not None and room <= 0:
                continue  # tomorrow
            if not launch(wf, m.lead_id, today, m.why):
                continue
            room = None if room is None else room - 1
        elif m.kind == "call_main_line":
            with wf.sf.begin() as s:
                c = wf._lock(s, m.contact_id)
                task = wf._call_task(s, c, "main_line", wf.now(), card=False)
                if task is None:
                    continue
                name = s.get(Company, company_id).name
                task.reason = "main_line"
                task.brief = f"main line: call {name}'s front desk and ask who handles office coffee"
        elif m.kind == "rest":
            with wf.sf.begin() as s:
                s.get(Company, company_id, with_for_update=True).rest_until = today + REST
        elif m.kind != "find_person":
            continue
        with wf.sf() as s:
            company_name = s.get(Company, company_id).name
        done.append(
            {
                "kind": m.kind,
                "company": company_name,
                "why": m.why,
                "person": who.first_name if who else None,
                "title": who.title if who else None,
            }
        )
    return done
