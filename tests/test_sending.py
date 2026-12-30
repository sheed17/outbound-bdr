"""Sending inboxes, the daily limit, threading, unclear sends, bounces and polling, with the fake mailer."""

import re
from datetime import timedelta

from sqlalchemy import select
from test_workflow import TEST_INBOXES, Harness, read

from bdr.adapters.chat import approval_blocks
from bdr.adapters.mailer import MailEvent
from bdr.company import SendingInbox, load_company
from bdr.models import Job
from bdr.states import State

A, B = "rasheed@deskpour.work", "rasheed@trydeskpour.work"


def harness(session_factory, inboxes=None, limit=None, **settings):
    h = Harness(session_factory, **settings)
    if inboxes or limit:
        listed = inboxes or [A, B]
        rows = [SendingInbox(email=e, daily_limit=limit or 20) for e in listed]
        h.wf.company = load_company("demo").model_copy(update={"sending_inboxes": rows})
    return h


def approve_and_run(h, cid, deliver=True):
    h.wf.approve(h.draft(cid).id, "U1")
    h.run(deliver)


def test_the_demo_profile_lists_both_inboxes_at_twenty_a_day():
    company = load_company("demo")
    assert [(i.email, i.daily_limit) for i in company.sending_inboxes] == [(A, 20), (B, 20)]


def test_new_contacts_go_to_the_least_used_inbox(session_factory):
    h = harness(session_factory)
    dana, sam, lee = (h.started(e) for e in TEST_INBOXES[:3])
    assert [h.get(c).sender for c in (dana, sam, lee)] == [A, B, A]  # ties go to the first listed


def test_a_contact_keeps_their_inbox_for_the_whole_sequence(session_factory):
    h = harness(session_factory)
    dana = h.started("dana@test.com")
    approve_and_run(h, dana)
    for e in TEST_INBOXES[1:4]:  # A gets busier than B
        h.started(e)
    h.business_days(3)
    approve_and_run(h, dana)
    assert [x["sender"] for x in h.sends_to("dana@test.com")] == [A, A]


def test_everyone_at_a_company_hears_from_the_same_inbox(session_factory):
    h = harness(session_factory)
    h.started("dana@test.com")  # takes A, so B is now the least used
    co = h.company("Brightline")
    sam = h.started("sam@test.com", company_id=co)
    lee = h.contact("lee@test.com", company_id=co, role="side")
    with h.sf.begin() as s:
        from bdr.models import Contact

        h.wf._assign_inbox(s, s.get(Contact, lee))
    assert h.get(sam).sender == B and h.get(lee).sender == B


def test_a_third_inbox_in_the_profile_is_used_with_no_code_change(session_factory):
    third = "rasheed.s@deskpour.work"
    h = harness(session_factory, inboxes=[A, B, third])
    senders = [h.get(h.started(e)).sender for e in TEST_INBOXES[:3]]
    assert senders == [A, B, third]


def test_the_approval_card_shows_the_sending_inbox(session_factory):
    h = harness(session_factory)
    cid = h.started("dana@test.com")
    blocks = approval_blocks(h.draft(cid), h.get(cid), None)
    assert any(A in str(b) for b in blocks)


def test_the_daily_limit_holds_new_contacts_until_tomorrow(session_factory):
    h = harness(session_factory, inboxes=[A], limit=2)
    dana, sam, lee = (h.started(e) for e in TEST_INBOXES[:3])
    for cid in (dana, sam, lee):
        approve_and_run(h, cid)
    assert len(h.mailer.sends) == 2 and not h.sends_to("lee@test.com")
    assert any("daily limit" in a for a in h.chat.alerts)
    h.advance(days=1)
    assert len(h.sends_to("lee@test.com")) == 1


