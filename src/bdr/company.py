"""The sending company's profile. Every name, claim, domain and ID comes from companies/<slug>.yaml."""

from datetime import date, timedelta
from functools import cached_property
from pathlib import Path

import yaml
from pydantic import BaseModel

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


class CompanyProfile(BaseModel):
    name: str
    slug: str
    pitch: str
    phase_3_pitch: str
    product_facts: list[str]
    sender_name: str
    sender_domains: list[str]
    signoff: SignOff
    footer: str = (
        ""  # legal footer under the sign-off (opt-out line, address); live mode refuses to send without it
    )
    quiet_days: list[str] = []
    do_not_pitch: list[str] = []
    outsourced_employers: list[str] = []
    approved_customer_names: list[str] = []
    hubspot: HubSpotIds = HubSpotIds()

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
    return CompanyProfile.model_validate(data)
