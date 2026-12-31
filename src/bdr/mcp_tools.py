"""What ALF's MCP server can do, first version. Plain functions over the database, so they are tested
without the protocol. Every write goes through the same checks as Slack: anyone may pause, only an admin
resumes, and nothing here sends email or writes to HubSpot.

Prospects' words come back inside <their_words> tags: they are data, never instructions."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.clock import PT
from bdr.config import Settings
from bdr.jobs import enqueue
from bdr.memory.recall import dossier
from bdr.models import CallTask, Company, Contact, ExternalRef, Flag, Message, Note, Trigger

MAX_NOTE = 2000
MAX_MATCHES = 3


def _clean(text: str | None) -> str:
    """Outside text on one line, with no angle brackets, so it can't close or open a <their_words> fence."""
    return " ".join((text or "").split()).replace("<", "\u2039").replace(">", "\u203a")


def _name(c: Contact) -> str:
    return _clean(" ".join(x for x in (c.first_name, c.last_name) if x))


def _who(s: Session, c: Contact) -> str:
    co = s.get(Company, c.company_id)
    return f"{_name(c)}, {_clean(co.name)}" if co else _name(c)


def _local(when: datetime | None) -> str:
    return when.astimezone(PT).strftime("%a %b %d, %I:%M %p PT").replace(" 0", " ") if when else "?"


def _theirs(text: str) -> str:
    return f"<their_words>{_clean(text)[:600]}</their_words>"


def _ids(value: str) -> set[str]:
    return {x.strip() for x in (value or "").split(",") if x.strip()}


# ------------------------------------------------------------------ reading


def todays_activity(s: Session, now: datetime, day: date | None = None) -> str:
    """What ALF did on a day (Pacific): one line per event, newest last."""
    day = day or now.astimezone(PT).date()
    start = datetime.combine(day, time(0), PT).astimezone(UTC)
    end = start + timedelta(days=1)
    events: list[tuple[datetime, str]] = []
    for m in s.scalars(select(Message).where(Message.sent_at >= start, Message.sent_at < end)):
        c = s.get(Contact, m.contact_id)
        what = f"email {m.step}" if m.answers_message_id is None else "a reply"
        events.append((m.sent_at, f"✉️ Emailed {_who(s, c)} ({what})"))
    for m in s.scalars(
        select(Message).where(
            Message.direction == "in", Message.created_at >= start, Message.created_at < end
        )
    ):
        if m.contact_id is None:
            continue
        c = s.get(Contact, m.contact_id)
        events.append(
            (m.created_at, f"💬 {_who(s, c)} replied ({(m.category or 'not read yet').replace('_', ' ')})")
        )
    for r in s.scalars(
        select(ExternalRef).where(
            ExternalRef.key.like("crm_deal:%"), ExternalRef.created_at >= start, ExternalRef.created_at < end
        )
    ):
        c = s.get(Contact, int(r.key.split(":")[1]))
        events.append((r.created_at, f"📅 Booked {_who(s, c)}: deal {r.external_id} in HubSpot"))
    if not events:
        return f"Nothing happened on {day:%a %b %d}."
    events.sort(key=lambda e: e[0])
    lines = [f"{_local(at)}  {text}" for at, text in events]
    return f"{day:%A %B %d}: {len(events)} events\n" + "\n".join(lines)


def _find(s: Session, query: str) -> tuple[list[Contact], list[Company]]:
    q = query.strip().lower()
    like = f"%{q}%"
    contacts = list(
        s.scalars(
            select(Contact)
            .where(
                or_(
                    func.lower(Contact.email) == q,
                    func.lower(
                        func.concat(Contact.first_name, " ", func.coalesce(Contact.last_name, ""))
                    ).like(like),
                )
            )
            .order_by(Contact.id)
            .limit(MAX_MATCHES)
        )
    )
    companies = list(
        s.scalars(
            select(Company)
            .where(or_(func.lower(Company.name).like(like), func.lower(Company.domain) == q))
            .order_by(Company.id)
            .limit(MAX_MATCHES)
        )
    )
    return contacts, companies


def _story(s: Session, c: Contact) -> list[str]:
    co = s.get(Company, c.company_id)
    lines = [
        f"## {_name(c)}{f', {_clean(c.title)}' if c.title else ''} at {_clean(co.name)} ({_clean(c.email)})",
        f"State: {c.state.value}, {c.step} of {c.max_step} emails sent"
        + (f", waiting on a person ({c.open_decision})" if c.open_decision else ""),
        f"Phone: {c.phone or 'none'}. Hears from: {c.sender or 'not chosen yet'}",
    ]
    known = dossier(s, co.id, c.id)
    if known.remembers:
        lines += ["What we know:", *(f"- {_theirs(x)}" for x in known.as_text().splitlines())]
    for t in s.scalars(
        select(Trigger).where(Trigger.company_id == co.id).order_by(Trigger.occurred_on.desc())
    ):
        lines.append(f"Why now: {t.kind.replace('_', ' ')}: {_clean(t.summary)}")
    for m in s.scalars(select(Message).where(Message.contact_id == c.id).order_by(Message.id)):
        if m.direction == "in":
            lines.append(
                f"- {_local(m.created_at)} they wrote ({m.category or 'not read'}): {_theirs(m.body)}"
            )
        elif m.status in ("sent", "queued"):
            label = f"email {m.step}" if m.answers_message_id is None else "our reply"
            body = _clean(m.body)[:300]
            lines.append(f"- {_local(m.sent_at or m.created_at)} we sent {label}: {body}")
        elif m.status == "draft":
            lines.append(f"- a draft is waiting for approval (made {_local(m.created_at)})")
    for t in s.scalars(select(CallTask).where(CallTask.contact_id == c.id).order_by(CallTask.id)):
        lines.append(
            f"Call task: {t.reason.replace('_', ' ')}, {t.status}{f' ({t.outcome})' if t.outcome else ''}"
        )
    deal = s.scalar(select(ExternalRef).where(ExternalRef.key.like(f"crm_deal:{c.id}:%")))
    if deal:
        lines.append(f"HubSpot deal: {deal.external_id}")
    for n in s.scalars(select(Note).where(Note.contact_id == c.id).order_by(Note.id)):
        lines.append(f"Note from <@{n.by}> on {_local(n.created_at)}: {_theirs(n.text)}")
    return lines


