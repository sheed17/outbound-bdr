"""What Claude can ask and say about booked meetings. Plain functions over the database, like mcp_tools:
nothing here sends email or touches a calendar. Recording an outcome only queues a job for the worker."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from bdr.jobs import enqueue
from bdr.mcp_tools import _find, _local, _who
from bdr.meetings import OUTCOMES
from bdr.models import Company, Contact, Meeting
from bdr.states import State

ANSWERS = {"accepted": "accepted", "declined": "declined", "tentative": "maybe"}


def _open_meetings(s: Session) -> list[tuple[Meeting, Contact]]:
    """Every booked meeting nobody has given an outcome for, soonest first."""
    rows = s.execute(
        select(Meeting, Contact)
        .join(Contact, Contact.id == Meeting.contact_id)
        .where(Meeting.status == "booked")
        .order_by(Meeting.starts_at, Meeting.id)
    )
    return [(mt, c) for mt, c in rows]


def upcoming_meetings(session: Session, now: datetime) -> str:
    """Booked meetings still to come, then past ones nobody has recorded as held or a no-show."""
    ahead, unsaid = [], []
    for mt, c in _open_meetings(session):
        line = f"{_local(mt.starts_at)}  {_who(session, c)} ({c.email})"
        if mt.starts_at <= now:
            unsaid.append(f"❓ {line}")
            continue
        bdr = session.get(Company, c.company_id).bdr
        line += f", invite {ANSWERS.get(mt.guest_response or '', 'not answered yet')}"
        line += f", BDR {bdr}" if bdr else ""
        line += ". They unsubscribed: a person decides" if c.state is State.SUPPRESSED else ""
        ahead.append(f"📅 {line}")
    out = ahead or ["No meetings are booked."]
    if unsaid:
        out += ["", "Was it held? Nobody has said yet:", *unsaid]
    return "\n".join(out)


def record_meeting(
    sf: sessionmaker[Session], user: str, about: str, outcome: str, now: datetime | None = None
) -> str:
    """Records that a past meeting was "held" or a "no_show". `about` is an email, a name or a company."""
    outcome = (outcome or "").strip().lower().replace("-", "_").replace(" ", "_")
    if outcome not in OUTCOMES:
        return 'Say "held" or "no_show".'
    if len((about or "").strip()) < 2:
        return "Whose meeting? Give me an email, a name or a company."
    now = now or datetime.now(UTC)
    with sf.begin() as s:
        contacts, companies = _find(s, about)
        people, places = {c.id for c in contacts}, {co.id for co in companies}
        found = [(mt, c) for mt, c in _open_meetings(s) if c.id in people or c.company_id in places]
        past = [(mt, c) for mt, c in found if mt.starts_at <= now]
        if not past:
            if found:
                return f"That meeting is still to come: {_local(found[0][0].starts_at)}."
            return f"No meeting is waiting for an outcome for {about!r}."
        if len(past) > 1:
            return "That matches more than one: " + "; ".join(_who(s, c) for _, c in past) + "."
        mt, c = past[0]
        payload = {"contact_id": c.id, "outcome": outcome, "by": user}
        if not enqueue(s, "record_meeting", payload, dedupe_key=f"record_meeting:{mt.id}"):
            return f"Someone just recorded the meeting with {_who(s, c)}. It shows in a minute."
        if outcome == "held":
            return f"Recorded: the meeting with {_who(s, c)} was held."
        return f"Recorded: {_who(s, c)} was a no-show. ALF is writing a note with two new times."
