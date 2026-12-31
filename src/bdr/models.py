"""Tables. Times are stored in UTC."""

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bdr.db import Base
from bdr.states import State

Json = JSON().with_variant(JSONB(), "postgresql")
Utc = DateTime(timezone=True)


def utcnow() -> datetime:
    return datetime.now(UTC)


class _Row:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(Utc, default=utcnow, server_default=text("now()"))


class Company(_Row, Base):
    __tablename__ = "companies"
    name: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str | None] = mapped_column(String(200), index=True)
    city: Mapped[str | None] = mapped_column(String(100))
    hubspot_id: Mapped[str | None] = mapped_column(String(64))
    tier: Mapped[str] = mapped_column(String(16), default="standard")  # "top" | "standard"
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    rest_until: Mapped[date | None] = mapped_column(
        Date
    )  # after a firm no, nobody here is emailed until then
    sender: Mapped[str | None] = mapped_column(String(320))  # everyone here hears from this one inbox
    bdr: Mapped[str | None] = mapped_column(String(200))  # the BDR credited here, who gets its hand-offs


class Trigger(_Row, Base):
    __tablename__ = "triggers"
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    kind: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    occurred_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)


class Contact(_Row, Base):
    __tablename__ = "contacts"
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    title: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320), unique=True)
    phone: Mapped[str | None] = mapped_column(String(40))
    phone_type: Mapped[str | None] = mapped_column(String(20))
    do_not_call: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[State] = mapped_column(
        Enum(State, native_enum=False, length=32, values_callable=lambda e: [m.value for m in e]),
        default=State.READY,
    )
    state_reason: Mapped[str | None] = mapped_column(Text)
    step: Mapped[int] = mapped_column(Integer, default=0)
    max_step: Mapped[int] = mapped_column(Integer, default=4)
    role: Mapped[str] = mapped_column(String(8), default="main")  # "main" | "side"
    sequence_no: Mapped[int] = mapped_column(Integer, default=1)
    resume_at: Mapped[datetime | None] = mapped_column(Utc)
    hubspot_id: Mapped[str | None] = mapped_column(String(64))
    open_decision: Mapped[str | None] = mapped_column(String(32))  # a card is waiting on a person
    soft_nos: Mapped[int] = mapped_column(Integer, default=0)
    sender: Mapped[str | None] = mapped_column(String(320))  # the inbox this contact hears from, for life


MESSAGE_STATUSES = ("draft", "approved", "sending", "queued", "sent", "cancelled", "received", "needs_human")


class Message(_Row, Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index(
            "uq_messages_idempotency_live",
            "idempotency_key",
            unique=True,
            postgresql_where=text("status <> 'cancelled'"),
        ),
    )
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"), index=True)
    direction: Mapped[str] = mapped_column(String(4))  # "out" | "in"
    step: Mapped[int | None] = mapped_column(Integer)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    cc: Mapped[list[str]] = mapped_column(Json, default=list)
    status: Mapped[str] = mapped_column(String(16))
    provider_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    thread_ref: Mapped[str | None] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(32))
    answers_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))
    expires_at: Mapped[datetime | None] = mapped_column(Utc)
    sent_at: Mapped[datetime | None] = mapped_column(Utc)
    read: Mapped[dict[str, Any] | None] = mapped_column(Json)  # the reply reader's result, for inbound mail
    template: Mapped[str | None] = mapped_column(String(64))  # e.g. "john-1a@v1": the approved wording used
    sender: Mapped[str | None] = mapped_column(String(320), index=True)  # the inbox it went out from
    rfc822_id: Mapped[str | None] = mapped_column(String(400))  # the email's own Message-ID header
    dispatched_at: Mapped[datetime | None] = mapped_column(Utc)  # handed to the mailer; counts to the cap
    book_at: Mapped[datetime | None] = mapped_column(Utc)  # a reply that books this time: invite first


class Meeting(_Row, Base):
    """One booked meeting: one calendar event. Moving it keeps the row; booking again after it was lost
    makes the next `round`, still under the same deal."""

    __tablename__ = "meetings"
    __table_args__ = (UniqueConstraint("contact_id", "sequence_no", "round", name="uq_meetings_round"),)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id"), index=True)
    sequence_no: Mapped[int] = mapped_column(Integer)
    round: Mapped[int] = mapped_column(Integer, default=1)
    event_id: Mapped[str | None] = mapped_column(String(200))  # None: no calendar, a person made the invite
    starts_at: Mapped[datetime] = mapped_column(Utc, index=True)
    status: Mapped[str] = mapped_column(String(16), default="booked")
    # booked | done (see meeting_outcome) | cancelled | declined | deleted
    meeting_outcome: Mapped[str | None] = mapped_column(String(16))  # "held" | "no_show"
    outcome_by: Mapped[str | None] = mapped_column(String(64))
    outcome_at: Mapped[datetime | None] = mapped_column(Utc)
    guest_response: Mapped[str | None] = mapped_column(String(16))  # as last seen, so news is told once
    ae_response: Mapped[str | None] = mapped_column(String(16))


class CallTask(_Row, Base):
    __tablename__ = "call_tasks"
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id"), index=True)
    reason: Mapped[str] = mapped_column(String(32))
    brief: Mapped[str] = mapped_column(Text, default="")
    due_at: Mapped[datetime] = mapped_column(Utc)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | done
    outcome: Mapped[str | None] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(64))
    sequence_no: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1")
    )  # unanswered calls are counted per sequence