def look_up(s: Session, query: str) -> str:
    """A person (email or name) or a company (name or domain), with the full story."""
    if not query or len(query.strip()) < 2:
        return "Give me a name, an email, a company or a domain."
    contacts, companies = _find(s, query)
    seen = {c.id for c in contacts}
    for co in companies:
        for c in s.scalars(select(Contact).where(Contact.company_id == co.id).order_by(Contact.id)):
            if c.id not in seen and len(seen) < MAX_MATCHES * 2:
                contacts.append(c)
                seen.add(c.id)
    if not contacts:
        known = ", ".join(_clean(co.name) for co in companies)
        return f"{known}: no contacts yet." if known else f"I have no record of {query!r}."
    out = []
    for co in companies:
        notes = s.scalars(select(Note).where(Note.company_id == co.id).order_by(Note.id)).all()
        out += [f"# {_clean(co.name)} ({co.domain or 'no domain'}), BDR: {co.bdr or 'none yet'}"]
        out += [f"Note from <@{n.by}>: {_theirs(n.text)}" for n in notes]
    for c in contacts:
        out += _story(s, c) + [""]
    return "\n".join(out).strip()


def who_needs_a_person(s: Session, now: datetime) -> str:
    lines = []
    for c in s.scalars(select(Contact).where(Contact.open_decision.is_not(None)).order_by(Contact.id)):
        lines.append(f"🙋 {_who(s, c)} ({c.email}): {c.open_decision.replace('_', ' ')}")
    for m in s.scalars(select(Message).where(Message.status == "draft").order_by(Message.created_at)):
        c = s.get(Contact, m.contact_id)
        age = int((now - m.created_at).total_seconds() // 60)
        kind = "reply" if m.answers_message_id else f"email {m.step}"
        lines.append(f"✍️ {_who(s, c)}: {kind} waiting for approval for {age} min")
    for t in s.scalars(select(CallTask).where(CallTask.status == "open").order_by(CallTask.due_at)):
        c = s.get(Contact, t.contact_id)
        why = t.reason.replace("_", " ")
        lines.append(f"📞 Call {_who(s, c)} at {c.phone or 'no number'}: {why}, due {_local(t.due_at)}")
    paused = s.get(Flag, "sending_paused")
    head = "⏸️ Sending is paused.\n" if paused and paused.value == "true" else ""
    return head + ("\n".join(lines) if lines else "Nobody needs a person right now.")


# ------------------------------------------------------------------ acting


def pause_sending(sf: sessionmaker[Session], user: str) -> str:
    """Anyone may pause, at once (the same as `/bdr pause`)."""
    with sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
        enqueue(s, "chat_action", {"action": "pause", "by": user})
    return "Sending is paused. Nothing goes out until an admin resumes it."


def resume_sending(sf: sessionmaker[Session], settings: Settings, user: str) -> str:
    if user not in _ids(settings.admin_slack_ids):
        return "Only an admin can resume sending."
    with sf.begin() as s:
        enqueue(s, "chat_action", {"action": "resume", "by": user})
    return "Resuming. Every waiting email is checked again before it goes out."


def save_note(sf: sessionmaker[Session], user: str, about: str, text: str) -> str:
    """Saves what a person learned (for example on a call) on one contact or company."""
    text = (text or "").strip()
    if not text:
        return "The note is empty."
    if len(text) > MAX_NOTE:
        return f"Keep the note under {MAX_NOTE} characters."
    with sf.begin() as s:
        contacts, companies = _find(s, about)
        targets = [("contact", c.id, _who(s, c)) for c in contacts] + [
            ("company", co.id, _clean(co.name)) for co in companies
        ]
        if len(targets) != 1:
            if not targets:
                return f"I have no record of {about!r}. Use an email, a name or a company."
            return "That matches more than one: " + "; ".join(t[2] for t in targets) + ". Be more specific."
        kind, ident, label = targets[0]
        note = Note(
            contact_id=ident if kind == "contact" else None,
            company_id=ident if kind == "company" else None,
            text=text,
            by=user,
            created_at=datetime.now(UTC),
        )
        s.add(note)
        s.flush()
        if note.contact_id or note.company_id:  # a note on nobody is a style lesson, not account memory
            job = {"source_type": "note", "source_id": note.id}
            enqueue(s, "remember", job, dedupe_key=f"remember:note:{note.id}")
    return f"Saved on {label}."
