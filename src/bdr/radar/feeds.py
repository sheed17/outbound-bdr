"""City records that may mean a new office: San Francisco business registrations and building permits, and
San José commercial permits. All are free public data, read only.

`fetch` gives everything that changed since a date. `ingest` remembers what we have seen and returns only
records that are new, newly issued, or dead. Unknown stays unknown: a permit names its tenant only if the
record itself does. Homes in San José are never stored, because those records carry owners' names."""

import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from bdr.jobs import ServiceDown
from bdr.models import RawRecord

SOCRATA = "https://data.sf.gov/resource"
CKAN = "https://data.sanjoseca.gov/api/3/action"
SAN_JOSE_RESOURCE = "045b3678-e923-4002-b696-300955bc6d06"  # "Last 30 days Building Permits"
PAGE = 1000
DEFAULT_DAYS = 14
STALE = timedelta(days=7)
MAX_MISSING = 0.2

Kind = Literal["lease_news", "registered", "permit_filed", "permit_issued"]
ISSUED = {"issued", "reinstated", "complete", "inspection"}
DEAD = {"cancelled", "withdrawn", "expired", "disapproved", "revoked", "suspend"}


@dataclass(frozen=True)
class OfficeSignal:
    source: str
    external_id: str
    kind: Kind
    company_name: str | None
    address: str | None
    city: str | None
    zip: str | None
    event_date: date | None
    description: str
    source_url: str
    naics: str | None = None
    cost: int | None = None
    sqft: int | None = None
    existing_use: str | None = None
    proposed_use: str | None = None
    owner_name: str | None = None
    status: str | None = None
    person_linkedin_url: str | None = None  # used in plan 3
    person_started_on: date | None = None

    @property
    def dead(self) -> bool:
        """Cancelled, withdrawn, expired or suspended: it must end anything it started."""
        return self.status in DEAD


class FeedShapeChanged(RuntimeError):
    """A field we rely on is missing from too many records. The city probably renamed it."""


class Feed(Protocol):
    source: str
    suspect: str | None  # after a fetch: why the feed looks stale or empty, else None

    def fetch(self, since: date) -> list[OfficeSignal]: ...


# ------------------------------------------------------------------ small parsers


def _day(value: str | None) -> date | None:
    """`2026-12-17T13:36:40.000` or `12/17/2026 12:00:00 AM`."""
    if not value:
        return None
    for text, fmt in ((value[:10], "%Y-%m-%d"), (value.split(" ")[0], "%m/%d/%Y")):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _money(value) -> int | None:
    """Zero means the city has no figure, so it is unknown, not free."""
    try:
        return int(float(value)) or None
    except (TypeError, ValueError):
        return None


def _text(value: str | None) -> str | None:
    return " ".join(value.split()) or None if value else None


# San José writes "(STAR) KONICA (BEM100%) STE 470 OFFICE TI": the tenant comes before the trades and share.
_TENANT = re.compile(r"^\s*(?:\((?:STAR|P)\)\s*)*([^()]*[A-Z][^()]*?)\s*\(\s*[A-Z]{0,5}\s*\d+\s*%\s*\)")
_NOT_A_TENANT = re.compile(
    r"^(?:market[- ]ready|spec(?:ulative)?(?: suites?| ti)?|shell|vacant|landlord|srp|tenant improvement|"
    r"mob b(?:ui)?ld(?:in)?g.*|(?:suite|ste|bldg|building|floor|fl)\b.*)$",
    re.I,
)


def tenant_from(folder_name: str | None) -> str | None:
    m = _TENANT.match(folder_name or "")
    name = _text(m.group(1)) if m else None
    return None if name is None or _NOT_A_TENANT.match(name) else name


def _check_shape(source: str, rows: list[dict], required: tuple[str, ...]) -> None:
    for name in required:
        missing = sum(1 for r in rows if not r.get(name))
        if rows and missing / len(rows) > MAX_MISSING:
            raise FeedShapeChanged(f"{source}: {name} is missing from {missing} of {len(rows)} records")


def _get(http: httpx.Client, source: str, url: str, params: dict):
    try:
        r = http.get(url, params=params)
    except httpx.TransportError as e:
        raise ServiceDown(f"{source} unreachable: {type(e).__name__}") from e
    if r.status_code == 429 or r.status_code >= 500:
        raise ServiceDown(f"{source} answered {r.status_code}")
    if r.status_code >= 400:  # a renamed column gives a 400
        raise FeedShapeChanged(f"{source} answered {r.status_code}: {r.text[:200]}")
    return r.json()


def _staleness(as_of: date | None, today: date, rows: int) -> str | None:
    if not rows:
        return "no records at all"
    if as_of is not None and today - as_of > STALE:
        return f"last updated {as_of}"
    return None


