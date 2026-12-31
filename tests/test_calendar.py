"""The Google Calendar adapter, against respx. No network."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from bdr.adapters.calendar import (
    API,
    CalendarRefused,
    FakeCalendar,
    GoogleCalendar,
    SlotTaken,
    event_id,
    is_free,
)
from bdr.jobs import ServiceDown

AE = "rasheed@trydeskpour.work"
AT = datetime(2027, 1, 5, 18, tzinfo=UTC)  # Tue Jan 5, 10:00 PT
EV = event_id("booking:2:1")


def cal(allowed=frozenset({"rsamady2+alf@gmail.com"})):
    return GoogleCalendar(AE, lambda inbox: "access", allowed, client=httpx.Client(), sleep=lambda s: None)


def free(mock, busy=()):
    return mock.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(
            200,
            json={"calendars": {AE: {"busy": [{"start": a, "end": b} for a, b in busy]}}},
        )
    )


def event(start=AT, eid=EV):
    return {
        "id": eid,
        "status": "confirmed",
        "start": {"dateTime": start.isoformat().replace("+00:00", "Z")},
        "hangoutLink": "https://meet.google.com/abc-defg-hij",
        "htmlLink": "https://calendar.google.com/event?eid=x",
    }


@pytest.fixture
def google():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


def test_event_ids_follow_googles_alphabet_and_never_change():
    eid = event_id("booking:2:1")
    assert eid == event_id("booking:2:1") != event_id("booking:2:2")
    assert 5 <= len(eid) <= 1024 and set(eid) <= set("abcdefghijklmnopqrstuv0123456789")


def test_free_means_no_busy_period_overlaps_the_meeting():
    busy = [(AT - timedelta(hours=1), AT)]  # ends as ours starts
    assert is_free(busy, AT, 30)
    assert not is_free([(AT + timedelta(minutes=29), AT + timedelta(hours=1))], AT, 30)


def test_busy_reads_the_account_executives_calendar(google):
    route = free(google, [("2027-01-05T18:00:00Z", "2027-01-05T19:00:00Z")])
    got = cal().busy(AT, AT + timedelta(hours=8))
    assert got == [(AT, AT + timedelta(hours=1))]
    assert route.calls[0].request.headers["Authorization"] == "Bearer access"
    assert b'"id":"rasheed@trydeskpour.work"' in route.calls[0].request.content.replace(b" ", b"")


def test_an_unreadable_calendar_is_never_treated_as_free(google):
    google.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(200, json={"calendars": {AE: {"errors": [{"reason": "notFound"}]}}})
    )
    with pytest.raises(CalendarRefused, match="notFound"):
        cal().busy(AT, AT + timedelta(hours=1))


def test_book_checks_again_then_makes_one_meet_event_and_emails_the_invite(google):
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(return_value=httpx.Response(404))
    free(google)
    insert = google.post(f"{API}/calendars/{AE}/events").mock(return_value=httpx.Response(200, json=event()))
    b = cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "Northlake | Deskpour", "notes")
    assert (b.event_id, b.starts_at, b.meet_url) == (EV, AT, "https://meet.google.com/abc-defg-hij")
    req = insert.calls[0].request
    assert req.url.params["conferenceDataVersion"] == "1" and req.url.params["sendUpdates"] == "all"
    body = httpx.Response(200, content=req.content).json()
    assert body["id"] == EV and body["attendees"] == [{"email": "rsamady2+alf@gmail.com"}]
    assert body["conferenceData"]["createRequest"]["conferenceSolutionKey"] == {"type": "hangoutsMeet"}
    assert body["end"]["dateTime"] == "2027-01-05T18:30:00Z"


def test_book_refuses_a_taken_slot_without_inserting(google):
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(return_value=httpx.Response(404))
    free(google, [("2027-01-05T18:15:00Z", "2027-01-05T18:45:00Z")])
    insert = google.post(f"{API}/calendars/{AE}/events")
    with pytest.raises(SlotTaken):
        cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "t", "d")
    assert not insert.called


def test_book_refuses_an_attendee_off_allowed_recipients_before_any_call(google):
    with pytest.raises(CalendarRefused, match="ALLOWED_RECIPIENTS"):
        cal().book(EV, "someone@real.com", AT, 30, "t", "d")
    assert not google.calls


def test_a_retry_finds_the_event_it_made_and_never_makes_a_second(google):
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(return_value=httpx.Response(200, json=event()))
    insert = google.post(f"{API}/calendars/{AE}/events")
    assert cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "t", "d").event_id == EV
    assert not insert.called


def test_a_duplicate_id_on_insert_reads_back_the_existing_event(google):
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(
        side_effect=[httpx.Response(404), httpx.Response(200, json=event())]
    )
    free(google)
    google.post(f"{API}/calendars/{AE}/events").mock(return_value=httpx.Response(409))
    assert cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "t", "d").event_id == EV


def test_server_errors_retry_then_report_the_service_down(google):
    google.post(f"{API}/freeBusy").mock(return_value=httpx.Response(503))
    with pytest.raises(ServiceDown):
        cal().busy(AT, AT + timedelta(hours=1))


def test_a_permission_error_is_refused_not_retried(google):
    route = google.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(403, json={"error": {"message": "insufficient scopes"}})
    )
    with pytest.raises(CalendarRefused, match="insufficient"):
        cal().busy(AT, AT + timedelta(hours=1))
    assert route.call_count == 1


GUEST = {"email": "rsamady2+alf@gmail.com", "responseStatus": "accepted"}
URL = f"{API}/calendars/{AE}/events/{EV}"
LATER = AT + timedelta(days=1)


def full(**kw):
    end = {"dateTime": "2027-01-05T18:30:00Z"}
    return httpx.Response(200, json={**event(), "end": end, "attendees": [GUEST], **kw})


def test_move_patches_the_same_event_and_emails_the_guests(google):
    google.get(URL).mock(return_value=full())
    free(google)
    route = google.patch(URL).mock(return_value=httpx.Response(200, json=event(LATER)))
    assert cal().move(EV, LATER).starts_at == LATER
    req = route.calls[0].request
    assert req.url.params["sendUpdates"] == "all"
    assert httpx.Response(200, content=req.content).json() == {
        "start": {"dateTime": "2027-01-06T18:00:00Z"},
        "end": {"dateTime": "2027-01-06T18:30:00Z"},
    }


def test_moving_to_where_it_already_is_changes_and_emails_nothing(google):
    google.get(URL).mock(return_value=full())
    route = google.patch(URL)
    assert cal().move(EV, AT).starts_at == AT
    assert not route.called


def test_our_own_meeting_does_not_block_moving_it_by_fifteen_minutes(google):
    google.get(URL).mock(return_value=full())
    free(google, [("2027-01-05T18:00:00Z", "2027-01-05T18:30:00Z")])
    soon = AT + timedelta(minutes=15)
    google.patch(URL).mock(return_value=httpx.Response(200, json=event(soon)))
    assert cal().move(EV, soon).starts_at == soon


def test_a_move_onto_something_else_is_refused_without_a_change(google):
    google.get(URL).mock(return_value=full())
    free(google, [("2027-01-06T18:00:00Z", "2027-01-06T19:00:00Z")])
    route = google.patch(URL)
    with pytest.raises(SlotTaken):
        cal().move(EV, LATER)
    assert not route.called


def test_an_unclear_move_or_cancel_is_tried_once_and_the_next_try_reads_first(google):
    google.get(URL).mock(side_effect=[full(), httpx.Response(200, json=event(LATER))])
    free(google)
    route = google.patch(URL).mock(return_value=httpx.Response(503))
    with pytest.raises(ServiceDown):
        cal().move(EV, LATER)
    assert cal().move(EV, LATER).starts_at == LATER  # it had worked: read, never sent again
    assert route.call_count == 1
    google.get(URL).mock(side_effect=[full(), full(status="cancelled")])
    route = google.delete(URL).mock(return_value=httpx.Response(500))
    with pytest.raises(ServiceDown):
        cal().cancel(EV)
    cal().cancel(EV)
    assert route.call_count == 1


def test_move_and_cancel_refuse_a_guest_off_allowed_recipients(google):
    google.get(URL).mock(return_value=full(attendees=[GUEST, {"email": "boss@real.com"}]))
    patch, delete = google.patch(URL), google.delete(URL)
    with pytest.raises(CalendarRefused, match="ALLOWED_RECIPIENTS"):
        cal().move(EV, LATER)
    with pytest.raises(CalendarRefused, match="ALLOWED_RECIPIENTS"):
        cal().cancel(EV)
    assert not patch.called and not delete.called


@pytest.mark.parametrize("code", [204, 410])  # 410: someone deleted it a moment earlier
def test_cancel_deletes_the_event_and_emails_the_guests(google, code):
    google.get(URL).mock(return_value=full())
    route = google.delete(URL).mock(return_value=httpx.Response(code))
    cal().cancel(EV)
    assert route.calls[0].request.url.params["sendUpdates"] == "all"


def test_status_reads_the_time_and_each_answer(google):
    host = {"email": AE, "self": True, "organizer": True, "responseStatus": "declined"}
    google.get(URL).mock(return_value=full(attendees=[GUEST, host]))
    st = cal().status(EV)
    assert (st.exists, st.starts_at) == (True, AT)
    assert st.responses == {"rsamady2+alf@gmail.com": "accepted", AE: "declined"}


def test_a_deleted_event_does_not_exist_but_an_unknown_one_is_an_error(google):
    google.get(URL).mock(return_value=full(status="cancelled"))
    assert cal().status(EV).exists is False
    google.get(URL).mock(return_value=httpx.Response(404))
    with pytest.raises(CalendarRefused, match="no record"):  # a wrong calendar must not read as "deleted"
        cal().status(EV)


def test_the_fake_behaves_the_same_way():
    f = FakeCalendar(allowed=frozenset({"a@test.com"}))
    assert f.book(EV, "a@test.com", AT, 30, "t", "d") == f.book(EV, "a@test.com", AT, 30, "t", "d")
    assert len(f.events) == 1
    with pytest.raises(SlotTaken):
        f.book(event_id("other"), "a@test.com", AT + timedelta(minutes=10), 30, "t", "d")
    with pytest.raises(CalendarRefused):
        f.book(event_id("x"), "b@test.com", AT + timedelta(days=1), 30, "t", "d")


def test_an_event_deleted_since_is_never_reported_as_booked(google):
    free(google)
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(
        return_value=httpx.Response(200, json={**event(), "status": "cancelled"})
    )
    google.post(f"{API}/calendars/{AE}/events").mock(return_value=httpx.Response(409, json={}))
    with pytest.raises(CalendarRefused, match="deleted"):
        cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "t", "d")


def test_our_event_at_another_time_is_never_reported_as_this_booking(google):
    google.get(f"{API}/calendars/{AE}/events/{EV}").mock(
        return_value=httpx.Response(200, json=event(start=AT + timedelta(days=1)))
    )
    with pytest.raises(CalendarRefused, match="already on the calendar"):
        cal().book(EV, "rsamady2+alf@gmail.com", AT, 30, "t", "d")
