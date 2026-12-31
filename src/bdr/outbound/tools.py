"""ALF's outbound day for its MCP server. Plain functions: nothing here emails anyone or starts a sequence.
Outside text (names, titles, notes) is cleaned the same way as in `mcp_tools`."""

from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.clock import PT, add_business_days
from bdr.jobs import enqueue
from bdr.mcp_tools import _clean
from bdr.models import Contact, Suppression
from bdr.outbound.brief import (
    HELD_WORDS,
    _move_words,
    count,
    follow_ups_due,
    morning_brief,
    moves_of,
    started_today,
    why_words,
)
from bdr.outbound.day import account_problems, context
from bdr.outbound.intake import LeadIn, add_lead
from bdr.outbound.priorities import MAX_LEAD_CALLS, morning_list
from bdr.outbound.tables import Lead

MAX_LISTED = 15
LEAD_CALL_GAP_DAYS = 3


def _lead(x: Lead) -> str:
    who = " ".join(y for y in (x.first_name, x.last_name) if y)
    return _clean(f"{x.company_name}{f', {who}' if who else ''}{f' ({x.title})' if x.title else ''}")


def todays_plan(s: Session, now: datetime, settings=None, profile=None) -> str:
    """The whole plan: who ALF started and why, what it tried next, who it's holding and why."""
    settings, profile, today = context(settings, profile, now)
    new, next_people = started_today(s, today)
    lines = [morning_brief(s, now, settings, profile), ""]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.append(f"## {title} ({len(rows)})")
            lines.extend(f"- {r}" for r in rows[:MAX_LISTED])
            if len(rows) > MAX_LISTED:
                lines.append(f"- and {len(rows) - MAX_LISTED} more")

    section("New companies today", [f"{_lead(x)}: {why_words(x) or 'cleared the bar'}" for x in new])
    section("Next person at a company", [f"{_lead(x)}: {_clean(x.why)}" for x in next_people])
    starts = ("second_person", "next_role", "come_back")
    section("Other moves", [_move_words(m) for m in moves_of(s, today) if m["kind"] not in starts])
    if due := follow_ups_due(s, today):
        lines.append(f"Follow-ups still to go today: {count(due, 'person', 'people')}.")
    leads = s.scalars(select(Lead).where(Lead.status.in_(("ready", "held"))).order_by(Lead.id)).all()
    section("Ready, waiting for room", [_lead(x) for x in leads if x.status == "ready"])
    held = [x for x in leads if x.status == "held"]
    research = [x for x in held if "research_only" in (x.why or "")]
    section("Research only, never emailed in the proof", [_lead(x) for x in research])
    section(
        "Held",
        [
            f"{_lead(x)}: "
            + ", ".join(HELD_WORDS.get(w, w.replace("_", " ")) for w in (x.why or "").split(", ") if w)
            for x in held
            if x not in research
        ],
    )
    return "\n".join(lines).strip()


def who_to_call(s: Session, now: datetime, n: int = 5, settings=None, profile=None) -> str:
    calls = morning_list(s, now, min(max(n, 1), 50), settings, profile)
    if not calls:
        return "Nobody to call right now."
    out = []
    for i, p in enumerate(calls, 1):
        title = f", {p.title}" if p.title else ""
        kind = {"direct": " (direct)", "main_line": " (main line)"}.get(p.phone_type, "")
        who = f"lead {p.lead_id}" if p.lead_id else p.email
        reach = f"{p.phone}{kind}" if p.phone else f"no phone yet; {p.email or 'no email either'}"
        out.append(
            f"{i}. {_clean(p.name)}{_clean(title)} at {_clean(p.company)}: {_clean(reach)}\n"
            f"   Why: {_clean('; '.join(p.reasons))}\n   Say: {_clean(p.say)}\n"
            f"   To log it: {_clean(who)}"
        )
    return "\n".join(out)


