"""The outbound day's two tables: people ALF could start, and one row per workday."""

from datetime import date
from typing import Any

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from bdr.db import Base
from bdr.models import Json, _Row


class Lead(_Row, Base):
    """One researched person at one company, before (and after) ALF starts them."""

    __tablename__ = "leads"
    key: Mapped[str] = mapped_column(String(600), unique=True)  # company and person; see intake.lead_key
    company_name: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str | None] = mapped_column(String(200))
    city: Mapped[str | None] = mapped_column(String(100))
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    title: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320), index=True)
    email_status: Mapped[str | None] = mapped_column(String(16))  # only "ok" may be emailed
    phone: Mapped[str | None] = mapped_column(String(40))
    phone_type: Mapped[str | None] = mapped_column(String(20))  # direct | main_line
    decision: Mapped[str] = mapped_column(String(32))
    bay_area_employees: Mapped[int | None] = mapped_column(Integer)
    work_style: Mapped[str | None] = mapped_column(String(16))
    trigger_kind: Mapped[str | None] = mapped_column(String(64))
    trigger_summary: Mapped[str | None] = mapped_column(Text)  # a fact we may say to them
    trigger_date: Mapped[date | None] = mapped_column(Date)
    trigger_expires: Mapped[date | None] = mapped_column(Date)
    trigger_score: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(16))  # trigger | good_fit | comeback
    source: Mapped[str] = mapped_column(String(64))
    added_by: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)  # what the person who added them said
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)
    why: Mapped[str | None] = mapped_column(Text)  # why it has this status, in codes
    started_on: Mapped[date | None] = mapped_column(Date, index=True)
    launched: Mapped[bool] = mapped_column(Boolean, default=False)  # Workflow.start has run
    new_company: Mapped[bool] = mapped_column(Boolean, default=False)  # the first person started there
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"), index=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    call_after: Mapped[date | None] = mapped_column(Date)


class OutboundDay(_Row, Base):
    """One workday. The counts are written from the database at the recap, never kept by hand."""

    __tablename__ = "outbound_days"
    day: Mapped[date] = mapped_column(Date, unique=True)
    started: Mapped[int] = mapped_column(Integer, default=0)  # new companies
    held: Mapped[int] = mapped_column(Integer, default=0)
    drafts: Mapped[int] = mapped_column(Integer, default=0)
    sent: Mapped[int] = mapped_column(Integer, default=0)
    calls_queued: Mapped[int] = mapped_column(Integer, default=0)
    replies: Mapped[int] = mapped_column(Integer, default=0)
    booked: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
