"""What ALF's MCP server can do, first version. Plain functions over the database, so they are tested
without the protocol. Every write goes through the same checks as Slack: anyone may pause, only an admin
resumes, only an approver sends, edits, books or coaches, and the worker does the sending.

Prospects' words come back inside <their_words> tags: they are data, never instructions."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.clock import PT
from bdr.company import CompanyProfile
from bdr.config import Settings
from bdr.jobs import enqueue
from bdr.memory.recall import dossier
from bdr.models import CallTask, Company, Contact, ExternalRef, Flag, Message, Note, Trigger
from bdr.rules import body_without_footer
from bdr.states import State
from bdr.workflow import team_lessons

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


def _what(m: Message, reply: str) -> str:
    if m.answers_message_id is not None:
        return reply
    return f"email {m.step}" if m.step else "the meeting reminder"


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
        what = _what(m, "a reply")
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
        f"Phone: {_clean(c.phone) or 'none'}. Hears from: {c.sender or 'not chosen yet'}",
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
            label = _what(m, "our reply")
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
        domain, bdr = _clean(co.domain) or "no domain", _clean(co.bdr) or "none yet"
        out += [f"# {_clean(co.name)} ({domain}), BDR: {bdr}"]
        out += [f"Note from <@{n.by}>: {_theirs(n.text)}" for n in notes]
    for c in contacts:
        out += _story(s, c) + [""]
    return "\n".join(out).strip()


KIND_WORDS = {
    "meeting": "wants to meet",
    "question": "asked a question",
    "objection": "has a concern",
    "referral": "pointed us to someone else",
    "soft_no": "said not now",
    "check_back": "asked us to come back later",
}


def _draft_text(s: Session, m: Message, now: datetime, company: CompanyProfile) -> str:
    """One draft, ready to read out: who, why, what they said, what ALF wants to send."""
    c = s.get(Contact, m.contact_id)
    age = int((now - m.created_at).total_seconds() // 60)
    title = f", {_clean(c.title)}" if c.title else ""
    lines = [f"### Draft {m.id}: {_who(s, c)}{title}, waiting {age} min"]
    if m.answers_message_id is not None:
        theirs = s.get(Message, m.answers_message_id)
        lines.append(
            f"What they did: {KIND_WORDS.get(theirs.category, 'wrote back')}. {_theirs(theirs.body)}"
        )
    else:
        why = s.scalar(
            select(Trigger.summary)
            .where(Trigger.company_id == c.company_id)
            .order_by(Trigger.occurred_on.desc())
            .limit(1)
        )
        lines.append(f"Email {m.step}. Why now: {_clean(why) if why else 'their role fits'}")
    if m.book_at is not None:
        lines.append(f"Sending this books {_local(m.book_at)} on the calendar and sends the invite first.")
    if c.phone and m.answers_message_id is not None:
        lines.append(f"Phone: {_clean(c.phone)}")
    lines.append(f"Subject: {_clean(m.subject)}\n{body_without_footer(m.body or '', company)}")
    return "\n".join(lines)


def who_needs_a_person(s: Session, now: datetime, company: CompanyProfile) -> str:
    """Everything waiting on a person, most urgent first: calls, replies, decisions, then first emails."""
    calls, replies, first, decisions = [], [], [], []
    for t in s.scalars(select(CallTask).where(CallTask.status == "open").order_by(CallTask.due_at)):
        c = s.get(Contact, t.contact_id)
        why = t.reason.replace("_", " ")
        last = s.scalar(
            select(Message.body)
            .where(Message.contact_id == c.id, Message.direction == "in")
            .order_by(Message.id.desc())
            .limit(1)
        )
        said = f" They said: {_theirs(last)}" if last else ""
        number = _clean(c.phone or "no number")
        calls.append(f"📞 Call {_who(s, c)} at {number}: {why}, due {_local(t.due_at)}.{said}")
    for m in s.scalars(select(Message).where(Message.status == "draft").order_by(Message.created_at)):
        (first if m.answers_message_id is None else replies).append(_draft_text(s, m, now, company))
    for c in s.scalars(
        select(Contact)
        .where(Contact.open_decision.is_not(None), Contact.open_decision != "owner_handling")
        .order_by(Contact.id)
    ):
        decisions.append(f"🙋 {_who(s, c)} ({_clean(c.email)}): {c.open_decision.replace('_', ' ')}")
    paused = s.get(Flag, "sending_paused")
    out = ["⏸️ Sending is paused."] if paused and paused.value == "true" else []
    for title, rows in (
        ("Calls to make now", calls),
        ("Replies to send", replies),
        ("Decisions", decisions),
        ("First emails and follow-ups to approve", first),
    ):
        if rows:
            out.append(f"## {title} ({len(rows)})\n" + "\n\n".join(rows))
    return "\n\n".join(out) if out else "Nobody needs a person right now. I'm on it."


def lessons(s: Session) -> str:
    rows = team_lessons(s, limit=50)
    if not rows:
        return "Nobody has taught me anything yet."
    return "What I've been told about how to work:\n" + "\n".join(f"{n.id}. {_clean(n.text)}" for n in rows)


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


# ------------------------------------------------------------------ approvers: drafts, calls, coaching

NOT_APPROVER = "Only approvers can do that."
GONE = {
    "approved": "That one is already approved and on its way.",
    "queued": "That one already went out.",
    "sent": "That one already went out.",
    "cancelled": "That draft was replaced or cancelled. Ask who needs a person for the current one.",
}


def may_act(settings: Settings, user: str) -> bool:
    return user in _ids(settings.approver_slack_ids)


def _gone(result: str) -> str:
    return GONE.get(result.removeprefix("already_"), f"That draft is no longer open ({result}).")


def _draft_exists(wf, draft_id: int) -> bool:
    with wf.sf() as s:
        m = s.get(Message, draft_id)
        return m is not None and m.direction == "out"


def send_draft(wf, user: str, draft_id: int, new_text: str = "") -> str:
    """Approves a draft, with the person's own wording if they gave one. Every send check still runs."""
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    if not _draft_exists(wf, draft_id):
        return f"There is no draft {draft_id}."
    result = wf.approve(draft_id, user, edited_body=new_text.strip() or None)
    if result == "approved":
        with wf.sf() as s:
            m = s.get(Message, draft_id)
            who, when = _who(s, s.get(Contact, m.contact_id)), m.book_at
        if when is not None:
            return f"On it. I'm booking {who} for {_local(when)}: the invite first, then this reply."
        return f"On it. Your version is going to {who}." if new_text.strip() else f"On it. Sending to {who}."
    if result.startswith("copy_problems:"):
        why = result.split(":", 1)[1].replace("_", " ").replace(",", ", ")
        return f"Not sent. That wording breaks an email rule: {why}. Fix it and I'll send it."
    if result == "expired":
        return "That draft got too old to send, so I'm writing a fresh one. Give me a minute."
    return _gone(result)


