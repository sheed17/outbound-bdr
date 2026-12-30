"""The account executive's Google Calendar: free/busy, and one Meet event per booking.

- Every event carries our own id, so a retry after a timeout finds the event instead of making a second.
- Before any insert, the slot is checked again: someone may have taken it since the draft.
- In proof mode every attendee must be on ALLOWED_RECIPIENTS, checked before any call is made.

Sign-in is the account executive's Gmail token (`bdr.cli gmail-login`), which also allows the calendar.
Access tokens travel only in a header and are never logged."""

import hashlib
import time as clock
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx

from bdr.jobs import ServiceDown

API = "https://www.googleapis.com/calendar/v3"
CALENDAR_SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.freebusy",
)
RETRY_WAITS = (1, 2, 4)


@dataclass(frozen=True)
class Booking:
    event_id: str
    starts_at: datetime
    meet_url: str = ""
    link: str = ""


class SlotTaken(Exception):
    """The time is no longer free on the account executive's calendar. Nothing was booked."""


class CalendarRefused(RuntimeError):
    """The calendar would not book (an attendee not allowed, no permission, a bad request).
    Nothing was booked; a person must look. Never retried."""


class Calendar(Protocol):
    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]: ...
    def book(
        self,
        event_id: str,
        attendee: str,
        starts_at: datetime,
        minutes: int,
        title: str,
        description: str,
        check_free: bool = True,
    ) -> Booking: ...
    def move(self, event_id: str, starts_at: datetime, minutes: int) -> Booking: ...


def event_id(key: str) -> str:
    """Google wants 5 to 1,024 characters from a-v and 0-9: our key, hashed into that alphabet."""
    digest = hashlib.sha256(key.encode()).hexdigest()  # 0-9a-f, a subset of base32hex
    return f"alf{digest[:40]}"


def is_free(busy: list[tuple[datetime, datetime]], starts_at: datetime, minutes: int) -> bool:
    ends_at = starts_at + timedelta(minutes=minutes)
    return all(end <= starts_at or start >= ends_at for start, end in busy)


def _check_attendee(attendee: str, allowed: frozenset[str] | None) -> None:
    if allowed is not None and attendee.strip().lower() not in allowed:
        raise CalendarRefused(f"refused: {attendee} is not on ALLOWED_RECIPIENTS; no invite was made")


