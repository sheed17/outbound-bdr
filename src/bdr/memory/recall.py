"""One account's memory on one page: for a person before a call, and for the writer before an email."""

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from bdr.clock import PT
from bdr.memory.store import Memory, live
from bdr.models import CallTask, Company, Contact, Message, utcnow

MAX_WORDS = 400
OVER_WHEN_PAST = ("contract_end", "move_in")  # "your contract ends in June" is wrong in July


def day_text(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


@dataclass
class Dossier:
    summary: str = ""  # the last thing that happened between us
    facts: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)
    objections: list[str] = field(default_factory=list)
    timeline: list[str] = field(default_factory=list)
    next_date: date | None = None
    can_say: list[str] = field(default_factory=list)

    @property
    def remembers(self) -> bool:
        """Something was learned here, beyond when we last spoke."""
        return bool(self.timeline or self.facts or self.people or self.objections)

    def as_text(self) -> str:
        """For people. Their words are outside text: fence it before a model reads it."""
        lines = [self.summary] if self.summary else []
        if self.next_date:
            lines.append(f"Next date: {day_text(self.next_date)}")
        lines += [*self.timeline, *self.facts, *self.people, *self.objections]
        return "\n".join(lines)

    def sayable(self) -> list[str]:
        """What an email may mention: only certain things they told us themselves."""
        return list(self.can_say)


def _last_time(s: Session, company_id: int) -> str:
    """The latest email, reply or call with anyone at the company."""
    events: list[tuple[datetime, str]] = []
    for m, name in s.execute(
        select(Message, Contact.first_name)
        .join(Contact, Contact.id == Message.contact_id)
        .where(Contact.company_id == company_id, Message.status.in_(("sent", "received")))
    ):
        if m.direction == "in":
            events.append(
                (m.created_at, f"{name} replied ({(m.category or 'not read yet').replace('_', ' ')})")
            )
        else:
            what = f"email {m.step}" if m.answers_message_id is None else "our reply"
            events.append((m.sent_at or m.created_at, f"we sent {name} {what}"))
    for t, name in s.execute(
        select(CallTask, Contact.first_name)
        .join(Contact, Contact.id == CallTask.contact_id)
        .where(Contact.company_id == company_id, CallTask.outcome.is_not(None))
    ):
        events.append((t.due_at, f"a call to {name} ({t.outcome.replace('_', ' ')})"))
    if not events:
        return ""
    at, what = max(events, key=lambda e: e[0])
    return f"Last time, {day_text(at.astimezone(PT).date())}: {what}"


def dossier(
    session: Session, company_id: int, contact_id: int | None = None, today: date | None = None
) -> Dossier:
    """At most 400 words, most certain and newest first. For one contact it leaves out what a colleague
    said about themselves."""
    today = today or utcnow().astimezone(PT).date()
    out = Dossier()
    if session.get(Company, company_id) is None:
        return out
    out.summary = _last_time(session, company_id)
    words = len(out.summary.split()) + 5  # room for the next date
    q = select(Memory).where(Memory.company_id == company_id, live())
    q = q.where(or_(Memory.scope == "account", Memory.contact_id == contact_id))
    rows = sorted(session.scalars(q), key=lambda m: (m.certainty == "stated", m.said_on, m.id), reverse=True)
    names = dict(
        session.execute(select(Contact.id, Contact.first_name).where(Contact.company_id == company_id)).all()
    )
    for m in rows:
        who = names.get(m.contact_id) if m.source_type == "reply" else f"<@{m.said_by}>"
        line = f"{'' if m.certainty == 'stated' else 'Not certain: '}{m.text} ({who}, {day_text(m.said_on)})"
        if words + len(line.split()) > MAX_WORDS:
            break
        words += len(line.split())
        section = {"date": out.timeline, "person": out.people, "objection": out.objections}
        section.get(m.kind, out.facts).append(line)
        if m.certainty != "stated":
            continue
        over = m.event_date is not None and m.event_date < today
        if m.event_date and not over:
            out.next_date = min(out.next_date or m.event_date, m.event_date)
        if m.can_mention and not (over and m.topic in OVER_WHEN_PAST):
            theirs = contact_id is None or m.contact_id == contact_id
            out.can_say.append(f"{'They' if theirs else 'Someone else there'} told us: {m.text}")
    return out
