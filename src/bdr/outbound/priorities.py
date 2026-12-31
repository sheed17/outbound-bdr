"""Who a person should call first, why, and what to say (plan 5, Task 4). Plain code: every point has a
reason next to it."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bdr.clock import PT
from bdr.models import CallTask, Company, Contact, Message, Trigger
from bdr.outbound.day import clears_bar, context, role_of, trigger_live
from bdr.outbound.intake import is_warm
from bdr.outbound.tables import Lead
from bdr.rules import recipient_problems
from bdr.states import State

WEIGHTS = {
    "waiting_reply": 100,
    "promised_today": 60,
    "in_conversation": 50,
    "comeback_due": 40,
    "office_opening": 30,
    "extra_signal": 15,
    "right_contact_direct": 10,
    "unanswered": -5,
}
MAX_EXTRA_SIGNALS = 3
SIGNAL_DAYS = 60
OFFICE_KINDS = ("new_office", "office_move", "move")
MAX_LEAD_CALLS = 5


@dataclass(frozen=True)
class Account:
    """The facts a score is made from."""

    waiting_reply: bool = False
    promised_on: date | None = None
    in_conversation: bool = False
    comeback_due: bool = False
    office_opening: bool = False
    signals: int = 0
    right_contact_direct: bool = False
    unanswered: int = 0


@dataclass(frozen=True)
class Score:
    points: int
    reasons: list[str]


@dataclass(frozen=True)
class Priority:
    name: str
    company: str
    title: str
    phone: str
    phone_type: str
    points: int
    reasons: list[str]
    say: str
    waiting: bool = False  # they wrote, or came to us: always ahead of everyone else
    contact_id: int | None = None
    lead_id: int | None = None
    email: str = field(default="", repr=False)


def score(account: Account, today: date) -> Score:
    points, reasons = 0, []

    def add(key: str, why: str, times: int = 1) -> None:
        nonlocal points
        points += WEIGHTS[key] * times
        reasons.append(why)

    if account.waiting_reply:
        add("waiting_reply", "they're waiting to hear from us")
    elif account.in_conversation:
        add("in_conversation", "we're in a conversation")
    if account.promised_on and account.promised_on <= today:
        add("promised_today", "they asked us to come back by today")
    if account.comeback_due:
        add("comeback_due", "it's time to try them again")
    if account.office_opening:
        add("office_opening", "they have a new office")
    if extra := min(max(account.signals - 1, 0), MAX_EXTRA_SIGNALS):
        add("extra_signal", f"{extra} more recent sign{'s' if extra > 1 else ''}", extra)
    if account.right_contact_direct:
        add("right_contact_direct", "right person, direct number")
    if account.unanswered:
        n = account.unanswered
        add("unanswered", f"{n} unanswered {'try' if n == 1 else 'tries'} so far", n)
    return Score(points, reasons or ["next on the list"])


def _account(s: Session, c: Contact, today: date) -> Account:
    msgs = list(s.scalars(select(Message).where(Message.contact_id == c.id).order_by(Message.id)))
    msgs = [m for m in msgs if m.status in ("sent", "received") and m.category != "auto_reply"]
    last_in = max((n for n, m in enumerate(msgs) if m.direction == "in"), default=-1)
    talking = c.state in (State.CONVERSING, State.HUMAN_HOLD)
    since = [m for m in msgs[last_in + 1 :] if m.answers_message_id is None]
    missed = s.scalar(
        select(func.count())
        .select_from(CallTask)
        .where(CallTask.contact_id == c.id, CallTask.outcome == "no_answer")
        .where(CallTask.created_at >= (msgs[last_in].created_at if last_in >= 0 else c.created_at))
    )
    triggers = list(s.scalars(select(Trigger).where(Trigger.company_id == c.company_id)))
    recent = [
        t
        for t in triggers
        if t.occurred_on
        and t.occurred_on >= today - timedelta(days=SIGNAL_DAYS)
        and (t.expires_on is None or t.expires_on >= today)
    ]
    comeback = s.scalar(select(Lead.id).where(Lead.contact_id == c.id, Lead.reason == "comeback"))
    away = last_in >= 0 and msgs[last_in].category == "out_of_office"  # back from leave is not a promise
    promised = c.state is State.PAUSED and c.resume_at and not away
    return Account(
        waiting_reply=talking and bool(msgs) and last_in == len(msgs) - 1,
        promised_on=c.resume_at.astimezone(PT).date() if promised else None,
        in_conversation=talking,
        comeback_due=bool(comeback),
        office_opening=any(t.kind in OFFICE_KINDS for t in recent),
        signals=len(recent),
        right_contact_direct=role_of(c.title) != "other" and c.phone_type == "direct",
        unanswered=len(since) + missed,
    )


def _say(s: Session, c: Contact, task: CallTask, a: Account, us: str) -> str:
    if task.reason == "main_line":
        return f"Ask the front desk who looks after office coffee. {c.first_name}'s email bounced."
    if a.waiting_reply:
        return "Thank them for writing back, answer what they asked, then offer two times."
    if a.in_conversation:
        return "Pick up from our last email and offer two times."
    if a.promised_on:
        return "They asked us to come back around now. Ask if this is a better time."
    trigger = s.scalars(
        select(Trigger).where(Trigger.company_id == c.company_id).order_by(Trigger.occurred_on.desc())
    ).first()
    if trigger is not None and trigger_fresh(trigger, a):
        return f"Open with this: {trigger.summary} Then ask how coffee works there today."
    return f"Say you're with {us}, mention our email, and ask how coffee works in the office today."


def trigger_fresh(trigger: Trigger, a: Account) -> bool:
    return a.signals > 0 and bool(trigger.summary)


def _lead_calls(s: Session, today: date, settings, profile) -> list[Priority]:
    """People ALF may not email: they came to us, or their size or address isn't confirmed."""
    out = []
    for lead in s.scalars(select(Lead).where(Lead.status.in_(("new", "held"))).order_by(Lead.id)):
        warm = is_warm(lead)
        missing = clears_bar(lead, today, settings, profile).missing
        if (lead.call_after and lead.call_after > today) or lead.calls >= MAX_LEAD_CALLS:
            continue
        if lead.email and "suppressed" in recipient_problems(s, lead.email, settings):
            continue
        co = s.get(Company, lead.company_id) if lead.company_id else None
        if co is None:
            from bdr.outbound.intake import find_company

            co = find_company(s, lead)
        if co is not None and (co.do_not_contact or (not warm and (co.bdr or _any_contact(s, co.id)))):
            continue
        if not warm:
            stoppers = {"research_only", "do_not_pitch", "too_large_for_outbound", "not_a_fit", "no_reason"}
            confirm = {"size_not_confirmed", "email_not_verified"} & set(missing)
            if not lead.phone or not confirm or stoppers & set(missing) or "trigger_expired" in missing:
                continue
        a = Account(
            waiting_reply=warm,
            comeback_due=lead.reason == "comeback",
            office_opening=lead.trigger_kind in OFFICE_KINDS and trigger_live(lead, today),
            signals=int(trigger_live(lead, today)),
            right_contact_direct=role_of(lead.title) != "other" and lead.phone_type == "direct",
            unanswered=lead.calls,
        )
        sc = score(a, today)
        reasons = list(sc.reasons)
        if warm:
            reasons[0] = "a teammate added them for a call" if lead.source == "hand" else "they came to us"
        if not warm and "email_not_verified" in missing:
            reasons.append("I can't confirm their email, so I won't write")
        if not warm and "size_not_confirmed" in missing:
            reasons.append("ask how many people are in the office")
        say = lead.note if lead.note else "Ask who looks after office coffee and how it works today."
        out.append(
            Priority(
                name=" ".join(x for x in (lead.first_name, lead.last_name) if x) or "the front desk",
                company=lead.company_name,
                title=lead.title or "",
                phone=lead.phone or "",
                phone_type=lead.phone_type or "",
                points=sc.points,
                reasons=reasons,
                say=say,
                waiting=warm,
                lead_id=lead.id,
                email=lead.email or "",
            )
        )
    return out