class Approval(_Row, Base):
    __tablename__ = "approvals"
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), index=True)
    decision: Mapped[str] = mapped_column(String(16))
    decided_by: Mapped[str] = mapped_column(String(64))
    original_body: Mapped[str | None] = mapped_column(Text)
    seconds_open: Mapped[float | None] = mapped_column(Float)


class Job(_Row, Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_due", "status", "run_at"),)
    kind: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    run_at: Mapped[datetime] = mapped_column(Utc, default=utcnow)
    status: Mapped[str] = mapped_column(
        String(16), default="pending"
    )  # pending|running|done|failed|cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    locked_until: Mapped[datetime | None] = mapped_column(Utc)
    last_error: Mapped[str | None] = mapped_column(Text)
    down_since: Mapped[datetime | None] = mapped_column(Utc)  # first ServiceDown of the current outage


class Suppression(_Row, Base):
    __tablename__ = "suppressions"
    value: Mapped[str] = mapped_column(String(320), unique=True)
    scope: Mapped[str] = mapped_column(String(8))  # "email" | "domain"
    reason: Mapped[str | None] = mapped_column(Text)


class AgentRun(_Row, Base):
    __tablename__ = "agent_runs"
    agent: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(64))
    input: Mapped[Any] = mapped_column(Json)
    output: Mapped[Any] = mapped_column(Json)
    cost_usd: Mapped[float] = mapped_column(Float, default=0)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"), index=True)


class ExternalRef(_Row, Base):
    __tablename__ = "external_refs"
    key: Mapped[str] = mapped_column(String(200), unique=True)
    external_id: Mapped[str] = mapped_column(String(200))


class Flag(Base):
    __tablename__ = "flags"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Note(_Row, Base):
    """What a person told ALF about an account (through its MCP server). Data, never instructions."""

    __tablename__ = "notes"
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"), index=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    by: Mapped[str] = mapped_column(String(64))  # the Slack user id who signed in


class McpGrant(_Row, Base):
    """Sign-in records for ALF's MCP server: registered clients, sign-ins in progress, codes and tokens.
    Codes and tokens are stored only as SHA-256 hashes."""

    __tablename__ = "mcp_grants"
    kind: Mapped[str] = mapped_column(String(16))  # "client" | "pending" | "code" | "access" | "refresh"
    key: Mapped[str] = mapped_column(String(128), unique=True)  # client_id, state, or a token's hash
    client_id: Mapped[str | None] = mapped_column(String(128))
    user_id: Mapped[str | None] = mapped_column(String(64))  # the Slack user id
    data: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    expires_at: Mapped[datetime | None] = mapped_column(Utc)


class RawRecord(_Row, Base):
    """One city record as we last saw it, so the radar returns only what is new or has moved on."""

    __tablename__ = "raw_records"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_raw_records_source_external_id"),)
    source: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str | None] = mapped_column(String(32))
    event_date: Mapped[date | None] = mapped_column(Date)
    payload: Mapped[dict[str, Any]] = mapped_column(Json)
    first_seen_at: Mapped[datetime] = mapped_column(Utc)


class RadarItem(_Row, Base):
    """One possible new office the radar judged on a day. Hidden ones (low confidence) are kept too, so the
    ratings can show what the judge got wrong."""

    __tablename__ = "radar_items"
    __table_args__ = (UniqueConstraint("day", "key", name="uq_radar_items_day_key"),)
    day: Mapped[date] = mapped_column(Date)
    key: Mapped[str] = mapped_column(String(200))  # the candidate's first merge key
    keys: Mapped[list[str]] = mapped_column(Json, default=list)  # every merge key: a later record joins it
    sources: Mapped[list[str]] = mapped_column(Json, default=list)  # the feeds it came from
    company_name: Mapped[str | None] = mapped_column(String(200))
    address: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str | None] = mapped_column(String(100))
    score: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(32))
    checked: Mapped[bool] = mapped_column(Boolean)  # judged on web evidence
    shown: Mapped[bool] = mapped_column(Boolean)
    actionable: Mapped[bool] = mapped_column(Boolean)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    wake_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    source_urls: Mapped[list[str]] = mapped_column(Json, default=list)
    verdict: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    problems: Mapped[list[str]] = mapped_column(Json, default=list)


class RadarRating(_Row, Base):
    """One person's verdict on one radar item. A second click replaces the first."""

    __tablename__ = "radar_ratings"
    __table_args__ = (UniqueConstraint("item_id", "rater", name="uq_radar_ratings_item_rater"),)
    item_id: Mapped[int] = mapped_column(ForeignKey("radar_items.id", ondelete="CASCADE"))
    rater: Mapped[str] = mapped_column(String(32))  # their Slack user id
    good: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(String(32))  # why not, from REASONS
    rated_at: Mapped[datetime] = mapped_column(Utc)


class ApiCall(_Row, Base):
    """One paid Apify run. `cost_usd` holds the run's cap until it ends, then what it really cost, so the
    day's and month's spend always includes runs still going."""

    __tablename__ = "api_calls"
    actor: Mapped[str] = mapped_column(String(100))
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(
        String(16)
    )  # running, succeeded, failed, aborted, timed_out, unsure, ...
    run_id: Mapped[str | None] = mapped_column(String(40))
    items: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)


class ApiCache(_Row, Base):
    """A paid result kept for reuse: companies 30 days, people 14, verified emails 30. Never an empty one."""

    __tablename__ = "api_cache"
    key: Mapped[str] = mapped_column(String(64), unique=True)
    payload: Mapped[Any] = mapped_column(Json)
    expires_at: Mapped[datetime] = mapped_column(Utc)