def rewrite_draft(wf, user: str, draft_id: int, how: str) -> str:
    """ALF writes a reply again the way the person asked."""
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    if not how.strip():
        return "Tell me what to change."
    if not _draft_exists(wf, draft_id):
        return f"There is no draft {draft_id}."
    result = wf.redraft(draft_id, user, how.strip())
    if result == "redrafting":
        return "Rewriting it. The new draft is ready in under a minute under who needs a person."
    if result == "not_a_reply":
        return "First emails use approved wording. Give me your own text and I'll send that."
    return _gone(result)


def drop_draft(wf, user: str, draft_id: int) -> str:
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    if not _draft_exists(wf, draft_id):
        return f"There is no draft {draft_id}."
    with wf.sf() as s:
        reply = s.get(Message, draft_id).answers_message_id is not None
    result = wf.reject(draft_id, user)
    if result != "rejected":
        return _gone(result)
    if reply:
        return (
            "Dropped. Want me to write it differently, will you answer yourself, or should I stop with them?"
        )
    return "Dropped. I won't write to them again."


def _one_contact(s: Session, who: str) -> Contact | str:
    contacts, _ = _find(s, who)
    if not contacts:
        return f"I have no record of {who!r}. Use an email or a name."
    if len(contacts) > 1:
        return (
            "That matches more than one: " + "; ".join(_who(s, c) for c in contacts) + ". Be more specific."
        )
    return contacts[0]


def take_over(wf, user: str, who: str) -> str:
    """The person answers this one; ALF writes nothing until it is handed back."""
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    with wf.sf() as s:
        c = _one_contact(s, who)
        if isinstance(c, str):
            return c
        cid, name = c.id, _who(s, c)
    result = wf.take_call(cid, user)
    return {
        "taken": f"{name} is yours. I won't write to them until you hand it back.",
        "already_taken": f"Someone already has {name}.",
        "already_answered": f"I already answered {name} by email. A call is still a good idea.",
    }.get(result, f"{name} isn't in a conversation right now, so there's nothing to take over.")


