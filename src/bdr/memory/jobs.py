"""Memory's two jobs: `remember` reads one reply or note, `comebacks` runs each business morning. They are
separate from the workflow's jobs, so when they fail, replies and sending carry on."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from bdr.clock import PT, is_business_day
from bdr.company import load_company
from bdr.config import Settings
from bdr.jobs import Handler, enqueue
from bdr.memory.comebacks import RUN_AT, cancel_stale, schedule_comebacks
from bdr.memory.extract import Extractor, Source, check
from bdr.memory.store import remember
from bdr.models import Company, Contact, Message, Note
from bdr.rules import new_text, strip_ours

NOTHING_TO_LEARN = ("unsubscribe", "sensitive", "auto_reply", "from_suppressed")


def memory_handlers(
    session_factory: sessionmaker[Session],
    extractor: Extractor,
    settings: Settings,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Handler]:
    """The handlers to register in the worker. Also schedules the next morning run, once."""
    now = clock or (lambda: datetime.now(UTC))
    company = load_company(settings.company)

    def h_remember(p: dict) -> None:
        with session_factory() as s:
            source = _source(s, p, company)
        if source is None:
            return
        items = check(extractor.extract(source), source)
        with session_factory.begin() as s:
            if s.get(Company, source.company_id) is None:
                return
            for item in items:
                remember(s, item)
            cancel_stale(s)

    def h_comebacks(p: dict) -> None:
        # A worker that was down runs this late: use the real day, and don't replay the missed ones.
        today = max(date.fromisoformat(p["day"]), now().astimezone(PT).date())
        with session_factory.begin() as s:
            _schedule(s, _next_day(today, settings))
        if is_business_day(today, settings):
            with session_factory.begin() as s:
                schedule_comebacks(s, today, settings)

    local = now().astimezone(PT)
    first = local.date() - timedelta(days=1 if local.time() < RUN_AT else 0)
    with session_factory.begin() as s:
        _schedule(s, _next_day(first, settings))
    return {"remember": h_remember, "comebacks": h_comebacks}


def _next_day(after: date, settings: Settings) -> date:
    day = after + timedelta(days=1)
    while not is_business_day(day, settings):
        day += timedelta(days=1)
    return day


def _schedule(s: Session, day: date) -> None:
    run_at = datetime.combine(day, RUN_AT, PT)
    enqueue(s, "comebacks", {"day": day.isoformat()}, run_at=run_at, dedupe_key=f"comebacks:{day}")


def _source(s: Session, p: dict, company) -> Source | None:
    """The stored reply or note as something to read. None when there is nothing to learn from it."""
    reply = p["source_type"] == "reply"
    row = s.get(Message if reply else Note, p["source_id"])
    if row is None or (reply and row.category in NOTHING_TO_LEARN):
        return None
    if not reply and not (row.contact_id or row.company_id):
        return None  # a style lesson for the whole team
    c = s.get(Contact, row.contact_id) if row.contact_id else None
    co = s.get(Company, c.company_id if c else row.company_id)
    text = strip_ours(new_text(row.body or ""), company) if reply else row.text
    if co is None or not text.strip():
        return None
    sure = p.get("sure_who", True)
    return Source(
        source_type=p["source_type"],
        source_id=row.id,
        text=text,
        company_id=co.id,
        company_name=co.name,
        contact_id=c.id if c and sure else None,
        contact_name=" ".join(x for x in (c.first_name, c.last_name) if x) if c and sure else "",
        said_by=p["said_by"] if reply else row.by,
        said_on=row.created_at.astimezone(PT).date(),
        sure_who=sure,
    )