def test_follow_ups_count_toward_the_limit_and_go_first(session_factory):
    h = harness(session_factory, inboxes=[A], limit=2)
    dana = h.started("dana@test.com")
    approve_and_run(h, dana)
    h.business_days(3)  # Dana's follow-up is drafted and waiting for approval
    sam, lee = h.started("sam@test.com"), h.started("lee@test.com")
    approve_and_run(h, sam)  # 0 sent today + 1 follow-up reserved: room for one new contact
    approve_and_run(h, lee)  # now full: Lee waits
    approve_and_run(h, dana)  # the follow-up still has its place
    assert len(h.sends_to("dana@test.com")) == 2
    assert len(h.sends_to("sam@test.com")) == 1 and not h.sends_to("lee@test.com")
    approve_and_run(h, h.started("kim@test.com"))
    assert not h.sends_to("kim@test.com")  # Sam and Dana's follow-up used today's two


def test_answers_to_a_reply_are_not_counted_or_held(session_factory):
    h = harness(session_factory, inboxes=[A], limit=1)
    dana = h.started("dana@test.com")
    approve_and_run(h, dana)
    h.reply(dana, "What does it cost?", read("question"))
    assert h.get(dana).state is State.CONVERSING
    approve_and_run(h, dana)
    assert len(h.sends_to("dana@test.com")) == 2


def test_each_email_has_our_message_id_before_it_is_sent(session_factory):
    h = harness(session_factory)
    approve_and_run(h, h.started())
    assert re.fullmatch(r"<bdr-[0-9a-f]{32}@deskpour\.work>", h.mailer.sends[0]["rfc822_id"])


def test_sent_only_once_the_provider_confirms_it(session_factory):
    h = harness(session_factory)
    cid = h.started()
    h.mailer.sent_on_check["fake-1"] = MailEvent(
        kind="sent", provider_id="fake-1", thread_ref="gmail-thread", rfc822_id="<real@deskpour.work>"
    )
    approve_and_run(h, cid, deliver=False)
    (m,) = h.messages(cid, direction="out")
    assert (m.status, m.thread_ref, m.rfc822_id) == ("sent", "gmail-thread", "<real@deskpour.work>")


def test_unconfirmed_stays_queued(session_factory):
    h = harness(session_factory)
    cid = h.started()
    approve_and_run(h, cid, deliver=False)
    assert h.messages(cid, direction="out")[0].status == "queued"


def test_follow_ups_go_into_the_same_thread(session_factory):
    h = harness(session_factory)
    cid = h.started()
    h.mailer.sent_on_check["fake-1"] = MailEvent(
        kind="sent", provider_id="fake-1", thread_ref="gmail-thread", rfc822_id="<real@deskpour.work>"
    )
    approve_and_run(h, cid, deliver=False)
    first = h.mailer.sends[0]
    h.business_days(3, deliver=False)
    approve_and_run(h, cid, deliver=False)
    follow = h.mailer.sends[1]
    assert follow["thread_ref"] == "gmail-thread"
    assert follow["references"] == ["<real@deskpour.work>"]
    assert follow["subject"] == f"Re: {first['subject']}"


def test_a_timeout_found_in_sent_is_marked_sent(session_factory):
    h = harness(session_factory)
    cid = h.started()
    m = h.draft(cid)
    h.mailer.fail_after_accept = TimeoutError("read timed out")
    h.mailer.in_sent_folder[m.id] = MailEvent(kind="sent", provider_id="gm-1", thread_ref="t-1")
    approve_and_run(h, cid, deliver=False)
    (m,) = h.messages(cid, direction="out")
    assert (m.status, m.provider_id) == ("sent", "gm-1")
    assert h.get(cid).state is State.WAITING and len(h.mailer.sends) == 1


def test_a_timeout_not_found_in_sent_goes_to_a_person_and_is_never_resent(session_factory):
    h = harness(session_factory)
    cid = h.started()
    h.mailer.fail_after_accept = TimeoutError("read timed out")
    approve_and_run(h, cid, deliver=False)
    (m,) = h.messages(cid, direction="out")
    assert m.status == "needs_human"
    assert any(r == "send_unknown" for _, r, _ in h.chat.decision_cards)
    h.advance(days=2, deliver=False)
    assert len(h.mailer.sends) == 1


