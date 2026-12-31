"""What ALF says at 8:00 and 17:00, in its own voice. Short, the most important thing first, and at most
one question at the end. Every number is counted from the database when it is said."""

from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bdr.autonomy import level_for
from bdr.clock import is_business_day
from bdr.mcp_tools import _clean
from bdr.models import Company, Contact, ExternalRef, Job, Message
from bdr.outbound.day import context, day_bounds, day_numbers, paused, waiting_companies
from bdr.outbound.priorities import morning_list
from bdr.outbound.tables import Lead, OutboundDay
from bdr.states import State

NAMES_SHOWN = 4
REASON_WORDS = {"comeback": "time to try again", "good_fit": "strong fit"}
HELD_WORDS = {
    "research_only": "research only for now",
    "size_not_confirmed": "size not confirmed",
    "email_not_verified": "no verified email",
    "no_person": "no contact found",
    "no_reason": "no good reason to write yet",
    "owned": "a teammate has the account",
    "resting": "left alone for now",
    "company_closed": "left alone after an opt-out or a booked meeting",
    "goes_to_a_person": "waiting for a call from one of you",
    "already_working_there": "next in line at a company in motion",
}

# The reason to show when a held lead has several.
HELD_FIRST = ("goes_to_a_person", "company_closed", "resting", "already_working_there", "research_only")


def count(n: int, thing: str, plural: str = "") -> str:
    return f"{n} {thing if n == 1 else plural or thing + 's'}"


def names(items: list[str]) -> str:
    """ "A, B and C", or "A, B, C, D and 3 more"."""
    more = len(items) - NAMES_SHOWN
    if more > 0:
        return f"{', '.join(items[:NAMES_SHOWN])} and {more} more"
    return " and ".join([", ".join(items[:-1]), items[-1]]) if len(items) > 1 else "".join(items)


def why_words(lead: Lead) -> str:
    if lead.why == "trigger" and lead.trigger_kind:
        return _clean(lead.trigger_kind).replace("_", " ")
    return REASON_WORDS.get(lead.why or "", "")


def started_today(s: Session, day: date) -> tuple[list[Lead], list[Lead]]:
    """People started today: the first at each new company, and the next person at one in motion."""
    rows = list(
        s.scalars(select(Lead).where(Lead.started_on == day, Lead.status == "started").order_by(Lead.id))
    )
    fresh = {x.company_id for x in rows if x.new_company}
    return [x for x in rows if x.new_company], [
        x for x in rows if not x.new_company and x.company_id not in fresh
    ]


def follow_ups_due(s: Session, day: date) -> int:
    """People whose next sequence email is due on `day`, including anyone back from leave."""
    start, end = day_bounds(day)
    q = select(func.count(Contact.id.distinct())).select_from(Job)
    q = q.join(Contact, Contact.id == Job.payload["contact_id"].as_integer())
    q = q.where(Job.kind.in_(("follow_up", "resume")), Job.status == "pending")
    q = q.where(Job.run_at >= start, Job.run_at < end)
    q = q.where(Contact.state.in_((State.WAITING, State.PAUSED)), Contact.step < Contact.max_step)
    return s.scalar(q)


def moves_of(s: Session, day: date) -> list[dict]:
    row = s.scalars(select(OutboundDay).where(OutboundDay.day == day)).first()
    return row.notes.get("moves", []) if row else []


def needs_you(s: Session) -> str:
    """The one decision ALF needs most, or none. A waiting answer beats a waiting first email."""
    if paused(s):
        return "Sending is paused, so nothing goes out. Should I start again? An admin can resume it."
    waiting = s.scalars(select(Contact).where(Contact.open_decision.is_not(None)).order_by(Contact.id)).all()
    if waiting:
        c = waiting[0]
        what = {
            "booking": "is the time they picked right?",
            "booking_time": "what time did you agree?",
            "owner_handling": "are you still handling this, or should I take it back?",
            "send_unknown": "did my last email reach their inbox? I can't tell.",
        }.get(c.open_decision, "what should I do next?")
        more = f" ({len(waiting) - 1} more after that.)" if len(waiting) > 1 else ""
        return f"One decision for you: {_who(s, c)}: {what}{more}"
    drafts = s.scalars(
        select(Message)
        .where(Message.status == "draft")
        .order_by(Message.answers_message_id.is_(None), Message.id)
    ).all()
    if drafts:
        c = s.get(Contact, drafts[0].contact_id)
        rest = f" and {len(drafts) - 1} more" if len(drafts) > 1 else ""
        return f"One thing for you: can I send my email to {_who(s, c)}{rest}? They're waiting for your OK."
    return ""


def _who(s: Session, c: Contact) -> str:
    return f"{_clean(c.first_name)} at {_clean(s.get(Company, c.company_id).name)}"


