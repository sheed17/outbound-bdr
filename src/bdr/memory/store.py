"""What ALF remembers about an account. Every memory says where it came from, who said it and when.

A newer statement on the same topic replaces the older one; the older row stays as history. Nothing here
decides anything: memory is data, and only code acts on it."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from bdr.db import Base
from bdr.models import Company, Utc, _Row, utcnow

Topic = Literal[
    "contract_end",
    "move_in",
    "check_back",
    "new_budget",
    "just_switched",
    "vendor",
    "setup",
    "team_size",
    "contact_preference",
    "decision_maker",
    "objection",
    "other",
]
Precision = Literal["day", "month", "quarter", "none"]

KINDS = {
    **dict.fromkeys(("contract_end", "move_in", "check_back", "new_budget", "just_switched"), "date"),
    **dict.fromkeys(("contact_preference", "decision_maker"), "person"),
    "objection": "objection",
}  # everything else is a "fact"
DATED = tuple(t for t, kind in KINDS.items() if kind == "date")
PRIVATE_TO_ONE = ("check_back", "contact_preference")  # said by one person about themselves
ADDS_UP = ("objection", "other")  # several can be true at once, so none replaces another
SWITCH_ENDS = ("contract_end", "vendor", "setup")  # a new vendor makes these old


class Memory(_Row, Base):
    __tablename__ = "memories"
    scope: Mapped[str] = mapped_column(String(8))  # "account" | "person" | "team"
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # "date" | "fact" | "person" | "objection"
    topic: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    event_date: Mapped[date | None] = mapped_column(Date)
    date_precision: Mapped[str] = mapped_column(String(8), default="none")
    certainty: Mapped[str] = mapped_column(String(16))  # "stated" | "uncertain"
    can_mention: Mapped[bool] = mapped_column(Boolean, default=False)  # they told us this themselves
    source_type: Mapped[str] = mapped_column(String(16))  # "reply" | "note" | "research" | "correction"
    source_id: Mapped[int | None] = mapped_column(Integer)
    quote: Mapped[str] = mapped_column(Text)
    said_by: Mapped[str] = mapped_column(String(320))  # an email address or a Slack user id
    said_on: Mapped[date] = mapped_column(Date)
    replaced_by: Mapped[int | None] = mapped_column(ForeignKey("memories.id", ondelete="SET NULL"))
    deleted_at: Mapped[datetime | None] = mapped_column(Utc)
    deleted_by: Mapped[str | None] = mapped_column(String(64))


@dataclass(frozen=True)
class MemoryItem:
    company_id: int
    topic: Topic
    text: str
    quote: str
    source_type: str
    source_id: int | None
    said_by: str
    said_on: date
    contact_id: int | None = None  # who said it, even when it is about the whole account
    event_date: date | None = None
    date_precision: Precision = "none"
    certainty: Literal["stated", "uncertain"] = "stated"
    can_mention: bool = False


def one_line(text: str) -> str:
    return " ".join((text or "").split())


def _same(a: str, b: str) -> bool:
    return one_line(a).lower().rstrip(".!") == one_line(b).lower().rstrip(".!")


def live():
    """The filter for memories that are still believed."""
    return Memory.replaced_by.is_(None) & Memory.deleted_at.is_(None)


def remember(session: Session, item: MemoryItem) -> Memory:
    """Stores one fact once. Whatever was said last on a topic is what we believe."""
    session.execute(select(Company.id).where(Company.id == item.company_id).with_for_update())
    q = select(Memory).where(Memory.company_id == item.company_id)
    if item.source_id is not None:  # a retried job, even after someone deleted the memory
        for m in session.scalars(
            q.where(Memory.source_type == item.source_type, Memory.source_id == item.source_id)
        ):
            if m.topic == item.topic and _same(m.text, item.text):
                return m

    personal = item.topic in PRIVATE_TO_ONE and item.contact_id is not None
    about = q.where(live(), Memory.topic == item.topic)
    if personal:  # a note on the whole company covers everyone there
        about = about.where(or_(Memory.contact_id == item.contact_id, Memory.contact_id.is_(None)))
    before = list(session.scalars(about.order_by(Memory.id)))
    for m in before:
        if (m.event_date, m.certainty) == (item.event_date, item.certainty) and _same(m.text, item.text):
            return m

    row = Memory(
        scope="person" if personal else "account",
        kind=KINDS.get(item.topic, "fact"),
        **{**item.__dict__, "text": one_line(item.text), "quote": one_line(item.quote)},
    )
    session.add(row)
    session.flush()

    rivals = [] if item.topic in ADDS_UP else before
    if item.topic == "just_switched" and item.certainty == "stated":
        rivals += session.scalars(q.where(live(), Memory.topic.in_(SWITCH_ENDS)))
    # Two answers in one message ("beans from A, snacks from B") are both true.
    rivals = [m for m in rivals if (m.source_type, m.source_id) != (row.source_type, row.source_id)]
    later = [m for m in rivals if m.topic == item.topic and _outranks(m, item)]
    if item.topic in SWITCH_ENDS:
        later += session.scalars(
            q.where(
                live(),
                Memory.topic == "just_switched",
                Memory.certainty == "stated",
                Memory.said_on > item.said_on,
            )
        )
    if later:  # an old message read late: kept as history only
        row.replaced_by = later[-1].id
    else:
        for m in rivals:
            if m.topic == item.topic or m.said_on <= item.said_on:
                m.replaced_by = row.id
    session.flush()
    return row


def _outranks(m: Memory, item: MemoryItem) -> bool:
    """Said later, or said by a person when the new item is only something we looked up."""
    if (m.source_type == "research") != (item.source_type == "research"):
        return item.source_type == "research"
    return m.said_on > item.said_on


def _current(session: Session, memory_id: int) -> Memory:
    m = session.get(Memory, memory_id)
    while m is not None and m.replaced_by is not None:
        m = session.get(Memory, m.replaced_by)
    if m is None or m.deleted_at is not None:
        raise ValueError(f"no memory {memory_id}")
    return m


def correct(session: Session, memory_id: int, new_text: str, by: str, today: date | None = None) -> Memory:
    """A person's correction always wins. The date stays unless the new text gives another."""
    from bdr.memory.dates import resolve

    old = _current(session, memory_id)
    session.execute(select(Company.id).where(Company.id == old.company_id).with_for_update())
    today = today or utcnow().date()
    when = resolve(new_text, today, old.topic) if old.topic in DATED else None
    row = Memory(
        scope=old.scope,
        company_id=old.company_id,
        contact_id=old.contact_id,
        kind=old.kind,
        topic=old.topic,
        text=one_line(new_text),
        event_date=when.day if when else old.event_date,
        date_precision=when.precision if when else old.date_precision,
        certainty="uncertain" if when and when.vague else "stated",
        can_mention=False,  # a teammate's words, not the prospect's
        source_type="correction",
        source_id=old.id,
        quote=one_line(new_text),
        said_by=by,
        said_on=today,
    )
    session.add(row)
    session.flush()
    old.replaced_by = row.id
    session.flush()
    return row


def forget_memory(session: Session, memory_id: int, by: str) -> None:
    """Forgets a memory and the older versions it replaced."""
    ids = [_current(session, memory_id).id]
    while ids:
        for m in session.scalars(select(Memory).where(Memory.id.in_(ids))):
            m.deleted_at, m.deleted_by = utcnow(), by
        ids = list(
            session.scalars(select(Memory.id).where(Memory.replaced_by.in_(ids), Memory.deleted_at.is_(None)))
        )
    session.flush()