def _ts(when: datetime) -> str:
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class GoogleCalendar:
    def __init__(
        self,
        account_executive: str,
        token: Callable[[str], str],
        allowed: frozenset[str] | None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = clock.sleep,
    ):
        """`token(inbox)` gives an access token (the Gmail adapter's). `allowed` is None in live mode."""
        self.calendar, self.token, self.allowed = account_executive.lower(), token, allowed
        self.http = client or httpx.Client(timeout=30)
        self.sleep = sleep

    def _call(self, method: str, path: str, json=None, params=None, missing_ok=False, conflict_ok=False):
        for attempt in range(len(RETRY_WAITS) + 1):
            headers = {"Authorization": f"Bearer {self.token(self.calendar)}"}
            try:
                r = self.http.request(method, API + path, json=json, params=params, headers=headers)
            except httpx.TransportError as e:
                raise ServiceDown(f"Google Calendar unreachable: {type(e).__name__}") from e
            if r.status_code == 429 or r.status_code >= 500:
                if attempt < len(RETRY_WAITS):
                    self.sleep(RETRY_WAITS[attempt])
                    continue
                raise ServiceDown(f"Google Calendar {r.status_code} on {method}")
            if r.status_code == 404 and missing_ok:
                return None
            if r.status_code == 409 and conflict_ok:
                return None
            if r.status_code >= 400:
                try:
                    reason = r.json().get("error", {}).get("message", "")
                except ValueError:
                    reason = ""
                raise CalendarRefused(f"Google Calendar {r.status_code} on {method}: {reason[:200]}")
            return r.json() if r.content else {}
        raise AssertionError("unreachable")

    def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        body = {"timeMin": _ts(start), "timeMax": _ts(end), "items": [{"id": self.calendar}]}
        cal = (self._call("POST", "/freeBusy", json=body).get("calendars") or {}).get(self.calendar) or {}
        if cal.get("errors"):  # an unreadable calendar is not a free one
            raise CalendarRefused(f"free/busy failed: {cal['errors'][0].get('reason', 'unknown')}")
        return [(_parse(b["start"]), _parse(b["end"])) for b in cal.get("busy") or []]

    def _booking(self, ev: dict) -> Booking:
        meet = ev.get("hangoutLink") or next(
            (
                e.get("uri", "")
                for e in (ev.get("conferenceData") or {}).get("entryPoints") or []
                if e.get("entryPointType") == "video"
            ),
            "",
        )
        return Booking(ev["id"], _parse(ev["start"]["dateTime"]), meet, ev.get("htmlLink", ""))

    def _get(self, eid: str) -> dict | None:
        return self._call("GET", f"/calendars/{self.calendar}/events/{eid}", missing_ok=True)

    def book(
        self, event_id: str, attendee: str, starts_at, minutes, title, description, check_free=True
    ) -> Booking:
        _check_attendee(attendee, self.allowed)
        if (ev := self._get(event_id)) is not None and ev.get("status") != "cancelled":
            return self._already_made(ev, starts_at)  # a retry after a timeout: it was made
        span = (starts_at, starts_at + timedelta(minutes=minutes))
        if check_free and not is_free(self.busy(*span), starts_at, minutes):
            raise SlotTaken(f"{starts_at.isoformat()} is no longer free")
        body = {
            "id": event_id,
            "summary": title,
            "description": description,
            "start": {"dateTime": _ts(starts_at)},
            "end": {"dateTime": _ts(starts_at + timedelta(minutes=minutes))},
            "attendees": [{"email": attendee}],
            "conferenceData": {
                "createRequest": {"requestId": event_id, "conferenceSolutionKey": {"type": "hangoutsMeet"}}
            },
        }
        params = {"conferenceDataVersion": 1, "sendUpdates": "all"}
        ev = self._call(
            "POST", f"/calendars/{self.calendar}/events", json=body, params=params, conflict_ok=True
        )
        if ev is None:  # 409: the id exists already, so an earlier try made it
            ev = self._get(event_id)
            if ev is None or ev.get("status") == "cancelled":  # deleted since: it is not on the calendar
                raise CalendarRefused("this meeting was on the calendar and has been deleted")
            return self._already_made(ev, starts_at)
        return self._booking(ev)

    def _already_made(self, ev: dict, starts_at: datetime) -> Booking:
        """Our event from an earlier try. At another time it is a different meeting, never a success."""
        made = self._booking(ev)
        if made.starts_at != starts_at:
            raise CalendarRefused(f"this meeting is already on the calendar at {_ts(made.starts_at)}")
        return made

    def move(self, event_id: str, starts_at, minutes) -> Booking:
        body = {
            "start": {"dateTime": _ts(starts_at)},
            "end": {"dateTime": _ts(starts_at + timedelta(minutes=minutes))},
        }
        ev = self._call(
            "PATCH",
            f"/calendars/{self.calendar}/events/{event_id}",
            json=body,
            params={"conferenceDataVersion": 1, "sendUpdates": "all"},
        )
        return self._booking(ev)


@dataclass
class FakeCalendar:
    busy_times: list[tuple[datetime, datetime]] = field(default_factory=list)
    events: dict[str, dict] = field(default_factory=dict)
    allowed: frozenset[str] | None = None
    fail_next: BaseException | None = None  # raised once, on the next book or move
    fail_busy: BaseException | None = None  # raised on every free/busy read while set
    checks: int = 0

    def busy(self, start, end):
        self.checks += 1
        if self.fail_busy is not None:
            raise self.fail_busy
        ours = [
            (e["starts_at"], e["starts_at"] + timedelta(minutes=e["minutes"])) for e in self.events.values()
        ]
        return [b for b in [*self.busy_times, *ours] if b[1] > start and b[0] < end]

    def book(self, event_id, attendee, starts_at, minutes, title, description, check_free=True) -> Booking:
        _check_attendee(attendee, self.allowed)
        if event_id in self.events:
            ev = self.events[event_id]
            if ev["starts_at"] != starts_at:
                raise CalendarRefused("this meeting is already on the calendar at another time")
            return Booking(event_id, ev["starts_at"], ev["meet"], "")
        if self.fail_next is not None:
            err, self.fail_next = self.fail_next, None
            raise err
        if check_free and not is_free(
            self.busy(starts_at, starts_at + timedelta(minutes=minutes)), starts_at, minutes
        ):
            raise SlotTaken(starts_at.isoformat())
        self.events[event_id] = {
            "attendee": attendee,
            "starts_at": starts_at,
            "minutes": minutes,
            "title": title,
            "description": description,
            "meet": f"https://meet.google.com/fake-{len(self.events) + 1}",
        }
        return Booking(event_id, starts_at, self.events[event_id]["meet"], "")

    def move(self, event_id, starts_at, minutes) -> Booking:
        if self.fail_next is not None:
            err, self.fail_next = self.fail_next, None
            raise err
        ev = self.events[event_id]
        ev["starts_at"] = starts_at
        return Booking(event_id, starts_at, ev["meet"], "")
