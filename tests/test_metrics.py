"""Results: the funnel, calls, speed, spend and the weekly report."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from test_workflow import PT, START, Harness, read

from bdr import metrics
from bdr.jobs import enqueue
from bdr.models import AgentRun, CallTask, Company, Contact, Message, Trigger

SINCE, UNTIL = START - timedelta(days=1), START + timedelta(days=6)
MEETING_AT = datetime(2027, 2, 17, 10, tzinfo=PT)


@pytest.fixture
def h(session_factory):
    return Harness(session_factory)


def sync(h):
    """Jobs are stamped with the real clock; the harness runs on its own. Line them up."""
    with h.sf.begin() as s:
        s.execute(text("update jobs set created_at = run_at"))


def one(h, by=None, since=SINCE, until=UNTIL):
    sync(h)
    with h.sf() as s:
        return metrics.funnel(s, since, until, by)


def seed(sf, n, kind="new_office", at=START, replied=0, category="question", template="t-1@v1"):
    """n companies with one contact each, all emailed at `at`; the first `replied` of them wrote back."""
    with sf.begin() as s:
        first = s.query(Contact).count()
        for i in range(first, first + n):
            co = Company(name=f"Co {i}", domain=f"co{i}.test")
            s.add(co)
            s.flush()
            s.add(Trigger(company_id=co.id, kind=kind, summary="x", occurred_on=date(2027, 1, 5)))
            c = Contact(company_id=co.id, first_name="Pat", email=f"p{i}@co{i}.test", title="Office Manager")
            s.add(c)
            s.flush()
            s.add(
                Message(
                    contact_id=c.id, direction="out", step=1, status="sent", body="Hey", template=template,
                    created_at=at, sent_at=at, sender="a@us.test",
                )
            )  # fmt: skip
            if i - first < replied:
                s.add(
                    Message(
                        contact_id=c.id, direction="in", status="received", body="Hi", category=category,
                        read={"category": category, "confidence": 0.95}, created_at=at + timedelta(hours=1),
                    )
                )  # fmt: skip


def test_the_funnel_counts_contacts_not_emails(h):
    cid = h.started()
    h.approve(cid)
    h.business_days(3)
    h.approve(cid)
    h.advance(hours=1)
    h.reply(cid, "What does it cost?", read("question"))
    h.reply(cid, "And how big is it?", read("question"))
    (row,) = one(h)
    assert (row.started, row.emailed, row.replied, row.interested) == (1, 1, 1, 1)
    assert (row.meetings, row.deals, row.opted_out, row.bounced) == (0, 0, 0, 0)


def test_an_empty_database_gives_one_row_of_zeros(h):
    (row,) = one(h)
    assert row.key == "all" and row.emailed == 0 and row.rate("replied") == "nobody emailed yet"


def test_an_auto_reply_is_not_a_reply_and_an_unsure_reading_is_not_interest(h):
    dana, sam = h.started(), h.started("sam@test.com")
    h.approve(dana)
    h.approve(sam)
    h.reply(dana, "I am away", read("auto_reply"))
    h.reply(sam, "hm", read("question", confidence=0.4))
    (row,) = one(h)
    assert (row.replied, row.interested) == (1, 0)


def test_a_meeting_and_its_deal_are_credited_to_the_trigger_that_started_it(h):
    cid = h.started()
    h.approve(cid)
    with h.sf.begin() as s:  # a newer trigger, found after ALF had already written
        co = s.get(Contact, cid).company_id
        s.add(
            Trigger(
                company_id=co, kind="funding", summary="x", occurred_on=date(2027, 2, 9),
                created_at=START + timedelta(hours=1),
            )
        )  # fmt: skip
    h.advance(hours=2)
    h.wf.confirm_booking(cid, MEETING_AT, "U1")
    h.run()
    (row,) = one(h, "trigger")
    assert (row.key, row.meetings, row.deals) == ("new_office", 1, 1)


def test_a_deal_made_the_week_after_is_not_a_second_meeting(h):
    cid = h.started()
    h.approve(cid)
    h.wf.confirm_booking(cid, MEETING_AT, "U1")
    h.run()
    sync(h)
    with h.sf.begin() as s:
        s.execute(text("update external_refs set created_at = :t"), {"t": UNTIL + timedelta(days=1)})
    (row,) = one(h, since=UNTIL, until=UNTIL + timedelta(days=7))
    assert (row.meetings, row.deals) == (0, 1)


def test_opt_outs_and_bounces_count_once_each(h):
    from bdr.adapters.mailer import MailEvent

    dana, sam = h.started(), h.started("sam@test.com")
    h.approve(dana)
    h.approve(sam)
    h.reply(dana, "unsubscribe")
    h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref=f"thread-{sam}"))
    h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref=f"thread-{sam}"))
    h.run()
    (row,) = one(h)
    assert (row.opted_out, row.bounced) == (1, 1)


def test_someone_blocked_before_we_ever_wrote_is_not_an_opt_out(h):
    h.contact()
    h.wf.opt_out("test.com", "domain", "U1")
    h.run()
    (row,) = one(h)
    assert row.opted_out == 0


def test_by_template_a_reply_belongs_to_the_last_email_they_had(h):
    cid = h.started()
    h.approve(cid)
    h.business_days(3)
    h.approve(cid)
    h.advance(hours=1)
    h.reply(cid, "Tell me more", read("question"))
    rows = {r.key: r for r in one(h, "template")}
    assert (rows["fake-1@v1"].emailed, rows["fake-1@v1"].replied) == (1, 0)
    assert (rows["fake-2@v1"].emailed, rows["fake-2@v1"].replied) == (1, 1)


def test_by_inbox_and_by_title(h):
    cid = h.started(title="Senior Workplace Manager")
    h.approve(cid)
    (inbox,) = one(h, "inbox")
    (title,) = one(h, "title")
    assert inbox.key == h.get(cid).sender and title.key == "office or workplace"


@pytest.mark.parametrize(
    "title,group",
    [
        ("Office Manager & Executive Assistant", "office or workplace"),
        ("Chief Executive Officer", "executive"),
        ("Chief of Staff", "assistant or chief of staff"),
        ("Director of Facilities", "facilities or real estate"),
        ("VP People", "people or HR"),
        ("Operations Manager", "operations"),
        ("Barista", "other"),
        (None, "no title"),
    ],
)
def test_titles_fall_into_the_teams_groups(title, group):
    assert metrics.title_group(title) == group


def test_an_unknown_grouping_is_refused(db):
    with pytest.raises(ValueError, match="trigger, title, template, inbox"):
        metrics.funnel(db, SINCE, UNTIL, "colour")


def test_a_rate_from_under_100_contacts_is_too_early(session_factory):
    seed(session_factory, 99, replied=3)
    with session_factory() as s:
        (row,) = metrics.funnel(s, SINCE, UNTIL)
    assert row.rate("replied") == "3 of 99, too early for a rate"
    seed(session_factory, 1)
    with session_factory() as s:
        (row,) = metrics.funnel(s, SINCE, UNTIL)
    assert row.rate("replied") == "3.0% (3 of 100)"


def test_a_reply_to_last_weeks_email_never_pushes_a_rate_over_what_was_emailed(session_factory):
    seed(session_factory, 1, at=SINCE - timedelta(minutes=30), replied=1)
    seed(session_factory, 2)
    with session_factory() as s:
        (row,) = metrics.funnel(s, SINCE, UNTIL)
    assert row.replied == 1 and row.rate("replied").startswith("0 of 2")


def test_calls_are_counted_by_reason_when_they_were_made(h):
    dana, sam = h.started(), h.started("sam@test.com")
    h.approve(dana)
    h.approve(sam)
    h.reply(dana, "Tell me more", read("question"))  # opens a call task
    h.wf.on_call_outcome(dana, "no_answer")
    h.wf.on_call_outcome(sam, "booked", starts_at=MEETING_AT)
    h.run()
    sync(h)
    with h.sf() as s:
        rows = {r.reason: r for r in metrics.calls(s, SINCE, UNTIL)}
        assert not metrics.calls(s, UNTIL, UNTIL + timedelta(days=7))
    assert (rows["interested_reply"].made, rows["interested_reply"].unanswered) == (1, 1)
    assert (rows["logged"].conversations, rows["logged"].meetings) == (1, 1)


def test_calls_get_rates_per_100_only_after_100_calls():
    few, many = metrics.CallRow("follow_up", 40, 30, 10, 1), metrics.CallRow("follow_up", 200, 150, 50, 10)
    assert metrics.calls_line(few).endswith("10 answered, 1 meeting (too early for rates)")
    assert metrics.calls_line(many).endswith("(per 100 calls: 75 unanswered, 25 answered, 5 meetings)")


def test_a_meeting_booked_by_email_does_not_invent_a_phone_call(h):
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Wednesday at 10 works", read("meeting", chosen_time=MEETING_AT))
    h.wf.confirm_booking(cid, MEETING_AT, "U1")
    h.run()
    sync(h)
    with h.sf() as s:
        assert s.query(CallTask).filter_by(outcome="booked").count() == 1  # closed by the booking
        assert metrics.calls(s, SINCE, UNTIL) == []


def test_a_call_that_booked_before_the_time_was_known_is_a_call(h):
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Tell me more", read("question"))
    h.wf.on_call_outcome(cid, "booked")
    h.wf.confirm_booking(cid, MEETING_AT, "U1")
    h.run()
    sync(h)
    with h.sf() as s:
        (row,) = metrics.calls(s, SINCE, UNTIL)
    assert (row.made, row.meetings) == (1, 1)


def test_minutes_to_the_first_human_action_ignores_what_alf_did_by_itself(h):
    dana, sam = h.started(), h.started("sam@test.com")
    lee = h.started("lee@test.com")
    for cid in (dana, sam, lee):
        h.approve(cid)
        h.reply(cid, "Tell me more", read("question"))
    h.wf.approve(h.draft(sam).id, "auto")
    h.clock.now += timedelta(minutes=20)
    h.wf.approve(h.draft(dana).id, "U1")
    h.clock.now += timedelta(minutes=70)
    with h.sf() as s:
        speed = metrics.speed_to_human(s, SINCE, h.clock.now)
    assert speed.minutes == [20] and speed.median == 20
    assert speed.by_alf == 1 and speed.waiting == [90]


def test_a_click_in_slack_is_a_human_action(h):
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Tell me more", read("question"))
    at = h.clock.now + timedelta(minutes=5)
    with h.sf.begin() as s:
        enqueue(s, "chat_action", {"action": "take_call", "contact_id": cid, "by": "U1"}, run_at=at)
    sync(h)
    with h.sf() as s:
        assert metrics.speed_to_human(s, SINCE, UNTIL).minutes == [5]


def test_spend_is_model_cost_and_cost_per_meeting(h):
    cid = h.started()
    h.approve(cid)
    with h.sf.begin() as s:
        for cost, at in ((0.5, START), (0.25, START), (9, UNTIL)):
            s.add(AgentRun(agent="w", model="m", input={}, output={}, cost_usd=cost, created_at=at))
    with h.sf() as s:
        assert metrics.spend(s, SINCE, UNTIL) == metrics.Spend(0.75, 0)
        assert metrics.Spend(0.75, 0).per_meeting is None
    h.wf.confirm_booking(cid, MEETING_AT, "U1")
    h.run()
    sync(h)
    with h.sf() as s:
        assert metrics.spend(s, SINCE, UNTIL).per_meeting == 0.75


# ------------------------------------------------------------------ the weekly report

FRIDAY = datetime(2027, 2, 12, 16, tzinfo=PT).astimezone(UTC)


def report(sf, now=FRIDAY):
    with sf() as s:
        return metrics.weekly_report(s, now)


def test_the_weekly_report_compares_two_weeks_and_names_one_change(h, session_factory):
    seed(session_factory, 12, replied=2)
    seed(session_factory, 9, kind="return_to_office")
    seed(session_factory, 5, at=START - timedelta(days=7), replied=1)
    out = report(session_factory)
    assert "Interested: 2 (last week 1)" in out and "Emailed: 21 (last week 5)" in out
    assert "What worked: new office: 0 meetings and 2 interested from 12 people emailed" in out
    assert "What didn't: return to office: 9 people emailed, nobody interested. Too early to drop it." in out
    assert out.count("Change one thing:") == 1
    assert "see HubSpot" in out and "test inbox" in out
    assert "open" not in out.lower() and len(out.split()) < 200


def test_an_empty_week_is_reported_honestly(session_factory):
    out = report(session_factory)
    assert "Meetings booked: 0 (last week 0)" in out
    assert "What worked: nothing to point to yet." in out
    assert "Change one thing: start more people" in out


def test_slow_answers_to_interested_people_are_the_first_thing_to_change(session_factory):
    seed(session_factory, 3, replied=3)
    assert "2 of 3" not in report(session_factory)
    assert "Change one thing: call interested people within an hour. 3 of 3 waited longer" in report(
        session_factory
    )


def test_bounces_come_before_everything_else(h, session_factory):
    seed(session_factory, 3, replied=3)
    with session_factory.begin() as s:
        for mid in (1, 3):
            enqueue(s, "alert", {"text": "x"}, run_at=START, dedupe_key=f"bounce:{mid}")
    sync(h)
    assert "Change one thing: check addresses before sending. 2 of 3" in report(session_factory)


def test_waiting_drafts_are_the_thing_to_change_when_nothing_went_out(h):
    h.started()
    assert "Change one thing: approve the waiting drafts. 1 is waiting" in report(h.sf)


def test_the_longest_report_stays_under_200_words(h, session_factory):
    long = "a_very_long_trigger_name_with_many_words_in_it_for_the_test"
    seed(session_factory, 120, replied=4)
    seed(session_factory, 110, kind=long)
    with session_factory.begin() as s:
        s.add(AgentRun(agent="w", model="m", input={}, output={}, cost_usd=12.5, created_at=START))
    assert len(report(session_factory).split()) < 200


def test_the_report_uses_a_handful_of_queries_whatever_the_size(session_factory, engine):
    from sqlalchemy import event

    seen = []
    seed(session_factory, 150, replied=20)
    event.listen(engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
    report(session_factory)
    assert len(seen) < 80