# ------------------------------------------------------------------ San Francisco


class _Socrata:
    source: str
    dataset: str
    required: tuple[str, ...]

    def __init__(self, http: httpx.Client | None = None, today: date | None = None):
        self.http = http or httpx.Client(timeout=60, follow_redirects=True)
        self.today = today
        self.suspect: str | None = None

    def _where(self, since: date) -> str:
        raise NotImplementedError

    def _signal(self, r: dict) -> OfficeSignal:
        raise NotImplementedError

    def _rows(self, since: date) -> list[dict]:
        rows: list[dict] = []
        while True:
            params = {"$where": self._where(since), "$order": ":id", "$limit": PAGE, "$offset": len(rows)}
            page = _get(self.http, self.source, f"{SOCRATA}/{self.dataset}.json", params)
            rows += page
            if len(page) < PAGE:
                return rows

    def fetch(self, since: date) -> list[OfficeSignal]:
        rows = self._rows(since)
        _check_shape(self.source, rows, self.required)
        as_of = max((d for r in rows if (d := _day(r.get("data_as_of")))), default=None)
        self.suspect = _staleness(as_of, self.today or date.today(), len(rows))
        return [self._signal(r) for r in rows]

    def _link(self, **match) -> str:
        return f"{SOCRATA}/{self.dataset}.json?{urlencode(match)}"


DBI = "https://dbiweb02.sfgov.org/dbipts/default.aspx"  # SF's permit tracking page, one per permit


class SfPermits(_Socrata):
    source, dataset = "sf_permits", "i98e-djp9"
    required = ("permit_number", "status", "status_date", "street_name", "description")

    def _where(self, since: date) -> str:
        # one row per permit: a permit on a corner is listed again for each extra address
        return f"primary_address_flag='Y' and status_date >= '{since.isoformat()}T00:00:00'"

    def _signal(self, r: dict) -> OfficeSignal:
        status = (r.get("status") or "").lower() or None
        issued = _day(r.get("issued_date"))
        is_issued = status in ISSUED or (status in DEAD and issued is not None)
        filed = _day(r.get("filed_date")) or _day(r.get("status_date"))
        number = r.get("permit_number", "")
        street = (r.get("street_number"), r.get("street_name"), r.get("street_suffix"))
        return OfficeSignal(
            source=self.source,
            external_id=number,
            kind="permit_issued" if is_issued else "permit_filed",
            company_name=None,  # San Francisco permits have no tenant or suite field
            address=_text(" ".join(x for x in street if x)),
            city="San Francisco",
            zip=r.get("zipcode"),
            event_date=(issued or filed) if is_issued else filed,
            description=_text(r.get("description")) or "",
            source_url=f"{DBI}?{urlencode({'page': 'Permit', 'PermitNumber': number})}",  # readable
            cost=_money(r.get("revised_cost") or r.get("estimated_cost")),
            existing_use=r.get("existing_use"),
            proposed_use=r.get("proposed_use"),
            status=status,
        )


class SfBusinesses(_Socrata):
    source, dataset = "sf_businesses", "g8m3-pdis"
    required = ("uniqueid", "location_start_date", "full_business_address", "city", "ownership_name")

    def _where(self, since: date) -> str:
        return f"location_start_date >= '{since.isoformat()}T00:00:00'"

    def _signal(self, r: dict) -> OfficeSignal:
        closed = r.get("location_end_date") or r.get("dba_end_date")
        return OfficeSignal(
            source=self.source,
            external_id=r.get("uniqueid", ""),
            kind="registered",
            company_name=_text(r.get("dba_name") or r.get("ownership_name")),
            address=_text(r.get("full_business_address")),
            city=_text(r.get("city")),  # where the office is, never mail_city
            zip=r.get("business_zip"),
            event_date=_day(r.get("location_start_date")),  # may be months ahead: an early signal
            description="",
            source_url=self._link(uniqueid=r.get("uniqueid", "")),
            naics=r.get("self_reported_naics_code"),
            owner_name=_text(r.get("ownership_name")),
            status="cancelled" if closed else "open",
        )

    def crowded_addresses(self, at_least: int = 40) -> list[str]:
        """Addresses with this many open registrations since 2023: mail drops, virtual offices, coworking.
        Being registered at one says nothing about an office."""
        params = {
            "$select": "full_business_address, count(*) as n",
            "$where": "location_end_date is null and dba_end_date is null and "
            "location_start_date >= '2023-01-01T00:00:00'",
            "$group": "full_business_address",
            "$having": f"count(*) >= {int(at_least)}",
            "$limit": PAGE,
        }
        rows = _get(self.http, self.source, f"{SOCRATA}/{self.dataset}.json", params)
        return [r["full_business_address"] for r in rows if r.get("full_business_address")]


