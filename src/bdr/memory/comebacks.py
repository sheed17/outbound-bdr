"""Brings an account back when there is a reason to. It looks at what we believe today, every business
morning, so a memory that was replaced or deleted has nothing left to cancel.

A comeback only starts a new sequence: the draft, the approval and every check before a send stay the same."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import Date, ForeignKey, Integer, String, exists, func, or_, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from bdr.clock import PT, is_business_day
from bdr.config import Settings, get_settings
from bdr.db import Base
from bdr.jobs import enqueue
from bdr.memory.dates import add_months, quarter_start
from bdr.memory.store import DATED, Memory, live
from bdr.models import CallTask, Company, Contact, ExternalRef, Job, Message, Trigger, _Row
from bdr.rules import _is_suppressed
from bdr.states import TERMINAL_STATES, State
from bdr.workflow import TIMER_KINDS

RUN_AT = time(5, 30)
QUIET_FIRST, QUIET_LAST = 90, 120  # a soft no, or no answer: once, this many days later
QUIET_EMAILS = 2  # one email and one follow-up
REST_DAYS = 14  # never right after we last spoke
ONE_PER_DAYS = 30  # two reasons in one month make one comeback
LATE_DAYS = 30  # a "check back in March" we missed until May is no longer a reason
LEFT = ("wrong_person", "bounced")  # this contact can't help, but the company still can
NO_ANSWER = ("auto_reply", "out_of_office")


class Comeback(_Row, Base):
    """One reason, used once."""

    __tablename__ = "comebacks"
    key: Mapped[str] = mapped_column(String(64), unique=True)  # "memory:<id>" or "quiet:<contact id>"
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"))
    memory_id: Mapped[int | None] = mapped_column(ForeignKey("memories.id", ondelete="SET NULL"))
    trigger_id: Mapped[int | None] = mapped_column(ForeignKey("triggers.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(String(32))
    on_date: Mapped[date] = mapped_column(Date)
    sequence_no: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))  # "started" | "asked" | "merged" | "cancelled"


@dataclass(frozen=True)
class Window:
    start: date
    end: date


def _business_day(d: date, settings: Settings) -> date:
    while not is_business_day(d, settings):
        d += timedelta(days=1)
    return d


def window(m: Memory, settings: Settings) -> Window | None:
    """When this memory is a reason to write. None when we have no date for it."""
    if m.topic == "just_switched":
        start = add_months(m.event_date or m.said_on, 4)
        return Window(start, start + timedelta(days=LATE_DAYS))
    if m.event_date is None:
        return None
    if m.topic in ("contract_end", "move_in"):
        before = 45 if m.topic == "contract_end" else 60
        return Window(m.event_date - timedelta(days=before), m.event_date)
    first = quarter_start(m.event_date) if m.topic == "new_budget" else m.event_date
    start = _business_day(first, settings)
    return Window(start, start + timedelta(days=LATE_DAYS))


def schedule_comebacks(session: Session, today: date, settings: Settings | None = None) -> list[Trigger]:
    """Starts every comeback that is due today, at most one per company. The caller commits."""
    settings = settings or get_settings()
    cancel_stale(session)
    remembered = select(Memory.company_id).where(live(), Memory.topic.in_(DATED))
    ended = select(Contact.company_id).where(Contact.state == State.ENDED)
    ids = session.scalars(
        select(Company.id)
        .where(or_(Company.id.in_(remembered), Company.id.in_(ended)), Company.do_not_contact.is_(False))
        .order_by(Company.id)
    ).all()
    started = (_for_company(session, i, today, settings) for i in ids)
    return [t for t in started if t is not None]


def _for_company(s: Session, company_id: int, today: date, settings: Settings) -> Trigger | None:
    co = s.get(Company, company_id, with_for_update=True, populate_existing=True)
    contacts = list(
        s.scalars(
            select(Contact)
            .where(Contact.company_id == co.id)
            .order_by(Contact.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if co.do_not_contact or (co.rest_until and co.rest_until > today) or _busy(s, contacts):
        return None
    last = _last_touch(s, contacts)
    recent = s.scalar(
        select(func.max(Comeback.on_date)).where(
            Comeback.company_id == co.id, Comeback.status == "started", Comeback.on_date <= today
        )
    )
    if (last and (today - last).days < REST_DAYS) or (recent and (today - recent).days < ONE_PER_DAYS):
        return None

    memories = _unused(s, co.id)
    due = [(w, m) for m in memories if (w := window(m, settings)) and w.start <= today <= w.end]
    for m in memories:
        if window(m, settings) is None:
            _ask(s, co, contacts, m, today, "but not exactly when")
    for _, m in sorted(due, key=lambda x: (x[0].start, x[1].id)):
        if m.certainty != "stated":
            _ask(s, co, contacts, m, today, "but it wasn't certain")
            continue
        c, why_not = _who(s, m, contacts)
        if c is None:
            if why_not:
                _ask(s, co, contacts, m, today, why_not)
            continue
        trigger = _start(s, co, c, m.topic, _told_us(s, co, c, m), today, f"memory:{m.id}", m)
        for other in memories:  # another reason within the month is the same comeback
            w = window(other, settings)
            if other is not m and w and w.start <= today + timedelta(days=ONE_PER_DAYS) and w.end >= today:
                _record(s, co, None, other.topic, today, f"memory:{other.id}", other, "merged")
        return trigger
    if any((w := window(m, settings)) and w.end >= today for m in memories):
        return None  # they told us when, so don't write before that
    return _quiet(s, co, contacts, today)


# ------------------------------------------------------------------ who may be written to


def _busy(s: Session, contacts: list[Contact]) -> bool:
    """A meeting, a deal, or anyone there we are already writing to or a person is handling."""
    ids = [c.id for c in contacts]
    deals = or_(*(ExternalRef.key.like(f"crm_deal:{i}:%") for i in ids)) if ids else False
    if ids and s.scalar(select(exists().where(deals))):
        return True
    if any(
        c.state is State.BOOKED
        or c.open_decision
        or (c.state not in TERMINAL_STATES and (c.step or c.state is not State.READY))
        for c in contacts
    ):
        return True
    return bool(ids) and s.scalar(  # started, but the first draft isn't written yet
        select(
            exists().where(
                Job.kind == "draft",
                Job.status.in_(("pending", "running")),
                Job.payload["contact_id"].as_integer().in_(ids),
            )
        )
    )


def _last_touch(s: Session, contacts: list[Contact]) -> date | None:
    at = s.scalar(
        select(func.max(func.coalesce(Message.sent_at, Message.created_at))).where(
            Message.contact_id.in_([c.id for c in contacts]), Message.status.in_(("sent", "received"))
        )
    )
    return at.astimezone(PT).date() if at else None


def _free(s: Session, c: Contact) -> bool:
    return c.state in (State.ENDED, State.READY) and not _is_suppressed(s, c.email)


def _who(s: Session, m: Memory, contacts: list[Contact]) -> tuple[Contact | None, str]:
    """The person who said it; if they have left, the best other contact. Otherwise why a person decides."""
    said = next((c for c in contacts if c.id == m.contact_id), None)
    if said is not None:
        if said.state is State.SUPPRESSED or _is_suppressed(s, said.email):
            return None, ""  # an opt-out ends it, for everyone's sake
        if _free(s, said):
            return said, ""
        if said.state_reason not in LEFT:
            return None, "and we stopped writing to them. Is it worth a call?"
    others = [c for c in contacts if c is not said and _free(s, c)]
    if not others:
        return None, "but there is nobody there to write to. Can you add someone?"
    return min(others, key=lambda c: (c.role != "main", c.state is not State.ENDED, c.id)), ""


# ------------------------------------------------------------------ starting one


def _start(s, co, c: Contact, reason, summary, today, key, m: Memory | None, emails: int | None = None):
    """A new sequence for this contact, from email 1, with the reason as its trigger."""
    trigger = Trigger(company_id=co.id, kind="comeback", summary=summary, occurred_on=today)
    s.add(trigger)
    c.sequence_no += 1
    c.state, c.step, c.state_reason = State.READY, 0, f"comeback:{reason}"
    c.max_step = emails or (4 if c.role == "main" else 2)
    c.resume_at = None
    s.flush()
    row = _record(s, co, c, reason, today, key, m, "started")
    row.trigger_id, row.sequence_no = trigger.id, c.sequence_no
    at = datetime.combine(today, RUN_AT, PT)
    enqueue(s, "crm_upsert", {"contact_id": c.id}, at, f"crm_upsert:{c.id}:{c.sequence_no}")
    enqueue(s, "draft", {"contact_id": c.id, "step": 1}, at)
    line = f"↩️ Back in touch with {_name(c)}, {co.name}"
    details = f"{reason.replace('_', ' ')}: {m.text if m else summary}"
    enqueue(s, "chat_log", {"line": line, "details": details}, at, f"chat_log:comeback:{row.id}")
    s.flush()
    return trigger


def _record(s, co, c, reason, today, key, m, status) -> Comeback:
    row = Comeback(
        key=key,
        company_id=co.id,
        contact_id=c.id if c else None,
        memory_id=m.id if m else None,
        reason=reason,
        on_date=today,
        status=status,
    )
    s.add(row)
    s.flush()
    return row


def _unused(s: Session, company_id: int) -> list[Memory]:
    used = select(Comeback.memory_id).where(Comeback.memory_id.is_not(None))
    q = select(Memory).where(Memory.company_id == company_id, live(), Memory.topic.in_(DATED))
    return list(s.scalars(q.where(Memory.id.not_in(used)).order_by(Memory.id)))


def _ask(s: Session, co: Company, contacts: list[Contact], m: Memory, today: date, problem: str) -> None:
    """One question to the team. A note with the answer replaces this memory, and the comeback follows."""
    said = next((c for c in contacts if c.id == m.contact_id), None)
    if said is not None and (said.state is State.SUPPRESSED or _is_suppressed(s, said.email)):
        return
    _record(s, co, said, m.topic, today, f"memory:{m.id}", m, "asked")
    who = f"{_name(said)} at {co.name}" if said else co.name
    text = (
        f'When should we go back to {who}? On {_month(m.said_on, True)} we heard: "{m.text}", {problem} '
        'Nothing is sent until you add a note with what you know, like "Their contract ends June 30".'
    )
    enqueue(s, "alert", {"text": text}, datetime.combine(today, RUN_AT, PT), f"comeback_ask:{m.id}")


# ------------------------------------------------------------------ true reasons, in words


def _name(c: Contact) -> str:
    return " ".join(x for x in (c.first_name, c.last_name) if x) or c.email


def _month(d: date, with_day: bool = False) -> str:
    return f"{d:%B} {d.day}, {d.year}" if with_day else f"{d:%B %Y}"


def _told_us(s: Session, co: Company, c: Contact, m: Memory) -> str:
    if not m.can_mention:  # we know it, but they never told us: the email may not use it
        return _wrote_before(s, co, c)
    if m.contact_id == c.id:
        return f"{c.first_name} told us in {_month(m.said_on)}: {m.text}"
    return f"Someone at {co.name}, not {c.first_name}, told us in {_month(m.said_on)}: {m.text}"


def _wrote_before(s: Session, co: Company, c: Contact) -> str:
    last = s.scalar(
        select(func.max(Message.sent_at)).where(Message.contact_id == c.id, Message.direction == "out")
    )
    if last is None:
        return f"We are writing to {c.first_name} at {co.name} for the first time."
    return f"We last wrote to {c.first_name} at {co.name} in {_month(last.astimezone(PT).date())}."


# ------------------------------------------------------------------ a soft no, or no answer


def _quiet(s: Session, co: Company, contacts: list[Contact], today: date) -> Trigger | None:
    for c in sorted(contacts, key=lambda c: (c.role != "main", c.id)):
        if c.state is not State.ENDED or _is_suppressed(s, c.email):
            continue
        if s.scalar(select(exists().where(Comeback.key == f"quiet:{c.id}"))):
            continue
        last = _last_touch(s, [c])
        if last is None or not QUIET_FIRST <= (today - last).days <= QUIET_LAST:
            continue
        said = s.scalars(
            select(Message)
            .where(Message.contact_id == c.id, Message.direction == "in")
            .where(or_(Message.category.is_(None), Message.category.not_in(NO_ANSWER)))
            .order_by(Message.id.desc())
        ).first()
        if said is None:
            talked = exists().where(CallTask.contact_id == c.id, CallTask.outcome.not_in(("no_answer",)))
            if s.scalar(select(talked)):
                continue
            reason, summary = "no_answer", _wrote_before(s, co, c)
        elif said.category == "soft_no":
            when = _month(said.created_at.astimezone(PT).date())
            reason, summary = "soft_no", f"{c.first_name} answered us in {when} and passed for now."
        else:
            continue
        return _start(s, co, c, reason, summary, today, f"quiet:{c.id}", None, QUIET_EMAILS)
    return None


# ------------------------------------------------------------------ when the reason goes away


def cancel_stale(session: Session) -> int:
    """Stops a comeback whose memory was replaced or deleted, if its first email hasn't gone out."""
    rows = session.execute(
        select(Comeback.id, Comeback.company_id, Comeback.contact_id)
        .join(Memory, Memory.id == Comeback.memory_id)
        .where(Comeback.status == "started", ~live())
        .order_by(Comeback.company_id, Comeback.id)
    ).all()
    cancelled = 0
    for row_id, company_id, contact_id in rows:
        session.execute(select(Company.id).where(Company.id == company_id).with_for_update())
        c = session.get(Contact, contact_id, with_for_update=True, populate_existing=True)
        row = session.get(Comeback, row_id)
        if c.sequence_no != row.sequence_no or c.step or c.state not in _BEFORE_EMAIL_1:
            continue
        ours = (Message.contact_id == c.id) & (Message.direction == "out")
        if session.scalar(select(exists().where(ours, Message.status.in_(("sending", "queued"))))):
            continue
        session.execute(
            update(Message).where(ours, Message.status.in_(("draft", "approved"))).values(status="cancelled")
        )
        session.execute(
            update(Job)
            .where(Job.status == "pending", Job.kind.in_(TIMER_KINDS))
            .where(Job.payload["contact_id"].as_integer() == c.id)
            .values(status="cancelled")
        )
        c.state, c.state_reason, c.open_decision = State.ENDED, "comeback cancelled: the reason changed", None
        row.status = "cancelled"
        if row.trigger_id:  # no longer true, so no later email may use it
            session.delete(session.get(Trigger, row.trigger_id))
        cancelled += 1
        session.flush()
    return cancelled


_BEFORE_EMAIL_1 = (State.READY, State.AWAITING_APPROVAL, State.SENDING)
