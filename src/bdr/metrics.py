"""How ALF is doing: the funnel, calls, speed and model spend, counted from what is already stored.

What the numbers mean:
- Contacts are counted, never emails. A contact counts once per stage in a period.
- A stage counts in the period it happened in. A rate uses only people emailed in that same period, so a
  late reply to last month's email is counted but never inflates a rate.
- A meeting is booked once its time is confirmed. Whether it was held is only in HubSpot.
- Nothing stored marks a contact as a test, so none are left out. In proof mode the report says that every
  recipient is a test inbox. Contacts removed by `demo-reset` are gone from every count.
- Opens are not counted, and pipeline value is never estimated."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Literal

from sqlalchemy import Integer, and_, cast, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from bdr.clock import PT
from bdr.config import Settings, get_settings
from bdr.learning import edits_and_rejections, suggest_lessons
from bdr.models import AgentRun, Approval, CallTask, Contact, ExternalRef, Job, Message, Suppression, Trigger
from bdr.workflow import CONFIDENCE_FLOOR

By = Literal["trigger", "title", "template", "inbox"]
GROUPINGS = ("trigger", "title", "template", "inbox")
STAGES = ("started", "emailed", "replied", "interested", "meetings", "deals", "opted_out", "bounced")
INTERESTED = ("meeting", "question", "objection", "referral")
NOT_A_REPLY = ("auto_reply", "out_of_office", "unmatched", "from_suppressed")
ENOUGH = 100  # contacts (or calls) before a rate means anything
WEEK = timedelta(days=7)
LOOK_BACK = timedelta(days=90)
SLOW_MINUTES = 60
BOUNCE_LIMIT = 0.02  # with at least 2 bounces: the pilot's own stop rule (plan 4, Task 9)

# The first match wins, so a job function beats a seniority: "VP People" is people.
TITLE_GROUPS = (
    ("office or workplace", r"\boffice (\w+ )?(manage|lead|coordinat|admin|operation)|\bworkplace\b"),
    ("assistant or chief of staff", r"\bassistant\b|\bchief of staff\b|\badministrator\b|^\W*ea\b"),
    ("facilities or real estate", r"\bfacilit|\breal estate\b"),
    ("people or HR", r"\bpeople\b|\bhr\b|\bhuman resources\b|\bculture\b|\btalent\b"),
    ("events or reception", r"\bevents?\b|\breception"),
    ("procurement or finance", r"\bprocure|\bpurchas|\bfinanc|\baccount(ing|ant)\b|\bcfo\b"),
    ("operations", r"\boperati|\bcoo\b"),
    (
        "engineering, sales, marketing or legal",
        r"\bengineer|\bsales\b|\bmarketing\b|\blegal\b|\bcounsel\b|\bcto\b",
    ),
    ("executive", r"\bchief\b|\bceo\b|\bfounder\b|\bpresident\b|\bvp\b|\bdirector\b|\bowner\b|\bpartner\b"),
)  # fmt: skip


def rate(n: int, of: int) -> str:
    """A percentage with its counts, or just the counts when there are too few to trust."""
    if not of:
        return "nobody emailed yet"
    return f"{n / of:.1%} ({n} of {of})" if of >= ENOUGH else f"{n} of {of}, too early for a rate"


@dataclass
class Row:
    """One line of the funnel. `of_emailed` holds, per stage, how many were also emailed in the period."""

    key: str
    started: int = 0
    emailed: int = 0
    replied: int = 0
    interested: int = 0
    meetings: int = 0
    deals: int = 0
    opted_out: int = 0
    bounced: int = 0
    of_emailed: dict[str, int] = field(default_factory=dict)

    def rate(self, stage: str) -> str:
        return rate(self.of_emailed.get(stage, 0), self.emailed)


@dataclass
class CallRow:
    reason: str
    made: int = 0
    unanswered: int = 0
    conversations: int = 0
    meetings: int = 0


@dataclass(frozen=True)
class Speed:
    """Clock minutes (nights included) from a first interested reply to the first thing a person did."""

    minutes: list[int]
    by_alf: int  # ALF answered by itself and no person has acted
    waiting: list[int]  # nobody has acted; minutes so far

    @property
    def median(self) -> float | None:
        return median(self.minutes) if self.minutes else None


@dataclass(frozen=True)
class Spend:
    """Model spend only: data and sending costs are not recorded."""

    usd: float
    meetings: int

    @property
    def per_meeting(self) -> float | None:
        return self.usd / self.meetings if self.meetings else None


# ------------------------------------------------------------------ the funnel


def _is_reply():
    return and_(
        Message.direction == "in", Message.category.is_not(None), Message.category.not_in(NOT_A_REPLY)
    )


def _is_interest():
    """Interest ALF was sure of. A reading below the floor went to a person as unclear."""
    sure = func.coalesce(Message.read["confidence"].as_float(), 1.0) >= CONFIDENCE_FLOOR
    return and_(Message.direction == "in", Message.category.in_(INTERESTED), sure)


def _is_sequence_email():
    return and_(
        Message.direction == "out",
        Message.answers_message_id.is_(None),
        Message.sent_at.is_not(None),
        Message.status == "sent",
    )


def _start_times():
    """When ALF first drafted email 1 to each contact."""
    return (
        select(Message.contact_id, func.min(Message.created_at).label("at"))
        .where(Message.direction == "out", Message.step == 1, Message.answers_message_id.is_(None))
        .group_by(Message.contact_id)
    )


def _events(s: Session, since: datetime, until: datetime) -> dict[str, list[tuple[int, datetime]]]:
    """(contact, when) for each stage, one query per stage."""

    def within(column):
        return and_(column >= since, column < until)

    first = _start_times().subquery()
    booked_id = cast(func.split_part(Job.dedupe_key, ":", 3), Integer)
    deal_id = cast(func.split_part(ExternalRef.key, ":", 2), Integer)
    is_deal = and_(ExternalRef.key.like("crm\\_deal:%"), within(ExternalRef.created_at))
    log_line = aliased(Job)
    logged = exists().where(
        log_line.dedupe_key == func.replace(ExternalRef.key, "crm_deal:", "chat_log:booked:")
    )
    email = func.lower(Contact.email)
    queries = {
        "started": select(first.c.contact_id, first.c.at).where(within(first.c.at)),
        "emailed": select(Message.contact_id, Message.sent_at).where(
            _is_sequence_email(), within(Message.sent_at)
        ),
        "replied": select(Message.contact_id, Message.created_at).where(
            _is_reply(), within(Message.created_at)
        ),
        "interested": select(Message.contact_id, Message.created_at).where(
            _is_interest(), within(Message.created_at)
        ),
        # The booking's log line is written once, when its time is confirmed. Bookings from before the log
        # existed have only their deal.
        "meetings": select(booked_id, Job.created_at)
        .where(Job.kind == "chat_log", Job.dedupe_key.like("chat\\_log:booked:%"), within(Job.created_at))
        .union_all(select(deal_id, ExternalRef.created_at).where(is_deal, ~logged)),
        "deals": select(deal_id, ExternalRef.created_at).where(is_deal),
        "opted_out": select(Contact.id, Suppression.created_at)
        .join(
            Suppression,
            or_(
                and_(Suppression.scope == "email", func.lower(Suppression.value) == email),
                and_(
                    Suppression.scope == "domain",
                    func.lower(Suppression.value) == func.split_part(email, "@", 2),
                ),
            ),
        )
        .where(
            within(Suppression.created_at),
            exists().where(
                Message.contact_id == Contact.id,
                _is_sequence_email(),
                Message.sent_at <= Suppression.created_at,
            ),
        ),
        "bounced": select(Message.contact_id, Job.created_at)
        .join(Message, Job.dedupe_key == func.concat("bounce:", Message.id))
        .where(Job.kind == "alert", within(Job.created_at)),
    }
    return {stage: [(cid, at) for cid, at in s.execute(q)] for stage, q in queries.items()}


def title_group(title: str | None) -> str:
    """The job function, in the groups the team already counts by."""
    if not (title or "").strip():
        return "no title"
    return next((name for name, words in TITLE_GROUPS if re.search(words, title, re.I)), "other")


def _keys(s: Session, by: By | None, contacts: dict[int, Contact]):
    """A function (contact id, when) -> the group that event belongs to."""
    if by is None:
        return lambda cid, at: "all"
    if by == "title":
        return lambda cid, at: title_group(contacts[cid].title)
    if by == "inbox":
        return lambda cid, at: contacts[cid].sender or "no inbox yet"
    if by == "template":
        sent = defaultdict(list)
        for cid, at, template in s.execute(
            select(Message.contact_id, Message.sent_at, Message.template)
            .where(_is_sequence_email(), Message.contact_id.in_(contacts))
            .order_by(Message.sent_at, Message.id)
        ):
            sent[cid].append((at, template or "no template"))
        return lambda cid, at: next((t for x, t in reversed(sent[cid]) if x <= at), "not emailed yet")

    started = dict(s.execute(_start_times().where(Message.contact_id.in_(contacts))).all())
    triggers = defaultdict(list)
    for t in s.scalars(  # the writer's own order, so this is the trigger it wrote from
        select(Trigger)
        .where(Trigger.company_id.in_({c.company_id for c in contacts.values()}))
        .order_by(Trigger.occurred_on.desc(), Trigger.id)
    ):
        triggers[t.company_id].append(t)

    def trigger_of(cid: int, at: datetime) -> str:
        """The trigger that started this contact. One found later gets no credit."""
        start = started.get(cid, at)
        known = (t.kind for t in triggers[contacts[cid].company_id] if t.created_at <= start)
        return next(known, "no trigger")

    return trigger_of


def funnel(session: Session, since: datetime, until: datetime, by: By | None = None) -> list[Row]:
    """Contacts reaching each stage in the period, best group first. Without `by`, one row called "all".

    By template, someone who got two emails counts as emailed under both; a reply, meeting or opt-out
    belongs to the last email they had before it, and "started" stays 0 (nothing was sent yet)."""
    if by is not None and by not in GROUPINGS:
        raise ValueError(f"group by one of {', '.join(GROUPINGS)}")
    events = _events(session, since, until)
    ids = {cid for found in events.values() for cid, _ in found}
    contacts = {c.id: c for c in session.scalars(select(Contact).where(Contact.id.in_(ids)))}
    key_of = _keys(session, by, contacts)
    people: dict[str, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    if by is None:
        people["all"]  # an empty period is a row of zeros, not a missing row
    for stage, found in events.items():
        for cid, at in found:
            if cid in contacts:
                key = key_of(cid, at)
                if by == "template" and stage == "started":
                    continue  # the draft was not sent yet, so no template has this person
                people[key][stage].add(cid)
    rows = [
        Row(
            key=key,
            **{stage: len(found[stage]) for stage in STAGES},
            of_emailed={stage: len(found[stage] & found["emailed"]) for stage in STAGES},
        )
        for key, found in people.items()
    ]
    return sorted(rows, key=lambda r: (-r.meetings, -r.interested, -r.replied, -r.emailed, r.key))


# ------------------------------------------------------------------ calls, speed and spend


def calls(session: Session, since: datetime, until: datetime) -> list[CallRow]:
    """Calls people logged in the period, by why the call was made. Most calls first."""
    closed = aliased(Job)
    called_at = func.coalesce(closed.created_at, CallTask.created_at)
    # A meeting booked by email also closes an open call task as "booked", though nobody called. A call that
    # booked leaves its own mark: a card asking for the time, or a booking with no person named on it.
    by_phone = exists().where(
        Job.payload["contact_id"].as_integer() == CallTask.contact_id,
        or_(
            and_(Job.kind == "booking_card", Job.payload["starts_at"].as_string().is_(None)),
            and_(Job.kind.in_(("crm_deal", "calendar_book")), Job.payload["by"].as_string() == ""),
        ),
    )
    rows: dict[str, CallRow] = {}
    for reason, outcome, n in session.execute(
        select(CallTask.reason, CallTask.outcome, func.count())
        .outerjoin(closed, closed.dedupe_key == func.concat("crm_task_done:", CallTask.id))
        .where(
            CallTask.status == "done",
            CallTask.outcome.is_not(None),
            called_at >= since,
            called_at < until,
            or_(CallTask.outcome != "booked", by_phone),
        )
        .group_by(CallTask.reason, CallTask.outcome)
    ):
        row = rows.setdefault(reason, CallRow(reason))
        row.made += n
        if outcome == "no_answer":
            row.unanswered += n
        else:  # connected, booked, or told us to stop: they picked up
            row.conversations += n
        if outcome == "booked":
            row.meetings += n
    return sorted(rows.values(), key=lambda r: (-r.made, r.reason))


def calls_line(c: CallRow) -> str:
    """Counts by why the call was made, with rates per 100 calls once there are 100."""
    line = (
        f"Calls, {words(c.reason)}: {c.made} made, {c.unanswered} unanswered, "
        f"{c.conversations} answered, {meetings(c.meetings)}"
    )
    if c.made < ENOUGH:
        return f"{line} (too early for rates)"
    each = (f"{getattr(c, x) / c.made * 100:.0f}" for x in ("unanswered", "conversations", "meetings"))
    return "{} (per 100 calls: {} unanswered, {} answered, {} meetings)".format(line, *each)


def _all_calls(rows: list[CallRow]) -> CallRow:
    total = CallRow("all")
    for r in rows:
        for name in ("made", "unanswered", "conversations", "meetings"):
            setattr(total, name, getattr(total, name) + getattr(r, name))
    return total


def speed_to_human(session: Session, since: datetime, until: datetime) -> Speed:
    """How fast a person acts on a first interested reply: a draft approved, edited, rejected or taken
    over, or any button pressed for that contact (a call logged, "I've got it", a meeting confirmed)."""
    replies = dict(
        session.execute(
            select(Message.contact_id, func.min(Message.created_at))
            .where(_is_interest(), Message.created_at >= since, Message.created_at < until)
            .where(Message.contact_id.is_not(None))
            .group_by(Message.contact_id)
        ).all()
    )
    human, alf = defaultdict(list), set()
    for cid, at, by in session.execute(
        select(Message.contact_id, Approval.created_at, Approval.decided_by)
        .join(Message, Message.id == Approval.message_id)
        .where(Message.contact_id.in_(replies), Message.answers_message_id.is_not(None))
        .where(Approval.created_at >= since, Approval.created_at < until)
    ):
        if at < replies[cid]:
            continue
        if by == "auto":
            alf.add(cid)
        else:
            human[cid].append(at)
    clicked = Job.payload["contact_id"].as_integer()
    for cid, at in session.execute(
        select(clicked, Job.created_at).where(
            Job.kind == "chat_action",
            clicked.in_(replies),
            Job.created_at >= since,
            Job.created_at < until,
        )
    ):
        if at >= replies[cid]:
            human[cid].append(at)

    def minutes(cid: int, end: datetime) -> int:
        return int((end - replies[cid]).total_seconds() // 60)

    return Speed(
        minutes=sorted(minutes(cid, min(ats)) for cid, ats in human.items()),
        by_alf=len(alf - human.keys()),
        waiting=sorted(minutes(cid, until) for cid in replies.keys() - human.keys() - alf),
    )


def _model_usd(session: Session, since: datetime, until: datetime) -> float:
    return session.scalar(
        select(func.coalesce(func.sum(AgentRun.cost_usd), 0)).where(
            AgentRun.created_at >= since, AgentRun.created_at < until
        )
    )


def spend(session: Session, since: datetime, until: datetime) -> Spend:
    (row,) = funnel(session, since, until)
    return Spend(_model_usd(session, since, until), row.meetings)


# ------------------------------------------------------------------ in words


def words(key: str) -> str:
    return " ".join(key.replace("_", " ").split())


def people(n: int) -> str:
    return f"{n} {'person' if n == 1 else 'people'}"


def meetings(n: int) -> str:
    return f"{n} meeting{'' if n == 1 else 's'}"


def proof_note(settings: Settings | None) -> str:
    mode = (settings or get_settings()).mode
    return "Proof run: everyone here is our own test inbox, not a prospect." if mode == "proof" else ""


def speed_line(speed: Speed) -> str:
    if not (speed.minutes or speed.waiting or speed.by_alf):
        return "First human action on an interested reply: no interested replies."
    parts = []
    if speed.minutes:
        parts.append(f"{speed.median:.0f} minutes (median of {len(speed.minutes)})")
    if speed.by_alf:
        parts.append(f"{speed.by_alf} answered by ALF alone")
    if speed.waiting:
        parts.append(f"{len(speed.waiting)} still waiting")
    return f"First human action on an interested reply: {', '.join(parts)}."


def spend_line(spent: Spend) -> str:
    each = f", ${spent.per_meeting:.2f} per meeting booked" if spent.meetings else ""
    return f"Model spend: ${spent.usd:.2f}{each}."


def _worked(rows: list[Row]) -> str:
    best = next((r for r in rows if r.meetings or r.interested), None)
    if best is None:
        return "nothing to point to yet."
    return (
        f"{words(best.key)}: {meetings(best.meetings)} and {best.interested} interested "
        f"from {people(best.emailed)} emailed."
    )


def _did_not_work(rows: list[Row], called: CallRow) -> str:
    cold = [r for r in rows if r.emailed and not r.interested and not r.meetings]
    if cold:
        worst = max(cold, key=lambda r: r.emailed)
        early = " Too early to drop it." if worst.emailed < ENOUGH else ""
        return f"{words(worst.key)}: {people(worst.emailed)} emailed, nobody interested.{early}"
    if called.unanswered:
        return f"{called.unanswered} of {called.made} calls went unanswered."
    return "nothing stands out."


def one_change(session: Session, since: datetime, until: datetime, week: Row, speed: Speed) -> str:
    """The single most useful change, with its evidence. The most damaging problem comes first."""
    if week.bounced >= 2 and week.bounced > BOUNCE_LIMIT * week.emailed:
        return (
            f"check addresses before sending. {week.bounced} of {week.emailed} people's emails bounced, "
            "which hurts every later email."
        )
    waits = speed.minutes + speed.waiting
    slow = [m for m in waits if m > SLOW_MINUTES]
    if slow and len(slow) * 2 >= len(waits):
        return (
            f"call interested people within an hour. {len(slow)} of {len(waits)} waited longer, "
            "and they are the likeliest to book."
        )
    if not week.emailed:
        drafts = session.scalar(select(func.count()).select_from(Message).where(Message.status == "draft"))
        if drafts:
            verb = "is" if drafts == 1 else "are"
            return f"approve the waiting drafts. {drafts} {verb} waiting and nobody was emailed."
        return "start more people. Nobody was emailed, so there is nothing to learn from yet."
    late = session.scalar(
        select(func.count())
        .select_from(CallTask)
        .where(CallTask.status == "open", CallTask.due_at < until - timedelta(days=1))
    )
    if late:
        return (
            f"make the calls that are waiting. {late} are over a day late, and calls book the most meetings."
        )
    if lessons := suggest_lessons(edits_and_rejections(session, until - LOOK_BACK)):
        return f"the drafts. {_short(lessons[0].text)}"
    rows = [r for r in funnel(session, until - LOOK_BACK, until, "trigger") if r.emailed >= ENOUGH]
    if rows and rows[0].interested and not rows[-1].interested:
        best, worst = rows[0], rows[-1]
        return (
            f"move effort from {words(worst.key)} to {words(best.key)}. In 90 days, "
            f"{best.interested} of {best.emailed} were interested against 0 of {worst.emailed}."
        )
    return (
        f"nothing yet. {people(week.emailed)} emailed shows no clear problem; keep going and compare again."
    )


def _short(text: str, limit: int = 30) -> str:
    """Long evidence is cut in the middle, so the count at the end always stays."""
    parts = text.split()
    return text if len(parts) <= limit else " ".join([*parts[: limit - 6], "...", *parts[-5:]])


def weekly_report(session: Session, now: datetime, settings: Settings | None = None) -> str:
    """The last 7 days against the 7 before, under 200 words, for a VP of Sales."""
    since = now - WEEK
    (week,), (last,) = funnel(session, since, now), funnel(session, since - WEEK, since)
    triggers = funnel(session, since, now, "trigger")
    called, before = (_all_calls(calls(session, a, b)) for a, b in ((since, now), (since - WEEK, since)))
    speed = speed_to_human(session, since, now)

    def against(label: str, stage: str) -> str:
        return f"{label}: {getattr(week, stage)} (last week {getattr(last, stage)})"

    start, end = (d.astimezone(PT) for d in (since, now))
    lines = [
        f"ALF's week, {start:%b} {start.day} to {end:%b} {end.day}",
        proof_note(settings),
        f"{against('Meetings booked', 'meetings')}. {against('Interested', 'interested')}. "
        f"{against('Replied', 'replied')}. {against('Emailed', 'emailed')}.",
        f"Opted out: {week.opted_out}. Bounced: {week.bounced}.",
        f"Calls: {called.made} (last week {before.made}), {called.conversations} answered, "
        f"{called.meetings} booked a meeting.",
        speed_line(speed),
        f"What worked: {_worked(triggers)}",
        f"What didn't: {_did_not_work(triggers, called)}",
        f"Change one thing: {one_change(session, since, now, week, speed)}",
        f"{spend_line(Spend(_model_usd(session, since, now), week.meetings))} "
        "Pipeline value and meetings held: see HubSpot.",
    ]
    return "\n".join(x for x in lines if x)