# ------------------------------------------------------------------ San José


class SanJosePermits:
    """Permits issued in the last 30 days. Commercial ones only."""

    source = "sj_permits"
    required = ("FOLDERRSN", "FOLDERDESC", "ISSUEDATE", "gx_location")

    def __init__(self, http: httpx.Client | None = None, today: date | None = None):
        self.http = http or httpx.Client(timeout=60, follow_redirects=True)
        self.today = today
        self.suspect: str | None = None

    def _ckan(self, action: str, **params) -> dict:
        body = _get(self.http, self.source, f"{CKAN}/{action}", params)
        if not body.get("success"):
            raise FeedShapeChanged(f"{self.source}: {action} did not succeed")
        return body["result"]

    def fetch(self, since: date) -> list[OfficeSignal]:
        rows: list[dict] = []
        while True:
            page = self._ckan(
                "datastore_search", resource_id=SAN_JOSE_RESOURCE, sort="_id", limit=PAGE, offset=len(rows)
            )["records"]
            rows += page
            if len(page) < PAGE:
                break
        _check_shape(self.source, rows, self.required)
        as_of = _day(self._ckan("resource_show", id=SAN_JOSE_RESOURCE).get("last_modified"))
        self.suspect = _staleness(as_of, self.today or date.today(), len(rows))
        found = [self._signal(r) for r in rows if r.get("FOLDERDESC") == "Commercial/Industrial"]
        return [s for s in found if s.event_date is None or s.event_date >= since]

    def _signal(self, r: dict) -> OfficeSignal:
        street, _, rest = (r.get("gx_location") or "").partition(",")
        zip_code = re.search(r"\b(9\d{4})\b", rest)
        rsn = str(r.get("FOLDERRSN") or "")
        link = {"resource_id": SAN_JOSE_RESOURCE, "filters": f'{{"FOLDERRSN":"{rsn}"}}'}
        return OfficeSignal(
            source=self.source,
            external_id=rsn,
            kind="permit_issued",
            company_name=tenant_from(r.get("FOLDERNAME")),
            address=_text(street),
            city="San Jose",
            zip=zip_code.group(1) if zip_code else None,
            event_date=_day(r.get("ISSUEDATE")),
            description=_text(r.get("FOLDERNAME")) or "",
            source_url=f"{CKAN}/datastore_search?{urlencode(link)}",
            cost=_money(r.get("PERMITVALUATION")),
            sqft=_money(r.get("SQUAREFOOTAGE")),
            existing_use=_text(r.get("SUBTYPEDESCRIPTION")),
            status="issued",
        )


FEEDS = (SfPermits, SfBusinesses, SanJosePermits)


# ------------------------------------------------------------------ what is new


def default_since(today: date) -> date:
    return today - timedelta(days=DEFAULT_DAYS)


def _payload(signal: OfficeSignal) -> dict:
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in asdict(signal).items()}


def _known(session: Session, source: str, ids) -> dict[str, RawRecord]:
    rows = select(RawRecord).where(RawRecord.source == source, RawRecord.external_id.in_(list(ids)))
    return {r.external_id: r for r in session.scalars(rows)}


def _news(old_kind: str | None, old_status: str | None, s: OfficeSignal) -> bool:
    """Only two changes are news: a permit that became issued, and a record that died. Plan check,
    approved or complete after issued are steps, not a new office."""
    if s.dead:
        return old_status not in DEAD
    return s.kind == "permit_issued" and old_kind != "permit_issued"


def ingest(session: Session, feed: Feed, since: date, now: datetime | None = None) -> list[OfficeSignal]:
    """Stores every record. Returns the new ones from the window, a permit that became issued (news again),
    and a record that died (it must end what it started). Two runs at once never fail on the same record."""
    now = now or datetime.now(UTC)
    signals = {s.external_id: s for s in feed.fetch(since) if s.external_id}
    known = _known(session, feed.source, signals)
    fresh = []
    for key, s in signals.items():
        row = known.get(key)
        if row is None:
            added = session.execute(
                insert(RawRecord)
                .values(
                    source=feed.source,
                    external_id=key,
                    status=s.status,
                    event_date=s.event_date,
                    payload=_payload(s),
                    first_seen_at=now,
                )
                .on_conflict_do_nothing(index_elements=["source", "external_id"])
                .returning(RawRecord.id)
            ).scalar()
            if added and not s.dead and s.event_date is not None and s.event_date >= since:
                fresh.append(s)
        elif row.status != s.status:
            news = _news((row.payload or {}).get("kind"), row.status, s)
            row.status, row.event_date, row.payload = s.status, s.event_date, _payload(s)
            if news:
                fresh.append(s)
    session.flush()
    return fresh