def hand_back(wf, user: str, who: str) -> str:
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    with wf.sf() as s:
        c = _one_contact(s, who)
        if isinstance(c, str):
            return c
        cid, name, reason = c.id, _who(s, c), c.open_decision
    if reason != "owner_handling":
        return f"{name} isn't with anyone, so I already have it."
    wf.decide(cid, "hand_back", user)
    return f"Got it, {name} is mine again."


def stop_contacting(wf, user: str, who: str) -> str:
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    with wf.sf() as s:
        c = _one_contact(s, who)
        if isinstance(c, str):
            return c
        cid, name = c.id, _who(s, c)
    wf.decide(cid, "stop", user)
    return f"Done. Nothing more goes to {name}."


def log_call(
    wf, user: str, who: str, outcome: str, note: str = "", meeting_at: datetime | None = None
) -> str:
    """What happened on a call. A meeting agreed by phone goes on the calendar and in HubSpot."""
    if not may_act(wf.settings, user):
        return NOT_APPROVER
    if outcome not in ("no_answer", "talked", "booked", "stop"):
        return "The outcome is no_answer, talked, booked or stop."
    if outcome == "booked" and meeting_at is None:
        return "When is the meeting? Give me the day and time, and I'll book it."
    if meeting_at is not None and (meeting_at.tzinfo is None or meeting_at <= wf.now()):
        return "I need a meeting time in the future, with its time zone."
    with wf.sf() as s:
        c = _one_contact(s, who)
        if isinstance(c, str):
            return c
        cid, name, conversing = c.id, _who(s, c), c.state is State.CONVERSING
    if note.strip():
        save_note(wf.sf, user, c.email, note)
    saved = " Your note is saved." if note.strip() else ""
    if outcome == "booked":
        if wf.booking_of(cid) is not None:
            return f"{name} is already booked for {_local(wf.booking_of(cid)[1])}.{saved}"
        with wf.sf.begin() as s:  # the worker books it: only the worker holds the real calendar
            enqueue(
                s,
                "chat_action",
                {
                    "action": "booking_confirm",
                    "by": user,
                    "contact_id": cid,
                    "starts_at": meeting_at.isoformat(),
                },
            )
        return f"Nice. I'm booking {name} for {_local(meeting_at)}: invite, HubSpot deal, your credit.{saved}"
    if outcome == "talked":
        if not conversing:
            wf.on_call_outcome(cid, "connected")
            return f"Logged. {name} is on hold until you tell me what's next.{saved}"
        wf.take_call(cid, user, talked=True)
        return f"Logged. {name} is yours until you hand it back.{saved}"
    wf.on_call_outcome(cid, outcome)
    if outcome == "stop":
        return f"Logged. Nothing more goes to {name}.{saved}"
    more = "I'll answer by email now." if conversing else "The emails carry on."
    return f"Logged, no answer from {name}. {more}{saved}"


MAX_LESSON = 300


def teach(sf: sessionmaker[Session], settings: Settings, user: str, lesson: str) -> str:
    """A standing instruction about how ALF writes or works. It shapes style and never changes a rule."""
    if not may_act(settings, user):
        return NOT_APPROVER
    lesson = " ".join((lesson or "").split())
    if not lesson:
        return "Tell me what to do differently."
    if len(lesson) > MAX_LESSON:
        return f"Keep it under {MAX_LESSON} characters so I follow it every time."
    with sf.begin() as s:
        if any(n.text.lower() == lesson.lower() for n in team_lessons(s, limit=50)):
            return "I already know that one."
        s.add(Note(text=lesson, by=user, created_at=datetime.now(UTC)))
    return "Got it. I'll write that way from the next reply on."


def forget_lesson(sf: sessionmaker[Session], settings: Settings, user: str, lesson_id: int) -> str:
    if not may_act(settings, user):
        return NOT_APPROVER
    with sf.begin() as s:
        n = s.get(Note, lesson_id)
        if n is None or n.contact_id is not None or n.company_id is not None:
            return f"There is no lesson {lesson_id}."
        s.delete(n)
    return "Forgotten."
