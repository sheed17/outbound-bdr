from datetime import date

import pytest
from sqlalchemy import select
from test_outbound_day import AUTO, TODAY, add, get, lead, run
from test_workflow import Harness, read

from bdr.models import Contact, Job, Suppression, Trigger
from bdr.outbound.priorities import Account, morning_list, score
from bdr.outbound.tools import add_a_lead, log_a_call, todays_plan, who_to_call


@pytest.fixture
def h(session_factory):
    return Harness(session_factory, autonomy=AUTO)


def calls(h, n=50):
    with h.sf() as s:
        return morning_list(s, h.clock.now, n, h.settings, h.wf.company)


def cid(h, email):
    with h.sf() as s:
        return s.scalars(select(Contact.id).where(Contact.email == email)).one()


@pytest.mark.parametrize(
    "account,points",
    [
        (Account(waiting_reply=True, in_conversation=True), 100),
        (Account(promised_on=TODAY, right_contact_direct=True), 70),
        (Account(comeback_due=True, unanswered=2), 30),
        (Account(office_opening=True, signals=9), 30 + 45),
        (Account(office_opening=True, signals=2, right_contact_direct=True, unanswered=1), 50),
        (Account(promised_on=date(2027, 3, 1)), 0),
    ],
)
def test_scores_are_exact_and_always_have_a_reason(account, points):
    s = score(account, TODAY)
    assert s.points == points and s.reasons


def test_a_reply_beats_any_score_and_the_list_stays_within_capacity(h):
    beta = {"company_name": "Beta", "domain": "beta.test", "first_name": "Sam", "email": "sam@test.com"}
    gamma = {"company_name": "Gamma", "domain": "gamma.test", "first_name": "Lee", "email": "lee@test.com"}
    add(h, lead(), lead(**beta, phone_type="direct"), lead(**gamma, trigger_kind=None))
    run(h)
    h.settings.autonomy = ""  # the answer waits for a person
    h.reply(cid(h, "lee@test.com"), "Tell me more", read("question"))
    h.business_days(1)
    run(h)
    got = calls(h)
    assert [p.name for p in got] == ["Lee", "Sam", "Dana"] and got[0].waiting
    assert len(calls(h, 2)) == 2 and calls(h, 0) == []


def test_a_new_sign_during_the_day_moves_a_company_up(h):
    add(h, lead(), lead(company_name="Beta", domain="beta.test", first_name="Sam", email="sam@test.com"))
    run(h)
    h.business_days(1)
    run(h)
    assert calls(h)[0].name == "Dana"
    with h.sf.begin() as s:
        co = s.scalars(select(Contact).where(Contact.first_name == "Sam")).one().company_id
        s.add(Trigger(company_id=co, kind="hiring", summary="Hiring", occurred_on=date(2027, 2, 10)))
    assert calls(h)[0].name == "Sam"


def test_opted_out_people_leave_the_list_at_once(h):
    add(h, lead())
    run(h)
    h.business_days(1)
    run(h)
    assert len(calls(h)) == 1
    h.wf.opt_out("dana@test.com", "email", "U1")
    assert calls(h) == []


def test_an_unverified_email_becomes_a_call_with_what_to_ask(h):
    add(h, lead(email_status="catch_all", decision="verify_on_call"))
    run(h)
    (p,) = calls(h)
    assert p.lead_id and any("won't write" in r for r in p.reasons)
    assert any("how many people" in r for r in p.reasons)
    assert h.mailer.sends == []


def test_real_people_are_never_on_the_proofs_call_list(h):
    add(h, lead(email="real@northlake.test", email_status="catch_all"))
    assert calls(h) == []


# ------------------------------------------------------------------ tools


def add_by_hand(h, **kw):
    facts = {"company": "Bigco", "first_name": "Max", "email": "max@test.com", "phone": "+14155550111"}
    return add_a_lead(h.sf, "U1", **{**facts, **kw}, settings=h.settings, profile=h.wf.company)


def test_a_lead_added_by_hand_goes_to_a_person_and_is_never_emailed(h):
    said = add_by_hand(h, note="Met at the coffee expo.")
    assert "won't email" in said
    add(h, lead())
    run(h)
    (top, *_) = calls(h)
    assert top.name == "Max" and top.waiting and top.say == "Met at the coffee expo."
    assert not h.sends_to("max@test.com")


def test_adding_someone_who_opted_out_or_is_in_motion_is_refused(h):
    h.wf.opt_out("max@test.com", "email", "U1")
    assert "asked us not to" in add_by_hand(h)
    add(h, lead())
    run(h)
    assert "already working with" in add_by_hand(h, email="dana@test.com", company="Northlake")


def test_a_bad_email_gets_a_plain_answer(h):
    assert add_by_hand(h, email="nope") == "I couldn't save that. Please check: email."


def test_logging_a_call_to_a_lead(h):
    add_by_hand(h)
    lid = calls(h)[0].lead_id

    def log(outcome):
        return log_a_call(h.sf, "U1", f"lead {lid}", outcome, h.clock.now, h.settings)

    assert "comes back on Friday" in log("no_answer") and calls(h) == []
    h.business_days(3)
    assert len(calls(h)) == 1
    log("stop")
    with h.sf() as s:
        assert s.scalars(select(Suppression.value)).all() == ["max@test.com"]
    assert calls(h) == [] and get(h, lid).status == "dropped"


def test_logging_a_call_to_a_contact_goes_through_the_workflow(h):
    add(h, lead())
    run(h)
    log_a_call(h.sf, "U1", "dana@test.com", "no_answer", h.clock.now, h.settings)
    with h.sf() as s:
        (job,) = s.scalars(select(Job).where(Job.kind == "chat_action"))
    assert job.payload["action"] == "call_no_answer" and job.payload["contact_id"] == cid(h, "dana@test.com")


def test_outside_text_cannot_ping_the_channel_or_break_out(h):
    add(h, lead(company_name="<!channel> Evil", email_status="catch_all"))
    run(h)
    with h.sf() as s:
        text = who_to_call(s, h.clock.now, 5, h.settings, h.wf.company)
        text += todays_plan(s, h.clock.now, h.settings, h.wf.company)
    assert "Evil" in text and "<" not in text


def test_the_plan_lists_who_started_who_is_held_and_why(h):
    add(
        h,
        lead(),
        lead(company_name="Beta", domain="beta.test", email="real@beta.test"),
        lead(company_name="Gamma", domain="gamma.test", first_name=None, email=None, email_status=None),
    )
    run(h)
    with h.sf() as s:
        text = todays_plan(s, h.clock.now, h.settings, h.wf.company)
    assert "New companies today (1)\n- Northlake, Dana (Office Manager): new office" in text
    assert "Research only, never emailed in the proof (2)" in text and "Beta" in text
