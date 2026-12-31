"""A booked meeting is looked after until it is held: the reminder, moving, cancelling, the watch over the
calendar, and what happened. Booked for Thursday, February 11 at 10:00 AM PT; START is Tuesday at 10."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_booking import ALL_AUTO, AT, answer, booking, meeting
from test_workflow import PT, Harness, read

from bdr import meetings_tools as tools
from bdr.adapters.calendar import CalendarRefused
from bdr.agents.reply_reader import ReplyRead
from bdr.jobs import ServiceDown
from bdr.meetings import change_asked
from bdr.models import CallTask, Flag, Job, Meeting
from bdr.states import State

DANA = "dana@test.com"
FRIDAY = datetime(2027, 2, 12, 22, tzinfo=UTC)  # Friday at 2:00 PM PT
BDR = "<@U0D14FACDCL>"


def booked(session_factory, at=AT, **kw):
    h = booking(session_factory, **kw)
    cid = meeting(h, chosen=at)
    if h.messages(cid, direction="out", status="draft"):
        h.wf.approve(answer(h, cid).id, "U1")
        h.run()
    assert h.get(cid).state is State.BOOKED and len(h.calendar.events) == 1
    return h, cid


def rows(h):
    with h.sf() as s:
        return list(s.scalars(select(Meeting).order_by(Meeting.id)))


def the_event(h):
    (ev,) = h.calendar.events.values()
    return ev


def to(h, *when, **kw):
    h.clock.now = datetime(*when, tzinfo=PT).astimezone(UTC)
    h.run(**kw)


def sent(h):
    return [x["body"] for x in h.sends_to(DANA)]


def ask_to_move(h, cid, when=FRIDAY, **kw):
    h.reply(cid, "Something came up, can we do Friday at 2?", read("meeting", chosen_time=when, **kw))


def ask_to_cancel(h, cid, confidence=0.95):
    text = "Sorry, we need to cancel."
    h.reply(cid, text, read("meeting", confidence, meeting_change="cancel"))


def watch(h):
    h.wf.start_watch(h.clock.now)
    h.advance(minutes=16)


# ------------------------------------------------------------------ the reminder


def test_a_reminder_goes_the_business_day_before_naming_the_ae_and_the_time(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    before, written = len(sent(h)), len(h.writer.calls)
    to(h, 2027, 2, 10, 9, 59)
    assert len(sent(h)) == before
    to(h, 2027, 2, 10, 10)
    assert len(sent(h)) == before + 1
    assert "Rasheed Samady" in sent(h)[-1] and "Thursday, February 11 at 10:00 AM PT" in sent(h)[-1]
    assert h.sends_to(DANA)[-1]["thread_ref"] == f"thread-{cid}"  # the same thread
    assert h.get(cid).state is State.BOOKED
    assert len(h.writer.calls) == written  # fixed wording, no model


def test_on_approve_a_person_clicks_the_reminder_first(session_factory):
    h, cid = booked(session_factory)
    before = len(sent(h))
    to(h, 2027, 2, 10, 10)
    (m,) = h.messages(cid, direction="out", status="draft")
    assert len(sent(h)) == before and m.id in h.chat.approvals
    h.wf.approve(m.id, "U1")
    h.run()
    assert len(sent(h)) == before + 1


def test_a_reminder_nobody_approved_is_dropped_before_the_meeting(session_factory):
    h, cid = booked(session_factory)
    to(h, 2027, 2, 10, 10)
    before = len(sent(h))
    to(h, 2027, 2, 11, 8, 1)
    assert not h.messages(cid, status="draft") and len(sent(h)) == before


def test_no_reminder_for_a_meeting_booked_under_24_hours_ahead(session_factory):
    tomorrow = datetime(2027, 2, 10, 9, 30, tzinfo=PT)
    h, cid = booked(session_factory, at=tomorrow, autonomy=ALL_AUTO)
    assert "meeting_reminder" not in {j.kind for j in h.pending_jobs(contact_id=cid)}


def test_the_reminder_for_a_monday_goes_on_the_last_business_day_before(session_factory):
    tuesday = datetime(2027, 2, 16, 10, tzinfo=PT)  # Monday the 15th is a quiet day
    h, cid = booked(session_factory, at=tuesday)
    (job,) = [j for j in h.pending_jobs(contact_id=cid) if j.kind == "meeting_reminder"]
    assert job.run_at == datetime(2027, 2, 12, 10, tzinfo=PT)


def test_the_reminder_passes_the_same_send_checks(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    before = len(sent(h))
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
    to(h, 2027, 2, 10, 10)
    assert len(sent(h)) == before
    h.wf.opt_out(DANA, "email", "U1")
    h.wf.resume_all("U1")
    to(h, 2027, 2, 10, 11)
    assert len(sent(h)) == before


# ------------------------------------------------------------------ moving


def test_a_new_clear_time_moves_the_same_event_then_sends_and_keeps_one_deal(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    m = answer(h, cid)
    assert (m.book_at, h.writer.booked, h.writer.calls[-1][2]) == (FRIDAY, FRIDAY, "reschedule")
    assert the_event(h)["starts_at"] == AT  # nothing moves before the click
    before = len(sent(h))
    h.wf.approve(m.id, "U1")
    h.run()
    assert the_event(h)["starts_at"] == FRIDAY and h.calendar.moves == 1
    assert len(sent(h)) == before + 1 and h.get(cid).state is State.BOOKED
    assert [d["starts_at"] for d in h.crm.deals] == [FRIDAY]
    assert [mt.starts_at for mt in rows(h)] == [FRIDAY]


def test_moving_replaces_the_reminder(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    ask_to_move(h, cid)
    before = len(sent(h))
    to(h, 2027, 2, 10, 10)
    assert len(sent(h)) == before
    to(h, 2027, 2, 11, 10)
    assert "Friday, February 12 at 2:00 PM PT" in sent(h)[-1] and len(sent(h)) == before + 1


def test_on_auto_a_clear_move_needs_no_click_but_a_doubtful_one_does(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    ask_to_move(h, cid)
    assert the_event(h)["starts_at"] == FRIDAY
    h.reply(cid, "Actually can we do 3?", read("meeting", 0.8, chosen_time=FRIDAY + timedelta(hours=1)))
    assert the_event(h)["starts_at"] == FRIDAY and answer(h, cid).id in h.chat.approvals


@pytest.mark.parametrize("busy", [False, True])
def test_no_clear_free_time_offers_two_and_leaves_the_meeting_alone(session_factory, busy):
    h, cid = booked(session_factory)
    if busy:
        h.calendar.busy_times.append((FRIDAY, FRIDAY + timedelta(hours=1)))
    ask_to_move(h, cid, when=FRIDAY if busy else None)
    m = answer(h, cid)
    assert m.book_at is None and len(h.writer.offered) == 2
    before = len(sent(h))
    h.wf.approve(m.id, "U1")
    h.run()
    assert len(sent(h)) == before + 1 and the_event(h)["starts_at"] == AT


def test_a_slot_taken_since_the_draft_moves_nothing_and_is_written_again(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    h.calendar.busy_times.append((FRIDAY, FRIDAY + timedelta(hours=1)))
    before = len(sent(h))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert the_event(h)["starts_at"] == AT and len(sent(h)) == before
    assert answer(h, cid).book_at is None and len(h.writer.offered) == 2


def test_a_refused_move_sends_nothing_and_tells_a_person(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    h.calendar.fail_next = CalendarRefused("403")
    before = len(sent(h))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert len(sent(h)) == before and h.get(cid).open_decision == "calendar_failed"
    assert any("URGENT" in a and "move" in a for a in h.chat.alerts)


def test_an_unclear_move_that_had_worked_is_never_made_twice(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    before = len(sent(h))
    h.calendar.fail_next = ServiceDown("timed out")
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert len(sent(h)) == before
    the_event(h)["starts_at"] = FRIDAY  # the timed-out call had moved it
    h.advance(minutes=31)
    assert h.calendar.moves == 0 and len(sent(h)) == before + 1 and rows(h)[0].starts_at == FRIDAY


def test_a_rejected_change_can_be_redrafted_as_a_change(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    h.wf.reject(answer(h, cid).id, "U1")
    h.run()
    h.wf.decide(cid, "redraft", "U1")
    h.run()
    assert answer(h, cid).book_at == FRIDAY


def test_confirming_the_time_they_already_have_changes_nothing(session_factory):
    h, cid = booked(session_factory)
    h.reply(cid, "See you Thursday at 10!", read("meeting", chosen_time=AT))
    assert not h.messages(cid, status="draft") and the_event(h)["starts_at"] == AT
    assert any(j.kind == "meeting_reminder" for j in h.pending_jobs(contact_id=cid))


@pytest.mark.parametrize(
    ("text", "kw", "want"),
    [
        ("We need to cancel", {}, "cancel"),
        ("Something came up, can we do Thursday?", {}, "move"),
        ("Can we cancel Thursday and meet another day?", {}, "move"),
        ("I can't make it", {}, "move"),
        ("Friday at 2 is better", {"suggested_time": FRIDAY}, "move"),
        ("Do you bring samples?", {}, None),
        ("Looking forward to it", {}, None),
        ("Hope that's fine", {"meeting_change": "cancel"}, "cancel"),
        ("Can we do this in March instead?", {"category": "check_back"}, None),
    ],
)
def test_what_a_booked_person_wants_done(text, kw, want):
    r = ReplyRead(**{"category": "meeting", "confidence": 0.95, **kw})
    assert change_asked(r, text, AT) == want


# ------------------------------------------------------------------ cancelling


def test_a_cancel_takes_the_event_off_tells_our_people_and_offers_two_times(session_factory):
    h, cid = booked(session_factory)
    ask_to_cancel(h, cid)
    assert any(BDR in a and "asked to cancel" in a and "Rasheed Samady" in a for a in h.chat.alerts)
    m = answer(h, cid)
    assert h.writer.calls[-1][2] == "cancelled" and len(h.writer.offered) == 2
    assert h.calendar.events  # rule 1: on approve, a person clicks first
    before = len(sent(h))
    h.wf.approve(m.id, "U1")
    h.run()
    assert not h.calendar.events and len(sent(h)) == before + 1
    assert h.get(cid).state is State.CONVERSING and rows(h)[0].status == "cancelled"
    assert h.crm.deals[0]["outcome"] == "CANCELED" and len(h.crm.deals) == 1
    assert any("is off the calendar" in a for a in h.chat.alerts)
    assert h.wf.forgotten_contacts() == []


def test_on_auto_a_sure_cancel_needs_no_click_but_a_doubtful_one_does(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    ask_to_cancel(h, cid, confidence=0.8)
    assert h.calendar.events and answer(h, cid).id in h.chat.approvals
    ask_to_cancel(h, cid)
    assert not h.calendar.events and h.get(cid).state is State.CONVERSING


def test_a_refused_cancel_sends_nothing_and_the_meeting_stands(session_factory):
    h, cid = booked(session_factory)
    ask_to_cancel(h, cid)
    h.calendar.fail_next = CalendarRefused("403")
    before = len(sent(h))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert h.calendar.events and len(sent(h)) == before and h.get(cid).state is State.BOOKED


def test_booking_again_after_a_cancel_makes_a_new_event_under_the_same_deal(session_factory):
    h, cid = booked(session_factory)
    ask_to_cancel(h, cid)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    h.reply(cid, "Friday at 2 works", read("meeting", chosen_time=FRIDAY))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert the_event(h)["starts_at"] == FRIDAY and h.get(cid).state is State.BOOKED
    assert [(mt.round, mt.status) for mt in rows(h)] == [(1, "cancelled"), (2, "booked")]
    (deal,) = h.crm.deals
    assert (deal["starts_at"], deal["outcome"]) == (FRIDAY, "SCHEDULED")


def test_a_person_can_book_again_by_hand_after_a_loss(session_factory):
    h, cid = booked(session_factory)
    ask_to_cancel(h, cid)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert h.wf.confirm_booking(cid, FRIDAY, "U1") == "booked"
    assert h.wf.confirm_booking(cid, FRIDAY, "U2") == "already_booked"
    h.run()
    assert the_event(h)["starts_at"] == FRIDAY and len(h.crm.deals) == 1


def test_unsubscribing_while_booked_is_permanent_and_leaves_the_meeting_to_a_person(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    before = len(sent(h))
    h.reply(cid, "unsubscribe")
    assert h.get(cid).state is State.SUPPRESSED and h.calendar.events
    assert any("Keep the meeting or cancel it?" in a for a in h.chat.alerts)
    h.calendar.deleted.update(h.calendar.events)
    h.calendar.events.clear()
    watch(h)
    to(h, 2027, 2, 11, 18)
    h.wf.record_meeting(cid, "no_show", "U1")
    h.business_days(5)
    assert len(sent(h)) == before and rows(h)[0].meeting_outcome == "no_show"


# ------------------------------------------------------------------ the watch


def respond(h, who, what):
    the_event(h).setdefault("responses", {})[who] = what


def test_a_guest_who_declines_pings_the_bdr_and_starts_one_note(session_factory):
    h, cid = booked(session_factory)
    respond(h, DANA, "declined")
    watch(h)
    h.advance(minutes=45)
    assert len([a for a in h.chat.alerts if BDR in a and "declined" in a]) == 1
    assert h.get(cid).state is State.CONVERSING and h.writer.calls[-1][2] == "rebook"
    assert answer(h, cid).book_at is None and len(h.writer.offered) == 2


def test_a_declined_event_is_removed_once_a_new_one_is_booked(session_factory):
    h, cid = booked(session_factory)
    respond(h, DANA, "declined")
    watch(h)
    h.reply(cid, "Friday at 2 is better", read("meeting", chosen_time=FRIDAY))
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert the_event(h)["starts_at"] == FRIDAY


def test_a_decline_with_a_new_time_by_email_is_one_move_not_two_notes(session_factory):
    h, cid = booked(session_factory)
    ask_to_move(h, cid)
    respond(h, DANA, "declined")
    watch(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.advance(minutes=31)
    assert the_event(h)["starts_at"] == FRIDAY and h.get(cid).state is State.BOOKED


def test_a_deleted_event_pings_a_person_and_starts_one_note(session_factory):
    h, cid = booked(session_factory)
    h.calendar.deleted.update(h.calendar.events)
    h.calendar.events.clear()
    watch(h)
    h.advance(minutes=30)
    assert len([a for a in h.chat.alerts if "deleted" in a]) == 1
    assert answer(h, cid) and rows(h)[0].status == "deleted"


def test_an_ae_who_declines_pings_a_person_once_and_the_meeting_stands(session_factory):
    h, cid = booked(session_factory)
    respond(h, "rasheed@trydeskpour.work", "declined")
    watch(h)
    h.advance(minutes=45)
    assert len([a for a in h.chat.alerts if "Who takes it?" in a]) == 1
    assert h.get(cid).state is State.BOOKED


def test_a_meeting_moved_by_hand_on_the_calendar_is_followed(session_factory):
    h, cid = booked(session_factory)
    the_event(h)["starts_at"] = FRIDAY
    watch(h)
    assert rows(h)[0].starts_at == FRIDAY and h.crm.deals[0]["starts_at"] == FRIDAY


def test_an_unreadable_event_tells_a_person_once_a_day_and_loses_nothing(session_factory):
    h, cid = booked(session_factory)
    h.calendar.events.clear()  # no record at all, which is not the same as deleted
    watch(h)
    h.advance(minutes=45)
    assert len([a for a in h.chat.alerts if "can't be checked" in a]) == 1
    assert h.get(cid).state is State.BOOKED


def test_a_restart_never_starts_a_second_watch(session_factory):
    h = booking(session_factory)
    h.wf.ensure_schedules(h.clock.now)
    h.wf.ensure_schedules(h.clock.now + timedelta(minutes=3))
    assert len([j for j in h.pending_jobs() if j.kind == "meeting_watch"]) == 1


# ------------------------------------------------------------------ after the meeting


def test_a_no_show_drafts_one_note_with_two_times_and_pings_the_bdr_to_call(session_factory):
    h, cid = booked(session_factory)
    to(h, 2027, 2, 11, 11)
    assert h.wf.record_meeting(cid, "no_show", "U1") == "recorded"
    assert h.wf.record_meeting(cid, "held", "U1") == "already_no_show"
    h.run()
    assert h.get(cid).state is State.CONVERSING and h.writer.calls[-1][2] == "rebook"
    assert answer(h, cid) and len(h.writer.offered) == 2
    assert any(BDR in a and "Call +14155550100" in a for a in h.chat.alerts)
    with h.sf() as s:
        assert "no_show" in [t.reason for t in s.scalars(select(CallTask).where(CallTask.status == "open"))]
    assert h.crm.deals[0]["outcome"] == "NO_SHOW" and h.wf.forgotten_contacts() == []


def test_on_auto_a_no_show_note_goes_by_itself_in_working_hours(session_factory):
    h, cid = booked(session_factory, autonomy=ALL_AUTO)
    to(h, 2027, 2, 11, 19)
    before = len(sent(h))
    h.wf.record_meeting(cid, "no_show", "U1")
    h.run()
    assert len(sent(h)) == before
    to(h, 2027, 2, 12, 9)
    assert len(sent(h)) == before + 1


def test_a_no_show_booked_by_phone_with_no_inbound_email_still_gets_the_note(session_factory):
    h = booking(session_factory)
    cid = h.started()
    h.approve(cid)
    h.wf.on_call_outcome(cid, "booked", AT)
    to(h, 2027, 2, 11, 11)
    h.wf.record_meeting(cid, "no_show", "U1")
    h.run()
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert h.sends_to(DANA)[-1]["thread_ref"] == f"thread-{cid}" and h.wf.forgotten_contacts() == []


def test_a_no_show_with_no_email_thread_goes_to_a_person(session_factory):
    h = booking(session_factory)
    cid = h.contact()
    h.wf.on_call_outcome(cid, "booked", AT)
    to(h, 2027, 2, 11, 11)
    h.wf.record_meeting(cid, "no_show", "U1")
    h.run()
    assert h.get(cid).open_decision == "meeting_lost" and not sent(h)


def test_held_is_recorded_and_nobody_is_asked_or_written_to(session_factory):
    h, cid = booked(session_factory)
    to(h, 2027, 2, 11, 10, 45)
    before = len(sent(h))
    assert h.wf.record_meeting(cid, "held", "U1") == "recorded"
    to(h, 2027, 2, 11, 18)
    assert rows(h)[0].meeting_outcome == "held" and h.crm.deals[0]["outcome"] == "COMPLETED"
    assert not [x for x in h.chat.logs if "held?" in x[0]]
    h.business_days(5)
    assert len(sent(h)) == before and h.get(cid).state is State.BOOKED


def test_an_outcome_before_the_meeting_or_without_one_is_not_recorded(session_factory):
    h, cid = booked(session_factory)
    assert h.wf.record_meeting(cid, "held", "U1") == "not_yet"
    other = h.contact("sam@test.com")
    assert h.wf.record_meeting(other, "held", "U1") == "no_meeting"


def test_nobody_said_so_one_quiet_question_that_evening(session_factory):
    h, cid = booked(session_factory)
    alerts = len(h.chat.alerts)
    to(h, 2027, 2, 11, 17, 30)
    h.business_days(3)
    assert len([x for x in h.chat.logs if "Was today's meeting held?" in x[0]]) == 1
    assert not [a for a in h.chat.alerts[alerts:] if "held" in a]


def test_without_a_calendar_a_meeting_still_gets_its_reminder_and_outcome(session_factory):
    h = Harness(session_factory, autonomy="first_email=auto,follow_up=auto")
    cid = h.started()
    h.wf.confirm_booking(cid, AT, "U1")
    to(h, 2027, 2, 10, 10)
    assert "Rasheed Samady" in sent(h)[-1]
    to(h, 2027, 2, 11, 11)
    assert h.wf.record_meeting(cid, "no_show", "U1") == "recorded"
    h.run()
    assert answer(h, cid) and len(h.crm.deals) == 1


def test_a_meeting_booked_before_all_this_gets_its_timers_from_the_watch(session_factory):
    h, cid = booked(session_factory)
    with h.sf.begin() as s:
        for j in s.scalars(select(Job).where(Job.kind.in_(("meeting_ask", "meeting_reminder")))):
            s.delete(j)
    watch(h)
    kinds = {j.kind for j in h.pending_jobs(contact_id=cid)}
    assert {"meeting_ask", "meeting_reminder"} <= kinds


# ------------------------------------------------------------------ the Claude side


def test_claude_lists_meetings_and_records_an_outcome(session_factory):
    h, cid = booked(session_factory)
    with h.sf() as s:
        out = tools.upcoming_meetings(s, h.clock.now)
    assert "Thu Feb 11, 10:00 AM PT  Dana, Northlake" in out and "not answered yet" in out
    assert "still to come" in tools.record_meeting(h.sf, "U1", "Dana", "held", h.clock.now)
    to(h, 2027, 2, 11, 11)
    with h.sf() as s:
        assert "Nobody has said yet" in tools.upcoming_meetings(s, h.clock.now)
    assert "no-show" in tools.record_meeting(h.sf, "U1", "Northlake", "no-show", h.clock.now)
    h.run()
    assert rows(h)[0].meeting_outcome == "no_show" and h.get(cid).state is State.CONVERSING
    assert 'Say "held"' in tools.record_meeting(h.sf, "U1", "Dana", "maybe")