def test_a_bounce_in_our_thread_stops_the_contact_once(session_factory):
    h = harness(session_factory)
    cid = h.started()
    approve_and_run(h, cid)
    for _ in range(2):  # the same bounce, seen by two polls
        h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref=f"thread-{cid}"))
    h.run()
    assert h.get(cid).state is State.STOPPED
    assert sum("bounced" in a for a in h.chat.alerts) == 1


def test_a_bounce_found_by_our_message_id(session_factory):
    h = harness(session_factory)
    cid = h.started()
    approve_and_run(h, cid)
    ours = h.mailer.sends[0]["rfc822_id"]
    h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref="some-other-thread", rfc822_id=ours))
    h.run()
    assert h.get(cid).state is State.STOPPED


def test_a_bounce_we_cannot_place_goes_to_a_person(session_factory):
    h = harness(session_factory)
    h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref="unknown-thread"))
    h.run()
    assert any("couldn't match a bounce" in a for a in h.chat.alerts)


def test_a_reply_from_the_base_address_of_a_plus_address_is_theirs(session_factory):
    h = harness(session_factory, allowed_recipients="dana+demo@test.com")
    cid = h.started("dana+demo@test.com")
    approve_and_run(h, cid)
    h.reply(cid, "What does it cost?", read("question"), sender="Dana@Test.com")
    assert h.get(cid).state is State.CONVERSING and h.draft(cid).answers_message_id


def test_a_stranger_in_our_thread_goes_to_a_person(session_factory):
    h = harness(session_factory)
    cid = h.started()
    approve_and_run(h, cid)
    h.reply(cid, "What does it cost?", read("question"), sender="boss@test.com")
    assert h.get(cid).state is State.HUMAN_HOLD
    assert not h.messages(cid, direction="out", status="draft")


def test_a_reply_outside_our_threads_needs_an_exact_address(session_factory):
    h = harness(session_factory, allowed_recipients="dana+demo@test.com")
    cid = h.started("dana+demo@test.com")
    approve_and_run(h, cid)
    h.reply(cid, "Hi", sender="dana@test.com", thread=False)
    assert any("matches no contact" in a for a in h.chat.alerts)


def _poll_jobs(h):
    with h.sf() as s:
        return list(s.scalars(select(Job).where(Job.kind == "mail_poll", Job.status == "pending")))


def test_demo_mode_checks_for_replies_every_minute(session_factory):
    h = harness(session_factory, demo_mode=True)
    h.mailer.polls = True
    h.wf.ensure_schedules()
    h.run()
    (job,) = _poll_jobs(h)
    assert job.run_at - h.clock.now <= timedelta(minutes=1)


def test_normal_mode_checks_every_fifteen_minutes(session_factory):
    h = harness(session_factory)
    h.mailer.polls = True
    h.wf.ensure_schedules()
    h.run()
    (job,) = _poll_jobs(h)
    assert job.run_at - h.clock.now == timedelta(minutes=15)


def test_cold_email_waits_while_polling_is_stale(session_factory):
    h = harness(session_factory)
    h.mailer.polls = True
    cid = h.started()
    approve_and_run(h, cid)
    assert not h.mailer.sends  # never polled: we couldn't hear a reply or bounce
    h.wf.ensure_schedules()
    h.advance(minutes=15)
    assert len(h.mailer.sends) == 1
    h.advance(hours=2)  # polls keep running, so nothing goes stale
    assert all(j.run_at > h.clock.now for j in _poll_jobs(h))


