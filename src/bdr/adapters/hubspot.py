"""HubSpot over the date-versioned 2026-09 API with a service key.

At startup the client asks HubSpot which account the token belongs to. In proof mode it refuses
anything but a developer test account, any portal other than HUBSPOT_PORTAL_ID, and every portal in
companies/protected.yaml. Every create carries our own key in `bdr_ref`, so a retry after a timeout
finds the record instead of making a second one."""

import calendar
import json as jsonlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import yaml

from bdr.clock import PT
from bdr.company import COMPANIES_DIR, CompanyProfile
from bdr.config import Settings
from bdr.jobs import ServiceDown

log = logging.getLogger(__name__)

API = "https://api.hubapi.com"
V = "2026-09"
PROTECTED_FILE: Path = COMPANIES_DIR / "protected.yaml"
FORBIDDEN_PROPERTIES = ("hs_lead_status", "icp_score", "icp_grade", "territory")  # owned by others
RETRY_WAITS = (1, 2, 4, 8)  # seconds; 429s and 5xx only
MEETING_LENGTH = timedelta(minutes=30)

TO_CONTACT = {"tasks": 204, "emails": 198, "deals": 3, "meetings": 200, "notes": 202}  # HUBSPOT_DEFINED types
CONTACT_TO_PRIMARY_COMPANY, DEAL_TO_PRIMARY_COMPANY = 1, 5  # HubSpot's associations v4 guide
REASON_WORDS = {
    "interested_reply": "Interested reply",
    "call_first": "Said not now, call today",
    "no_show": "No-show, call now",
    "promised_date": "Date they gave us",
    "top_company": "Top company",
    "follow_up": "Follow up",
    "no_answer": "No answer to emails",
}
PIPELINE_LABEL = "BDR Proof"
STAGES = [  # label, probability
    ("Discovery", "0.1"),
    ("Demo", "0.2"),
    ("Onsite Tasting", "0.4"),
    ("Proposal", "0.6"),
    ("Contracting", "0.8"),
    ("Closed Won", "1.0"),
    ("Closed Lost", "0.0"),
]

# Fields this project writes that a fresh test account lacks: (object, name, label, type, fieldType, options)
FIELDS = [
    ("contacts", "lead_source", "Lead source", "enumeration", "select", ["Outbound BDR"]),
    ("contacts", "alf_email_opt_out", "ALF email opt-out", "bool", "booleancheckbox", ["true", "false"]),
    ("deals", "deal_source", "Deal source", "enumeration", "select", ["BDR"]),
    ("deals", "number_of_brewers", "Number of brewers", "number", "number", None),
    ("deals", "demo_notes", "Demo notes", "string", "textarea", None),
    ("deals", "bdr_ref", "BDR reference", "string", "text", None),
    ("tasks", "bdr_ref", "BDR reference", "string", "text", None),
    ("meetings", "bdr_ref", "BDR reference", "string", "text", None),
    # Credit (locked 2026-12-30). The bdr choices come from `bdrs` in the company file.
    ("deals", "bdr", "BDR", "enumeration", "select", "bdrs"),
    ("deals", "alf_sourced", "ALF sourced", "bool", "booleancheckbox", ["true", "false"]),
    ("deals", "alf_trigger", "ALF trigger", "string", "text", None),
]
# Property groups, as a real test account names them (meetings has no "meetinginformation").
GROUPS = {
    "contacts": "contactinformation",
    "deals": "dealinformation",
    "tasks": "taskinformation",
    "meetings": "meeting",
}


class HubSpotRefused(RuntimeError):
    """The token points at an account this mode must never touch."""


