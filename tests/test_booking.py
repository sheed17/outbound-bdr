"""Calendar booking (plan 4 Task 3, trimmed for the proof). ALF works out the time and checks the account
executive's calendar. Free: one card, Send and book, which makes the Meet invite first, then sends the
reply, then the HubSpot deal. Busy or unclear: a reply offering two free times."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_workflow import Harness, read

from bdr.adapters.calendar import CalendarRefused, event_id
from bdr.jobs import ServiceDown
from bdr.models import Approval, CallTask, ExternalRef, Flag
from bdr.states import State

AT = datetime(2027, 2, 11, 18, tzinfo=UTC)  # Thursday, February 11 at 10:00 AM PT; START is Tue Feb 9
ALL_AUTO = "first_email=auto,follow_up=auto,reply=auto,booking=auto"


def booking(session_factory, **kw):
    return Harness(session_factory, calendar=True, **kw)


def meeting(h, chosen=AT, suggested=None, confidence=0.95, text="Can we talk Thursday at 10am?"):
    cid = h.started()
    if h.messages(cid, direction="out", status="draft"):
        h.approve(cid)
    h.reply(cid, text, read("meeting", confidence, chosen_time=chosen, suggested_time=suggested))
    return cid


def answer(h, cid):
    drafts = [m for m in h.messages(cid, direction="out", status="draft") if m.answers_message_id]
    assert len(drafts) == 1, drafts
    return drafts[0]


def refs(h, prefix):
    with h.sf() as s:
        return [r.key for r in s.scalars(select(ExternalRef)) if r.key.startswith(prefix)]


# ------------------------------------------------------------------ the time is clear and free


def test_a_free_time_gets_one_card_with_the_reply_ready_to_send_and_book(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    m = answer(h, cid)
    assert m.book_at == AT
    assert h.writer.booked == AT  # the reply confirms that exact time
    assert m.id in h.chat.approvals and not h.chat.booking_cards
    assert not h.calendar.events and not h.crm.deals  # nothing happens before the click


def test_send_and_book_makes_the_invite_first_then_sends_then_makes_the_deal(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    (ev,) = h.calendar.events.values()
    assert (ev["attendee"], ev["starts_at"], ev["minutes"], ev["title"]) == (
        "dana@test.com",
        AT,
        30,
        "Northlake | Deskpour",
    )
    assert "Rasheed" not in ev["description"]  # the prospect sees it: nothing internal
    assert [x["body"].count("Google Meet invite") for x in h.sends_to("dana@test.com")][-1] == 1
    assert [d["starts_at"] for d in h.crm.deals] == [AT]
    assert h.get(cid).state is State.BOOKED
    assert refs(h, "calendar:") == [f"calendar:{cid}:1"]


def test_the_invite_never_goes_to_an_address_off_allowed_recipients(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.calendar.allowed = frozenset({"sam@test.com"})
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert not h.calendar.events and not h.crm.deals
    assert len(h.sends_to("dana@test.com")) == 1  # only email 1: the reply promising an invite stays unsent
    assert h.get(cid).open_decision == "calendar_failed"
    assert any("urgent" in t.lower() for t in h.chat.alerts)


def test_a_calendar_failure_means_no_reply_no_deal_and_a_person_is_told(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.calendar.fail_next = CalendarRefused("Google Calendar 403 on POST: insufficient permission")
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert not h.crm.deals and len(h.sends_to("dana@test.com")) == 1
    assert any(r == "calendar_failed" for _, r, _ in h.chat.decision_cards)
    assert h.get(cid).state is State.CONVERSING  # the meeting is not booked; a person takes it from here


def test_calendar_down_waits_and_retries_without_sending(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.calendar.fail_next = ServiceDown("Google Calendar 503")
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert not h.calendar.events and len(h.sends_to("dana@test.com")) == 1
    h.advance(minutes=31)
    assert len(h.calendar.events) == 1 and len(h.sends_to("dana@test.com")) == 2 and len(h.crm.deals) == 1


def test_a_slot_taken_since_the_draft_is_checked_again_and_redrafted_with_two_free_times(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.calendar.busy_times.append((AT - timedelta(minutes=15), AT + timedelta(minutes=15)))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert not h.calendar.events and len(h.sends_to("dana@test.com")) == 1
    again = answer(h, cid)
    assert again.book_at is None and len(h.writer.offered) == 2
    assert any("no longer free" in t for t in h.chat.alerts)


def test_a_double_click_still_makes_one_invite_one_reply_and_one_deal(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    mid = answer(h, cid).id
    assert h.wf.approve(mid, "U1") == "approved"
    assert h.wf.approve(mid, "U2") == "already_approved"
    h.run()
    assert len(h.calendar.events) == 1 and len(h.crm.deals) == 1 and len(h.sends_to("dana@test.com")) == 2


def test_nothing_is_booked_while_sending_is_paused(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert not h.calendar.events
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="false"))
    h.advance(minutes=16)
    assert len(h.calendar.events) == 1


# ------------------------------------------------------------------ busy or unclear


def test_a_busy_time_gets_a_reply_offering_two_free_times(session_factory):
    h = booking(session_factory)
    h.calendar.busy_times.append((AT, AT + timedelta(hours=1)))
    cid = meeting(h)
    m = answer(h, cid)
    assert m.book_at is None and h.writer.booked is None
    assert len(h.writer.offered) == 2
    for t in h.writer.offered:
        assert all(end <= t or start >= t + timedelta(minutes=30) for start, end in h.calendar.busy_times)


def test_offered_times_skip_busy_slots(session_factory):
    h = booking(session_factory)
    cid = h.started()
    h.approve(cid)
    from bdr.clock import offer_slots

    first, _ = offer_slots(h.clock.now, h.settings)
    h.calendar.busy_times.append((first, first + timedelta(hours=1)))
    h.reply(cid, "Sure, let's find a time", read("meeting"))
    assert first not in h.writer.offered and len(h.writer.offered) == 2


def test_a_suggested_time_is_booked_only_when_free(session_factory):
    h = booking(session_factory)
    cid = meeting(h, chosen=None, suggested=AT, text="Thursday morning works")
    assert answer(h, cid).book_at == AT


@pytest.mark.parametrize(
    "when",
    [
        datetime(2027, 2, 11, 4, tzinfo=UTC),  # 8 PM PT the night before: outside working hours
        datetime(2027, 2, 9, 18, 30, tzinfo=UTC),  # half an hour from now: too soon to prepare
        datetime(2027, 2, 13, 18, tzinfo=UTC),  # a Saturday
    ],
)
def test_a_time_outside_working_hours_or_too_soon_is_never_booked(session_factory, when):
    h = booking(session_factory)
    cid = meeting(h, chosen=when)
    assert answer(h, cid).book_at is None and len(h.writer.offered) == 2


def test_an_unreadable_calendar_offers_two_times_and_says_so(session_factory):
    h = booking(session_factory)
    h.calendar.fail_busy = CalendarRefused("free/busy failed: notFound")
    cid = meeting(h)
    assert answer(h, cid).book_at is None
    assert any("calendar" in t.lower() for t in h.chat.alerts)


# ------------------------------------------------------------------ on auto


def test_booking_on_auto_books_a_clear_free_time_with_no_click(session_factory):
    h = booking(session_factory, autonomy=ALL_AUTO)
    cid = meeting(h)
    assert len(h.calendar.events) == 1 and len(h.crm.deals) == 1 and h.get(cid).state is State.BOOKED
    with h.sf() as s:
        assert "auto" in [a.decided_by for a in s.scalars(select(Approval))]
    assert ("📅 Booked Dana, Northlake", "For Thursday, February 11 at 10:00 AM PT, by ALF.") in h.chat.logs


def test_on_auto_a_doubtful_or_priced_meeting_still_goes_to_a_person(session_factory):
    h = booking(session_factory, autonomy=ALL_AUTO)
    cid = meeting(h, confidence=0.8)
    assert not h.calendar.events and answer(h, cid).id in h.chat.approvals


def test_on_auto_a_weekday_and_time_this_week_books_but_a_later_one_goes_to_a_person(session_factory):
    h = booking(session_factory, autonomy=ALL_AUTO)
    cid = meeting(h, chosen=None, suggested=AT)  # "Thursday at 10am", two days away
    assert len(h.calendar.events) == 1 and h.get(cid).state is State.BOOKED


def test_on_auto_a_guessed_time_more_than_a_week_out_goes_to_a_person(session_factory):
    h = booking(session_factory, autonomy=ALL_AUTO)
    cid = meeting(h, chosen=None, suggested=AT + timedelta(days=14))
    m = answer(h, cid)
    assert not h.calendar.events and m.book_at == AT + timedelta(days=14) and m.id in h.chat.approvals


@pytest.mark.parametrize(
    ("by", "says"), [("auto", "by ALF"), ("U0D14FACDCL", "by Rasheed Samady"), ("U-else", "by a teammate")]
)
def test_the_prep_note_names_who_booked_never_a_slack_id(session_factory, by, says):
    note = booking(session_factory).wf._booked_by(by)
    assert says in note and "U0D" not in note and "auto" not in note


def test_booking_needs_its_own_level_even_when_replies_are_auto(session_factory):
    h = booking(session_factory, autonomy="first_email=auto,reply=auto")
    cid = meeting(h)
    assert not h.calendar.events and answer(h, cid).book_at == AT


# ------------------------------------------------------------------ a person books (call card, picker)


def test_a_call_booking_also_makes_the_invite_before_the_deal(session_factory):
    h = booking(session_factory)
    cid = h.started()
    h.approve(cid)
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    assert len(h.calendar.events) == 1 and len(h.crm.deals) == 1


def test_a_call_booking_whose_calendar_fails_makes_no_deal(session_factory):
    h = booking(session_factory)
    cid = h.started()
    h.approve(cid)
    h.calendar.fail_next = CalendarRefused("403")
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    assert not h.crm.deals and any(r == "calendar_failed" for _, r, _ in h.chat.decision_cards)


# ------------------------------------------------------------------ the deal: credit and HubSpot


def test_the_deal_credits_a_bdr_from_the_start_and_records_alfs_part(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    (deal,) = h.crm.deals
    assert deal["credit"].bdr == "Rasheed Samady"  # a person, set in the same call that creates the deal
    assert deal["credit"].alf_sourced is True
    assert "new_office" in deal["credit"].trigger


def test_the_call_task_is_closed_once_the_meeting_is_booked(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    with h.sf() as s:
        (task,) = s.scalars(select(CallTask).where(CallTask.contact_id == cid))
        assert task.status == "open"
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    with h.sf() as s:
        task = s.get(CallTask, task.id)
    assert (task.status, task.outcome) == ("done", "booked")
    assert h.crm.completed == [task.external_id]


def test_the_deal_carries_a_call_prep_note(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    note = h.crm.deals[0]["notes"]
    for part in (
        "Booked",
        "Thursday, February 11 at 10:00 AM PT",
        "Dana",
        "+14155550100",
        "Northlake",
        "Howard St",
        "Can we talk Thursday at 10am?",
    ):
        assert part in note, part


def test_the_invite_is_made_with_our_stable_id(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert list(h.calendar.events) == [event_id(f"booking:{cid}:1")]
