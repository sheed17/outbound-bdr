"""The CRM interface and an in-memory fake. The real one is `bdr.adapters.hubspot.HubSpotCrm`."""

import itertools
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Credit:
    """Who gets credit for a deal ALF books (locked 2026-12-30). `bdr` is always a person; ALF's own part
    is recorded separately, and deal_source stays BDR."""

    bdr: str  # the value of the deal's `bdr` field
    bdr_owner_id: str = ""
    alf_sourced: bool = True
    trigger: str = ""  # what started it, e.g. "new_office: Northlake is opening on Howard St."


class Crm(Protocol):
    def upsert_contact(self, contact, company) -> str: ...
    def log_email(self, contact, message) -> None: ...
    def mark_opted_out(self, contact, reply, when) -> None: ...  # visible to people in the CRM (038)
    def create_call_task(
        self, contact, brief: str, due_at, key: str | None = None, reason: str = "", company=None
    ) -> str: ...
    def find_call_task(self, key: str) -> str | None: ...  # so a retry after a timeout never makes a second
    def create_deal_and_meeting(
        self, contact, company, starts_at, notes: str, key: str | None = None, credit: Credit | None = None
    ) -> str: ...  # credit is set in the same call that creates the deal: #bell posts within seconds
    def complete_call_task(self, task_id: str) -> None: ...
    def update_meeting(self, key: str, starts_at, outcome: str) -> None: ...  # `key` is the deal's
    def link_company(self, contact_hs_id: str, company) -> str: ...  # finds or makes it; primary link
    def link_deal_company(self, deal_id: str, company_id: str) -> None: ...  # a deal made before the link


class FakeCrm:
    def __init__(self):
        self.contacts: dict[str, str] = {}
        self.emails: list[int] = []
        self.tasks: dict[str, dict] = {}
        self.deals: list[dict] = []
        self.completed: list[str] = []
        self.opted_out: list[tuple[str, int | None]] = []
        self.timeout_after_create = False  # the task is made, then the call times out
        self._ids = itertools.count(1)

    def upsert_contact(self, contact, company) -> str:
        return self.contacts.setdefault(contact.email.lower(), f"hs-contact-{next(self._ids)}")

    def log_email(self, contact, message) -> None:
        self.emails.append(message.id)

    def mark_opted_out(self, contact, reply, when) -> None:
        self.opted_out.append((contact.email, reply.id if reply is not None else None))

    def create_call_task(self, contact, brief, due_at, key=None, reason="", company=None) -> str:
        tid = f"hs-task-{next(self._ids)}"
        self.tasks[tid] = {
            "email": contact.email,
            "brief": brief,
            "due_at": due_at,
            "key": key,
            "reason": reason,
        }
        if self.timeout_after_create:
            self.timeout_after_create = False
            raise TimeoutError("crm timed out")
        return tid

    def find_call_task(self, key: str) -> str | None:
        return next((tid for tid, t in self.tasks.items() if t["key"] == key), None)

    def create_deal_and_meeting(self, contact, company, starts_at, notes, key=None, credit=None) -> str:
        did = f"hs-deal-{next(self._ids)}"
        self.deals.append(
            {
                "id": did,
                "email": contact.email,
                "company": company.name,
                "starts_at": starts_at,
                "notes": notes,
                "credit": credit,
                "key": key,
                "outcome": "SCHEDULED",
            }
        )
        return did

    def complete_call_task(self, task_id: str) -> None:
        self.completed.append(task_id)

    def update_meeting(self, key, starts_at, outcome) -> None:
        deal = next((d for d in self.deals if d["key"] == key), None)
        if deal is None:
            raise RuntimeError(f"no meeting for {key}")
        deal["starts_at"], deal["outcome"] = starts_at, outcome

    def link_company(self, contact_hs_id: str, company) -> str:
        self.companies = getattr(self, "companies", {})
        return self.companies.setdefault(company.name, f"hs-company-{next(self._ids)}")

    @property
    def deal_companies(self) -> dict[str, str]:
        return getattr(self, "_deal_companies", {})

    @property
    def deal_links(self) -> int:
        return getattr(self, "_deal_links", 0)

    def link_deal_company(self, deal_id: str, company_id: str) -> None:
        self._deal_companies = {**self.deal_companies, deal_id: company_id}
        self._deal_links = self.deal_links + 1