def _ts(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _assoc(object_type: str, contact_hs_id: str) -> list[dict]:
    kind = {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": TO_CONTACT[object_type]}
    return [{"to": {"id": contact_hs_id}, "types": [kind]}]


def _forbidden_in(body) -> list[str]:
    text = jsonlib.dumps(body or {})
    return [f for f in FORBIDDEN_PROPERTIES if f'"{f}"' in text]


class HubSpotCrm:
    def __init__(
        self,
        settings: Settings,
        company: CompanyProfile,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] | None = None,
    ):
        token = settings.hubspot_token.get_secret_value()
        if not token:
            raise HubSpotRefused("HUBSPOT_TOKEN is not set.")
        self.settings, self.company, self.ids = settings, company, company.hubspot
        self.sleep, self.now = sleep, clock or (lambda: datetime.now(UTC))
        # The token travels only in this header. httpx logs URLs, never headers.
        self.http = client or httpx.Client(base_url=API, timeout=20)
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.portal_id = self._check_account()

    # ------------------------------------------------------------------ plumbing

    def _check_account(self) -> str:
        info = self._call("GET", f"/account-info/{V}/details")
        portal, kind = str(info.get("portalId")), info.get("accountType")
        try:  # HubSpot shows date fields in the account's time zone
            self.tz = ZoneInfo(info.get("timeZone") or "America/Los_Angeles")
        except (ZoneInfoNotFoundError, ValueError):
            self.tz = PT
        if self.settings.mode == "proof":
            try:
                protected = {str(p) for p in yaml.safe_load(PROTECTED_FILE.read_text())["hubspot_portals"]}
            except (OSError, KeyError, TypeError) as e:
                raise HubSpotRefused(f"The protected portal list could not be read ({e}). Refusing.") from e
            if portal in protected:
                raise HubSpotRefused(f"Portal {portal} is protected and is never touched in proof mode.")
            if kind != "DEVELOPER_TEST":
                raise HubSpotRefused(f"Proof mode needs a developer test account; this token's is {kind}.")
        expected = self.settings.hubspot_portal_id or self.ids.portal_id
        if expected and portal != expected:
            raise HubSpotRefused(f"The token belongs to portal {portal}, not HUBSPOT_PORTAL_ID {expected}.")
        return portal

    def _call(self, method: str, path: str, json=None, params=None, missing_ok: bool = False):
        if bad := _forbidden_in(json):
            raise ValueError(f"refusing to send fields we never write: {', '.join(bad)}")
        for attempt in range(len(RETRY_WAITS) + 1):
            try:
                r = self.http.request(method, path, json=json, params=params)
            except httpx.TransportError as e:
                raise ServiceDown(f"HubSpot unreachable: {type(e).__name__}") from e
            if r.status_code == 429 or r.status_code >= 500:
                if attempt < len(RETRY_WAITS):
                    self.sleep(RETRY_WAITS[attempt])
                    continue
                raise ServiceDown(f"HubSpot {r.status_code} on {method} {path}")
            if r.status_code == 404 and missing_ok:
                return None
            if r.status_code >= 400:
                try:
                    message = r.json().get("message", "")
                except ValueError:
                    message = r.text[:300]
                raise RuntimeError(f"HubSpot {r.status_code} on {method} {path}: {message}")
            return r.json() if r.content else {}
        raise AssertionError("unreachable")

    def _day(self, day: date) -> str:
        """A date-only field that HubSpot stores as a datetime (closedate). Noon in the account's time
        zone shows as the same day for anyone in the US; midnight UTC showed the day before."""
        return _ts(datetime.combine(day, clock_time(12), self.tz))

    def _find(self, object_type: str, key: str) -> str | None:
        flt = {"propertyName": "bdr_ref", "operator": "EQ", "value": key}
        body = {"filterGroups": [{"filters": [flt]}], "properties": ["bdr_ref"], "limit": 1}
        results = self._call("POST", f"/crm/objects/{V}/{object_type}/search", json=body).get("results") or []
        return results[0]["id"] if results else None

    def _create(self, object_type: str, properties: dict, contact_hs_id: str) -> str:
        body = {"properties": properties, "associations": _assoc(object_type, contact_hs_id)}
        return self._call("POST", f"/crm/objects/{V}/{object_type}", json=body)["id"]

    def _contact_id(self, contact, company) -> str:
        return contact.hubspot_id or self.upsert_contact(contact, company)

    # ------------------------------------------------------------------ the Crm interface

    def upsert_contact(self, contact, company) -> str:
        props = {
            "email": contact.email.lower(),
            "firstname": contact.first_name,
            "lastname": contact.last_name or "",
            "jobtitle": contact.title or "",
            "phone": contact.phone or "",
            "company": company.name if company else "",
        }
        if self.ids.contact_lead_source:
            props["lead_source"] = self.ids.contact_lead_source
        if self.ids.bdr_owner_id and not self._owner_of_contact(contact.email):
            props["hubspot_owner_id"] = self.ids.bdr_owner_id  # never takes a contact from its owner
        body = {"inputs": [{"id": contact.email.lower(), "idProperty": "email", "properties": props}]}
        return self._call("POST", f"/crm/objects/{V}/contacts/batch/upsert", json=body)["results"][0]["id"]

    def _owner_of_contact(self, email: str) -> str:
        path = f"/crm/objects/{V}/contacts/{quote(email.lower(), safe='')}"
        found = self._call(
            "GET", path, params={"idProperty": "email", "properties": "hubspot_owner_id"}, missing_ok=True
        )
        return ((found or {}).get("properties") or {}).get("hubspot_owner_id") or ""

    def link_company(self, contact_hs_id: str, company) -> str:
        """Finds the company by domain, or makes it, then links the contact to it as its primary company."""
        company_id = getattr(company, "hubspot_id", None)
        if not company_id and company.domain:
            flt = {"propertyName": "domain", "operator": "EQ", "value": company.domain.lower()}
            body = {"filterGroups": [{"filters": [flt]}], "properties": ["domain"], "limit": 1}
            found = self._call("POST", f"/crm/objects/{V}/companies/search", json=body).get("results") or []
            company_id = found[0]["id"] if found else None
        if not company_id:
            props = {
                "name": company.name,
                "domain": (company.domain or "").lower(),
                "city": company.city or "",
            }
            if self.ids.bdr_owner_id:
                props["hubspot_owner_id"] = self.ids.bdr_owner_id
            company_id = self._call("POST", f"/crm/objects/{V}/companies", json={"properties": props})["id"]
        label = [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": CONTACT_TO_PRIMARY_COMPANY}]
        self._call(
            "PUT",
            f"/crm/objects/{V}/contacts/{contact_hs_id}/associations/companies/{company_id}",
            json=label,
        )
        return company_id

    def link_deal_company(self, deal_id: str, company_id: str) -> None:
        """A deal made while the company link was failing gets its primary company afterwards. A PUT,
        so running it twice changes nothing."""
        label = [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": DEAL_TO_PRIMARY_COMPANY}]
        self._call("PUT", f"/crm/objects/{V}/deals/{deal_id}/associations/companies/{company_id}", json=label)

    def complete_call_task(self, task_id: str) -> None:
        self._call(
            "PATCH", f"/crm/objects/{V}/tasks/{task_id}", json={"properties": {"hs_task_status": "COMPLETED"}}
        )

    def log_email(self, contact, message) -> None:
        when = message.sent_at or message.created_at
        props = {
            "hs_timestamp": _ts(when),
            "hs_email_direction": "EMAIL" if message.direction == "out" else "INCOMING_EMAIL",
            "hs_email_status": "SENT",
            "hs_email_subject": message.subject or "",
            "hs_email_text": message.body or "",
        }
        if self.ids.bdr_owner_id:
            props["hubspot_owner_id"] = self.ids.bdr_owner_id
        self._create("emails", props, self._contact_id(contact, None))

    def mark_opted_out(self, contact, reply, when) -> None:
        """So a person looking at the contact can't email them by hand: their reply, a note and ALF's own
        field. Done once: a contact already marked is left alone. Not HubSpot's own opt-out (that needs
        communication_preferences.write, which this key doesn't have)."""
        hs_id = contact.hubspot_id
        found = self._call(
            "GET", f"/crm/objects/{V}/contacts/{hs_id}", params={"properties": "alf_email_opt_out"}
        )
        if ((found or {}).get("properties") or {}).get("alf_email_opt_out") == "true":
            return
        if reply is not None:
            self.log_email(contact, reply)
        day = when.astimezone(PT)
        words = f"Opted out of email on {day:%b} {day.day}, {day.year}. Do not email."
        self._create("notes", {"hs_timestamp": _ts(when), "hs_note_body": words}, hs_id)
        self._call(
            "PATCH", f"/crm/objects/{V}/contacts/{hs_id}", json={"properties": {"alf_email_opt_out": "true"}}
        )

    def create_call_task(self, contact, brief, due_at, key=None, reason="", company=None) -> str:
        words = REASON_WORDS.get(reason, reason.replace("_", " ").capitalize() or "Call")
        props = {
            "hs_timestamp": _ts(due_at),
            "hs_task_subject": f"Call - {words} - {company.name if company else ''}".rstrip(" -"),
            "hs_task_type": "CALL",
            "hs_task_status": "NOT_STARTED",
            "hs_task_body": brief or "",
        }
        if self.ids.bdr_owner_id:
            props["hubspot_owner_id"] = self.ids.bdr_owner_id
        if key:
            props["bdr_ref"] = key
        return self._create("tasks", props, self._contact_id(contact, company))

    def find_call_task(self, key: str) -> str | None:
        return self._find("tasks", key)

    def create_deal_and_meeting(self, contact, company, starts_at, notes, key=None, credit=None) -> str:
        hs_contact = self._contact_id(contact, company)
        booked = self.now().astimezone(PT).date()
        last = date(booked.year, booked.month, calendar.monthrange(booked.year, booked.month)[1])
        deal_id = self._find("deals", key) if key else None
        if deal_id is None:
            props = {
                "dealname": f"{company.name} - {company.city or ''}, {booked.strftime('%b %Y')}".replace(
                    " - ,", ","
                ),
                "pipeline": self.ids.pipeline_id,
                "dealstage": self.ids.discovery_stage_id,
                "deal_source": self.ids.deal_source,
                "number_of_brewers": "1",
                "closedate": self._day(last),
                "demo_notes": notes or "",
            }
            if self.ids.ae_owner_id:
                props["hubspot_owner_id"] = self.ids.ae_owner_id
            if key:
                props["bdr_ref"] = key
            if credit is not None:  # in the create itself: the team post goes out seconds after
                props["bdr"] = credit.bdr
                props["alf_sourced"] = "true" if credit.alf_sourced else "false"
                props["alf_trigger"] = credit.trigger[:500]
            body = {"properties": props, "associations": _assoc("deals", hs_contact)}
            if getattr(company, "hubspot_id", None):
                kind = {
                    "associationCategory": "HUBSPOT_DEFINED",
                    "associationTypeId": DEAL_TO_PRIMARY_COMPANY,
                }
                body["associations"].append({"to": {"id": company.hubspot_id}, "types": [kind]})
            deal_id = self._call("POST", f"/crm/objects/{V}/deals", json=body)["id"]
        meeting_key = f"{key}:meeting" if key else None
        if not (meeting_key and self._find("meetings", meeting_key)):
            props = {
                "hs_timestamp": _ts(starts_at),
                "hs_meeting_start_time": _ts(starts_at),
                "hs_meeting_end_time": _ts(starts_at + MEETING_LENGTH),
                "hs_meeting_title": f"{self.company.name} and {company.name}",
                "hs_meeting_outcome": "SCHEDULED",
                "hs_meeting_body": notes or "",
            }
            if self.ids.bdr_owner_id:
                props["hubspot_owner_id"] = self.ids.bdr_owner_id
            if meeting_key:
                props["bdr_ref"] = meeting_key
            self._create("meetings", props, hs_contact)
        return deal_id

    def update_meeting(self, key: str, starts_at: datetime, outcome: str) -> None:
        """The meeting made with the deal `key`, at its real time and with its outcome."""
        meeting_id = self._find("meetings", f"{key}:meeting")
        if meeting_id is None:
            raise RuntimeError(f"HubSpot has no meeting for {key} yet; retry")
        props = {
            "hs_timestamp": _ts(starts_at),
            "hs_meeting_start_time": _ts(starts_at),
            "hs_meeting_end_time": _ts(starts_at + MEETING_LENGTH),
            "hs_meeting_outcome": outcome,
        }
        self._call("PATCH", f"/crm/objects/{V}/meetings/{meeting_id}", json={"properties": props})


# ------------------------------------------------------------------ hubspot-setup


# What the adapter does with each object: emails are only ever logged, never searched.
PERMISSIONS = {
    "contacts": ("read", "write"),
    "companies": ("read", "write"),
    "deals": ("read", "write"),
    "tasks": ("read", "write"),
    "meetings": ("read", "write"),
    "emails": ("write",),
    "notes": ("write",),  # an opt-out's note (relay 038)
}


def _denied(crm: HubSpotCrm, method: str, path: str, body: dict) -> bool:
    """True only on a definite 403. Anything else (an outage, a surprise) is not reported as missing."""
    try:
        return crm.http.request(method, path, json=body).status_code == 403
    except Exception:
        return False


def permission_problems(crm: HubSpotCrm) -> list[str]:
    """Which HubSpot permissions the token lacks, in plain words. Reading is a search for one record.
    Writing is an update to record 0, which never exists: allowed gives 404, missing gives 403. Nothing
    is ever changed."""
    problems = []
    for obj, needs in PERMISSIONS.items():
        if "read" in needs and _denied(crm, "POST", f"/crm/objects/{V}/{obj}/search", {"limit": 1}):
            problems.append(f"can't read {obj} (add crm.objects.{obj}.read)")
        if "write" in needs and _denied(crm, "PATCH", f"/crm/objects/{V}/{obj}/0", {"properties": {}}):
            problems.append(f"can't write {obj} (add crm.objects.{obj}.write)")
    return problems


def setup(crm: HubSpotCrm) -> str:
    """Creates the fields and pipeline this project writes, keeping any that exist. Returns the YAML to
    paste under `hubspot:` in companies/<slug>.yaml, plus the owners to choose from. Missing permissions
    come first, in plain words."""
    lines = [f"# MISSING PERMISSION: {p}" for p in permission_problems(crm)]
    for obj, name, label, kind, field, options in FIELDS:
        if crm._call("GET", f"/crm/properties/{V}/{obj}/{name}", missing_ok=True) is not None:
            lines.append(f"# kept {obj}.{name}")
            continue
        body = {
            "name": name,
            "label": label,
            "type": kind,
            "fieldType": field,
            "groupName": GROUPS[obj],
        }
        if options == "bdrs":
            options = [b.value for b in crm.company.bdrs]
        if options:
            labels = {"true": "Yes", "false": "No"} if kind == "bool" else {}
            body["options"] = [
                {"label": labels.get(o, o), "value": o, "displayOrder": i, "hidden": False}
                for i, o in enumerate(options)
            ]
        crm._call("POST", f"/crm/properties/{V}/{obj}", json=body)
        lines.append(f"# created {obj}.{name}")
    pipelines = crm._call("GET", f"/crm/pipelines/{V}/deals").get("results") or []
    pipe = next((p for p in pipelines if p.get("label") == PIPELINE_LABEL), None)
    if pipe is None:
        stages = [
            {"label": lab, "displayOrder": i, "metadata": {"probability": prob}}
            for i, (lab, prob) in enumerate(STAGES)
        ]
        body = {"label": PIPELINE_LABEL, "displayOrder": 1, "stages": stages}
        pipe = crm._call("POST", f"/crm/pipelines/{V}/deals", json=body)
        lines.append(f"# created pipeline {PIPELINE_LABEL}")
    else:
        lines.append(f"# kept pipeline {PIPELINE_LABEL}")
    discovery = next(s["id"] for s in pipe["stages"] if s["label"] == "Discovery")
    owners = crm._call("GET", f"/crm/owners/{V}").get("results") or []
    lines += [
        "hubspot:",
        f'  portal_id: "{crm.portal_id}"',
        f'  pipeline_id: "{pipe["id"]}"',
        f'  discovery_stage_id: "{discovery}"',
        '  bdr_owner_id: ""   # pick from the owners below',
        '  ae_owner_id: ""',
        f'  contact_lead_source: "{FIELDS[0][5][0]}"',
        "# owners:",
    ]
    lines += [
        f"#   {o['id']}  {o.get('firstName', '')} {o.get('lastName', '')} <{o.get('email', '')}>"
        for o in owners
    ]
    return "\n".join(lines)
