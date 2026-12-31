"""The sending company's profile. Every name, claim, domain and ID comes from companies/<slug>.yaml."""

from datetime import date, timedelta
from functools import cached_property
from pathlib import Path

import yaml
from pydantic import BaseModel, model_validator

COMPANIES_DIR = Path(__file__).resolve().parents[2] / "companies"


class HubSpotIds(BaseModel):
    portal_id: str = ""
    pipeline_id: str = ""
    discovery_stage_id: str = ""
    bdr_owner_id: str = ""
    ae_owner_id: str = ""
    agent_owner_id: str = ""
    contact_lead_source: str = ""  # lead_source on a new contact; the real CRM requires one
    deal_source: str = "BDR"


class SignOff(BaseModel):
    name: str
    title: str = ""
    phone: str = ""
    company: str

    def line(self) -> str:
        """ "Name, Title | Phone | Company", skipping anything empty."""
        who = f"{self.name}, {self.title}" if self.title else self.name
        return " | ".join(x for x in (who, self.phone, self.company) if x)


class SendingInbox(BaseModel):
    email: str
    daily_limit: int = 20  # every email the agent sends from this inbox in a day, follow-ups included


class Bdr(BaseModel):
    name: str
    value: str
    owner_id: str = ""
    slack_id: str = ""


class ReplyExample(BaseModel):
    when: str
    them: str
    us: str


class CompanyProfile(BaseModel):
    name: str
    slug: str
    pitch: str
    phase_3_pitch: str
    product_facts: list[str]
    reply_examples: list[ReplyExample] = []  # how our best reps answer: the writer copies the manner
    sender_name: str
    sender_domains: list[str]
    signoff: SignOff
    footer: str = (
        ""  # legal footer under the sign-off (opt-out line, address); live mode refuses to send without it
    )
    quiet_days: list[str] = []
    do_not_pitch: list[str] = []
    max_bay_area_employees: int = 250  # cold outreach only (rule 11); never applied to people who come to us
    outsourced_employers: list[str] = []
    approved_customer_names: list[str] = []
    # The calendar meetings are booked on. It must be a sending inbox: its Gmail sign-in also allows the
    # calendar. Choosing among several account executives is plan 4 (it needs John's rule).
    account_executive: str = ""
    account_executive_name: str = ""  # shown on the team post; the address is used when empty
    meeting_minutes: int = 30
    meeting_title: str = "{company} | {us}"  # the calendar event title
    # The email the business day before a meeting: {first_name}, {when} (with PT), {ae}, {platform}.
    meeting_reminder: str = (
        "Hey {first_name},\n\nLooking forward to talking on {when}. You'll be meeting with {ae}, who can "
        "walk you through everything and answer your questions. It's on {platform}, and the link is in your "
        "invite.\n\nIf something came up, just reply here and we'll find a better time."
    )
    # BDRs who take credit for ALF's deals, in turn when nobody owns the account (locked 2026-12-30).
    # `value` is what the deal's `bdr` field holds; `owner_id` is their HubSpot owner id.
    bdrs: list[Bdr] = []
    meeting_platform: str = (
        ""  # e.g. "Google Meet": replies to meeting requests say so and promise the invite
    )
    hubspot: HubSpotIds = HubSpotIds()
    # The inboxes email goes out from. Adding one is a line here plus `bdr.cli gmail-login`; no code.
    sending_inboxes: list[SendingInbox] = []

    @model_validator(mode="after")
    def _inboxes_on_our_domains(self):
        for inbox in self.sending_inboxes:
            if inbox.email.lower().rpartition("@")[2] not in {d.lower() for d in self.sender_domains}:
                raise ValueError(f"sending inbox {inbox.email} is not on sender_domains")
        if self.account_executive and self.inbox(self.account_executive) is None:
            raise ValueError("account_executive must be one of sending_inboxes; its sign-in has the calendar")
        return self

    def inbox(self, email: str | None) -> SendingInbox | None:
        return next((i for i in self.sending_inboxes if email and i.email.lower() == email.lower()), None)

    @cached_property
    def quiet_dates(self) -> frozenset[date]:
        """Quiet days as dates; entries are 'YYYY-MM-DD' or 'YYYY-MM-DD..YYYY-MM-DD'."""
        out: set[date] = set()
        for item in self.quiet_days:
            start, _, end = item.partition("..")
            d, last = date.fromisoformat(start), date.fromisoformat(end or start)
            while d <= last:
                out.add(d)
                d += timedelta(days=1)
        return frozenset(out)


def load_company(slug: str) -> CompanyProfile:
    data = yaml.safe_load((COMPANIES_DIR / f"{slug}.yaml").read_text())
    examples = COMPANIES_DIR / slug / "replies.yaml"
    if examples.exists():
        data["reply_examples"] = yaml.safe_load(examples.read_text())["examples"]
    return CompanyProfile.model_validate(data)
