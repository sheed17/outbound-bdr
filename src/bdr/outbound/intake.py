"""Leads in. Research, imported lists and people all add leads here; the outbound day decides who starts."""

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from bdr.company import CompanyProfile
from bdr.models import Company
from bdr.outbound.tables import Lead
from bdr.radar.filter import normal_name

# People who come to us, or whom a rep adds by hand. They go to a person at any size, never to a cold email.
WARM_SOURCES = ("hand", "inbound", "website", "referral")
OPEN = ("new", "ready", "held")
FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com"}
MIN_IN_OFFICE, MIN_HYBRID = 25, 40


class LeadIn(BaseModel):
    company_name: str = Field(min_length=1, max_length=200)
    domain: str | None = Field(None, max_length=200)
    city: str | None = Field(None, max_length=100)
    first_name: str | None = Field(None, max_length=100)
    last_name: str | None = Field(None, max_length=100)
    title: str | None = Field(None, max_length=200)
    email: str | None = Field(None, max_length=320)
    email_status: Literal["ok", "catch_all", "unknown", "invalid", "disposable", "error"] | None = None
    phone: str | None = Field(None, max_length=40)
    phone_type: Literal["direct", "main_line"] | None = None
    decision: Literal["qualified", "verify_on_call", "potential_dq", "too_large_for_outbound"]
    bay_area_employees: int | None = Field(None, ge=0)
    work_style: Literal["in_office", "hybrid", "remote", "unknown"] | None = None
    trigger_kind: str | None = Field(None, max_length=64)
    trigger_summary: str | None = None  # only a fact we may say to them: no permits, costs or LinkedIn
    trigger_date: date | None = None
    trigger_expires: date | None = None
    trigger_score: int = 0
    reason: Literal["trigger", "good_fit", "comeback"] | None = None  # empty: a trigger if there is one
    source: str = Field(min_length=1, max_length=64)
    added_by: str | None = Field(None, max_length=64)
    note: str | None = Field(None, max_length=2000)

    @field_validator("*", mode="before")
    @classmethod
    def _tidy(cls, v):
        return (v.strip() or None) if isinstance(v, str) else v

    @field_validator("email", "domain")
    @classmethod
    def _lower(cls, v):
        return v.lower() if v else v

    @field_validator("email")
    @classmethod
    def _looks_like_email(cls, v):
        if v and (v.count("@") != 1 or "." not in v.split("@")[1] or " " in v):
            raise ValueError("not an email address")
        return v


class ImportResult(BaseModel):
    ready: int = 0
    needs_research: int = 0  # no size, person or verified email yet
    too_small: int = 0
    too_large: int = 0
    owned: int = 0
    blocked: int = 0  # opted out, do not pitch, or already being worked
    unmatched: list[str] = []  # rows we couldn't read, with the reason


def is_warm(lead) -> bool:
    return lead.source in WARM_SOURCES


def company_key(lead) -> str:
    """Two companies with one name and different websites stay two companies."""
    if lead.domain and lead.domain not in FREE_MAIL:
        return lead.domain
    return normal_name(lead.company_name) or lead.company_name.lower()


def lead_key(lead) -> str:
    who = " ".join(x for x in (lead.first_name, lead.last_name) if x).lower()
    return f"{company_key(lead)}|{who or lead.email or ''}"


def find_company(session: Session, lead) -> Company | None:
    """Our record of the lead's company: by website, or by name when a website can't tell them apart."""
    if lead.domain and lead.domain not in FREE_MAIL:
        found = session.scalars(
            select(Company).where(func.lower(Company.domain) == lead.domain).order_by(Company.id)
        ).first()
        if found:
            return found
    no_site = or_(Company.domain.is_(None), func.lower(Company.domain).in_(FREE_MAIL))
    q = select(Company).where(func.lower(Company.name) == lead.company_name.lower()).order_by(Company.id)
    if lead.domain and lead.domain not in FREE_MAIL:
        q = q.where(no_site)
    return session.scalars(q).first()