def morning_brief(s: Session, now: datetime, settings=None, profile=None) -> str:
    settings, profile, today = context(settings, profile, now)
    if not is_business_day(today, settings):
        return "It's a day off, so I'm not starting anyone. Replies still get read."
    calls = morning_list(s, now, settings.calls_per_day, settings, profile)
    new, next_people = started_today(s, today)
    due = follow_ups_due(s, today)
    lines = []
    if calls:
        top = calls[0]
        number = f", {_clean(top.phone)}" if top.phone else ""
        lead = f"Call {_clean(top.name)} at {_clean(top.company)} first{number}: {top.reasons[0]}."
        lines.append(lead if top.waiting else f"Morning. {lead}")
    else:
        lines.append("Morning. No calls for you yet; I'll line them up as emails land.")
    if new:
        listed = names([f"{_clean(x.company_name)}{f' ({w})' if (w := why_words(x)) else ''}" for x in new])
        lines.append(f"I'm starting {count(len(new), 'new company', 'new companies')} today: {listed}.")
    elif paused(s):
        lines.append("I'm not starting anyone new while sending is paused.")
    elif waiting := waiting_companies(s):
        lines.append(f"No new companies today: the inboxes are full, and {waiting} more are ready to go.")
    else:
        lines.append("No new companies today: nobody new clears the bar.")
    if new and (waiting := waiting_companies(s)):
        lines.append(f"{waiting} more cleared the bar and go first when there's room.")
    for x in next_people[:2]:
        lines.append(f"Trying {_clean(x.first_name)} at {_clean(x.company_name)} next: {_clean(x.why)}.")
    if len(next_people) > 2:
        lines.append(f"Trying {len(next_people) - 2} more new people at companies that went quiet.")
    if due:
        lines.append(f"Following up with {count(due, 'person', 'people')}.")
    if len(calls) > 1:
        lines.append(f"{len(calls)} calls are lined up, best first. Ask me for the list.")
    ask = needs_you(s)
    if not ask and (new or next_people) and level_for(settings, "first_email") == "approve":
        ask = "One thing for you: today's first emails need your OK. They're coming to this channel now."
    return "\n".join([*lines, ask or "Nothing needed from you."])


def evening_recap(s: Session, now: datetime, settings=None, profile=None) -> str:
    settings, profile, today = context(settings, profile, now)
    n = day_numbers(s, today)
    lines = []
    if n.booked:
        lines.append(f"{count(n.booked, 'meeting')} booked today: {names(_booked_names(s, today))}.")
    hot = [p for p in morning_list(s, now, settings.calls_per_day, settings, profile) if p.waiting]
    if hot and not n.booked:
        lines.append(f"{_clean(hot[0].name)} at {_clean(hot[0].company)} is still waiting for a call.")
    emails = [
        count(n.first_emails, "first email"),
        count(n.follow_ups, "follow-up"),
        count(n.answers, "answer"),
    ]
    lines.append(
        f"Today: {count(n.started, 'company', 'companies')} started, {count(n.sent, 'email')} sent "
        f"({', '.join(emails)}), {count(n.replies, 'reply', 'replies')}, {count(n.booked, 'meeting')} booked."
    )
    before = s.scalars(select(OutboundDay).where(OutboundDay.day < today).order_by(OutboundDay.day.desc()))
    told = row.notes.get("moves", []) if (row := before.first()) else []
    lines += [_move_words(m) for m in moves_of(s, today) if m not in told][:3]
    held = held_reasons(s)
    if held:
        lines.append(f"Held {sum(held.values())}: {names([f'{k} ({v})' for k, v in held.items()])}.")
    tomorrow = today + timedelta(days=1)
    while not is_business_day(tomorrow, settings):
        tomorrow += timedelta(days=1)
    ready = waiting_companies(s)
    plans = [f"{count(d, 'follow-up')}" for d in [follow_ups_due(s, tomorrow)] if d]
    if ready:
        plans.append(f"start the {count(ready, 'company', 'companies')} already cleared, as room allows")
    lines.append(f"{tomorrow:%A}: {', then '.join(plans) if plans else 'I look for new companies first'}.")
    ask = needs_you(s)
    return "\n".join([*lines, *([ask] if ask else [])])


def _booked_names(s: Session, day: date) -> list[str]:
    start, end = day_bounds(day)
    q = select(ExternalRef).where(ExternalRef.key.like("crm_deal:%")).order_by(ExternalRef.id)
    rows = s.scalars(q.where(ExternalRef.created_at >= start, ExternalRef.created_at < end))
    return [_who(s, s.get(Contact, int(r.key.split(":")[1]))) for r in rows]


def _move_words(m: dict) -> str:
    company, why = _clean(m["company"]), _clean(m["why"])
    who = f"{_clean(m['person'])}" if m.get("person") else "someone new"
    return {
        "call_main_line": f"{company}: {why}, so the front desk is on the call list.",
        "rest": f"{company}: {why}. I'm leaving them alone for 90 days.",
        "find_person": f"{company}: {why}. I need another person there to write to.",
    }.get(m["kind"], f"{company}: {why}, so I started {who}.")


def held_reasons(s: Session) -> dict[str, int]:
    """Each held lead once, under its first reason."""
    out: dict[str, int] = {}
    for why in s.scalars(select(Lead.why).where(Lead.status == "held").order_by(Lead.id)):
        codes = (why or "").split(", ")
        code = next((c for c in HELD_FIRST if c in codes), codes[0])
        words = HELD_WORDS.get(code, code.replace("_", " "))
        out[words] = out.get(words, 0) + 1
    return dict(sorted(out.items(), key=lambda x: -x[1]))