def add_a_lead(
    sf: sessionmaker[Session],
    user: str,
    company: str,
    first_name: str = "",
    last_name: str = "",
    title: str = "",
    email: str = "",
    phone: str = "",
    domain: str = "",
    note: str = "",
    settings=None,
    profile=None,
) -> str:
    """A lead a rep adds by hand goes to a person at any size: it joins the call list, near the top, and
    never gets a cold sequence."""
    settings, profile, today = context(settings, profile)
    try:
        lead = LeadIn(
            company_name=company,
            domain=domain,
            first_name=first_name,
            last_name=last_name,
            title=title,
            email=email,
            phone=phone,
            note=note,
            decision="verify_on_call",
            source="hand",
            added_by=user,
        )
    except ValidationError as e:
        bad = ", ".join(str(x["loc"][0]).replace("_", " ") for x in e.errors())
        return f"I couldn't save that. Please check: {bad}."
    with sf.begin() as s:
        problems = account_problems(s, lead, today, settings)
        if "opted_out" in problems:
            return f"{_clean(lead.email)} asked us not to write again, so I didn't add them."
        if "do_not_contact" in problems:
            return f"{_clean(company)} asked us not to contact them, so I didn't add anyone."
        if "already_a_contact" in problems:
            return f"I'm already working with {_clean(lead.email)}. Look them up to see where it stands."
        row = add_lead(s, lead)
        if row.status == "started":
            return f"I've already started {_lead(row)}."
        missing = "" if row.phone else " There's no phone number yet, so add one if you have it."
        return f"Added {_lead(row)} to the call list as lead {row.id}. I won't email them.{missing}"


def log_a_call(
    sf: sessionmaker[Session], user: str, who: str, outcome: str, now: datetime, settings=None
) -> str:
    """How a call from `who_to_call` went. `who` is an email or "lead 12"; outcome is no_answer, booked,
    stop, or (for a lead) done."""
    settings, _, today = context(settings, None, now)
    word = who.strip().lower()
    with sf.begin() as s:
        if not word.startswith("lead "):
            c = s.scalars(select(Contact).where(func.lower(Contact.email) == word)).first()
            if c is None:
                return f"I have no contact with the email {_clean(who)}."
            if outcome not in ("no_answer", "booked", "stop"):
                return "The outcome must be no_answer, booked or stop."
            enqueue(s, "chat_action", {"action": f"call_{outcome}", "by": user, "contact_id": c.id})
            return f"Logged: {outcome.replace('_', ' ')} for {_clean(c.first_name)}."
        number = word.removeprefix("lead ").strip()
        lead = s.get(Lead, int(number), with_for_update=True) if number.isdigit() else None
        if lead is None or lead.status not in ("new", "held"):
            return f"I have no open {_clean(who)}."
        if outcome == "no_answer":
            lead.calls += 1
            lead.call_after = add_business_days(now, LEAD_CALL_GAP_DAYS, settings).astimezone(PT).date()
            if lead.calls >= MAX_LEAD_CALLS:
                lead.status, lead.why = "dropped", f"no answer after {MAX_LEAD_CALLS} calls"
                return f"No answer after {MAX_LEAD_CALLS} calls, so {_lead(lead)} is off the list."
            return f"Logged. {_lead(lead)} comes back on {lead.call_after:%A %b %d}."
        if outcome == "stop":
            if lead.email and not s.scalar(select(Suppression.id).where(Suppression.value == lead.email)):
                s.add(Suppression(value=lead.email, scope="email", reason=f"stop by phone, logged by {user}"))
            lead.status, lead.why = "dropped", "stop by phone"
            return f"{_lead(lead)} is off the list for good."
        if outcome in ("booked", "done"):
            lead.status, lead.why = "dropped", f"{outcome}, handled by {user}"
            return f"Logged: {outcome}. {_lead(lead)} is yours from here."
        return "The outcome must be no_answer, booked, stop or done."