def _any_contact(s: Session, company_id: int) -> bool:
    return s.scalar(select(Contact.id).where(Contact.company_id == company_id).limit(1)) is not None


def morning_list(s: Session, now: datetime, capacity: int, settings=None, profile=None) -> list[Priority]:
    """The best calls right now, at most `capacity`. Replies come first. Opted-out, blocked and finished
    people never appear. It is read live, so a new sign during the day moves someone up."""
    settings, profile, today = context(settings, profile, now)
    out = _lead_calls(s, today, settings, profile)
    tasks = s.scalars(select(CallTask).where(CallTask.status == "open").order_by(CallTask.id))
    for task in tasks:
        c = s.get(Contact, task.contact_id)
        co = s.get(Company, c.company_id)
        finished = c.state in (State.SUPPRESSED, State.BOOKED) or (
            c.state is State.STOPPED and task.reason != "main_line"
        )
        if finished or co.do_not_contact or c.do_not_call or not c.phone:
            continue
        if "suppressed" in recipient_problems(s, c.email, settings):
            continue
        a = _account(s, c, today)
        sc = score(a, today)
        main = task.reason == "main_line"
        out.append(
            Priority(
                name="the front desk" if main else " ".join(x for x in (c.first_name, c.last_name) if x),
                company=co.name,
                title="" if main else c.title or "",
                phone=c.phone,
                phone_type=c.phone_type or "",
                points=sc.points,
                reasons=[f"{c.first_name}'s email bounced"] if main else sc.reasons,
                say=_say(s, c, task, a, profile.name),
                waiting=a.waiting_reply,
                contact_id=c.id,
                email=c.email,
            )
        )
    out.sort(key=lambda p: (not p.waiting, -p.points, p.contact_id or 0, p.lead_id or 0))
    return out[: max(capacity, 0)]