def add_lead(session: Session, lead: LeadIn) -> Lead:
    """Adds a person ALF could start, or updates the same one. Safe to call again with the same facts. A
    started lead never changes; a dropped one comes back only with a new decision or a newer trigger."""
    facts = lead.model_dump(exclude_none=True)
    q = select(Lead).with_for_update().order_by(Lead.id)
    row = session.scalars(q.where(Lead.email == lead.email)).first() if lead.email else None
    if row is None:
        key = lead_key(lead)
        reason = lead.reason or ("trigger" if lead.trigger_kind else "good_fit")
        new_id = session.scalar(
            insert(Lead)
            .values(
                key=key,
                status="new",
                launched=False,
                new_company=False,
                calls=0,
                **{"trigger_score": 0, **facts, "reason": reason},
            )
            .on_conflict_do_nothing(index_elements=["key"])
            .returning(Lead.id)
        )
        row = session.scalars(q.where(Lead.key == key)).one()
        if new_id is not None:
            return row
    if row.status == "started" or (row.why or "").startswith("stop by phone"):  # a stop is permanent
        return row
    newer = lead.trigger_date and (row.trigger_date is None or lead.trigger_date > row.trigger_date)
    if row.status == "dropped" and (newer or lead.decision != row.decision or is_warm(lead)):
        row.status, row.why, row.calls, row.call_after = "new", None, 0, None
    if is_warm(row) and not is_warm(lead):
        facts.pop("source")  # someone who came to us stays with a person
    if "trigger_kind" in facts and lead.reason is None:
        facts["reason"] = "trigger"
    for name, value in facts.items():
        setattr(row, name, value)
    session.flush()
    return row


def _decide(row: dict[str, Any], profile: CompanyProfile) -> str:
    """A list rarely says whether a company qualifies. Decide from its size when we have it, else ask."""
    size, style = row.get("bay_area_employees"), row.get("work_style")
    if size in (None, ""):
        return "verify_on_call"
    size = int(size)
    if size > profile.max_bay_area_employees:
        return "too_large_for_outbound"
    if size < MIN_IN_OFFICE or style == "remote" or (style == "hybrid" and size < MIN_HYBRID):
        return "potential_dq"
    return "qualified" if style in ("in_office", "hybrid") else "verify_on_call"


def import_list(
    session: Session, rows: list[dict[str, Any]], source: str, by: str, settings=None, profile=None
) -> ImportResult:
    """An imported list is cold outreach: same size cap, same checks. Nothing starts here."""
    from bdr.outbound.day import context, judge

    if source in WARM_SOURCES:
        raise ValueError(f"{source!r} is for people who come to us; name the list instead")
    settings, profile, today = context(settings, profile)
    out = ImportResult()
    for n, row in enumerate(rows, 1):
        try:
            facts = {k: v for k, v in row.items() if v not in (None, "")}
            facts.setdefault("decision", _decide(facts, profile))
            lead = add_lead(session, LeadIn(**{**facts, "source": source, "added_by": by}))
        except (ValidationError, ValueError) as e:
            errors = e.errors() if isinstance(e, ValidationError) else []
            what = ", ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in errors) or str(e)
            out.unmatched.append(f"row {n}: {what}")
            continue
        missing = (
            set() if lead.status == "started" else set(judge(session, lead, today, settings, profile)[1])
        )
        if lead.status == "started" or missing & {
            "do_not_contact",
            "opted_out",
            "do_not_pitch",
            "resting",
            "already_a_contact",
            "already_working_there",
            "company_closed",
        }:
            out.blocked += 1
        elif "owned" in missing:
            out.owned += 1
        elif "too_large_for_outbound" in missing:
            out.too_large += 1
        elif "not_a_fit" in missing:
            out.too_small += 1
        elif missing:
            out.needs_research += 1
        else:
            out.ready += 1
    return out