def test_the_poll_finds_replies(session_factory):
    from bdr.adapters.mailer import InboundEmail

    h = harness(session_factory)
    h.mailer.polls = True
    h.wf.ensure_schedules()
    cid = h.started()
    approve_and_run(h, cid)
    h.reader.queue.append(read("question"))
    inbound = InboundEmail(
        provider_id="gm-in-1",
        thread_ref=f"thread-{cid}",
        from_email="dana@test.com",
        to=[A],
        cc=[],
        new_text="What does it cost?",
        raw="What does it cost?",
    )
    h.mailer.events.append(MailEvent(kind="reply", provider_id="gm-in-1", inbound=inbound))
    h.advance(minutes=15)
    assert h.get(cid).state is State.CONVERSING
    h.advance(minutes=15)  # seen again by the overlapping poll: stored once
    assert len(h.messages(cid, direction="in")) == 1


def test_an_alert_five_days_before_the_trial_ends(session_factory):
    h = harness(session_factory)
    h.mailer.polls = True
    h.mailer.trial_end = (h.clock.now + timedelta(days=4)).date()
    h.wf.ensure_schedules()
    h.run()
    h.advance(minutes=15)
    assert sum("trial ends" in a for a in h.chat.alerts) == 1


# ------------------------------------------------------------------ the head engineer's three checks


def test_a_signed_out_inbox_waits_while_the_other_sends_with_one_alert_a_day(session_factory):
    h = harness(session_factory)
    h.mailer.polls = True
    h.wf.ensure_schedules()
    h.run()
    h.mailer.inbox_problems[B] = "Google refused its token (invalid_grant)"
    dana, sam = h.started("dana@test.com"), h.started("sam@test.com")
    assert (h.get(dana).sender, h.get(sam).sender) == (A, B)
    approve_and_run(h, dana)
    approve_and_run(h, sam)
    assert len(h.sends_to("dana@test.com")) == 1 and not h.sends_to("sam@test.com")
    for _ in range(4):  # an hour of polls
        h.advance(minutes=15)
    assert sum("can't sign in" in a for a in h.chat.alerts) == 1
    assert not [j for j in h.pending_jobs() if j.kind == "send" and j.attempts]  # no retries used
    h.mailer.inbox_problems.clear()  # signed in again
    h.advance(minutes=15)
    assert len(h.sends_to("sam@test.com")) == 1


def test_the_first_poll_ignores_mail_already_in_the_inbox(session_factory):
    from bdr.adapters.mailer import InboundEmail

    h = harness(session_factory)
    h.mailer.polls = True
    cid = h.started("dana@test.com")

    def reply(n, at):
        inbound = InboundEmail(
            provider_id=f"old-{n}",
            thread_ref=None,
            from_email="dana@test.com",
            to=[A],
            cc=[],
            new_text="Works",
            raw="Works",
        )
        return MailEvent(kind="reply", provider_id=f"old-{n}", inbound=inbound, at=at)

    h.mailer.events.append(reply(1, h.clock.now - timedelta(hours=2)))  # e.g. a live-check reply
    h.wf.ensure_schedules()
    h.run()
    assert not h.messages(cid, direction="in")
    h.mailer.events.append(reply(2, h.clock.now + timedelta(minutes=5)))
    h.advance(minutes=15)
    assert [m.provider_id for m in h.messages(cid, direction="in")] == ["old-2"]


def test_a_worker_that_died_mid_send_finds_it_in_sent_and_never_resends(session_factory):
    import pytest
    from test_workflow import Crash

    h = harness(session_factory)
    cid = h.started()
    m = h.draft(cid)
    h.mailer.fail_after_accept = Crash()
    h.mailer.in_sent_folder[m.id] = MailEvent(kind="sent", provider_id="gm-7", thread_ref="t-7")
    h.wf.approve(m.id, "U1")
    with pytest.raises(Crash):
        h.run()
    h.advance(minutes=10)  # the lease expires; the job runs again after the restart
    (m,) = h.messages(cid, direction="out")
    assert (m.status, m.provider_id) == ("sent", "gm-7")
    assert len(h.mailer.sends) == 1 and h.get(cid).state is State.WAITING
