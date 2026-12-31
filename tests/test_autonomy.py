"""Autonomy levels: `approve` (a person clicks first) or `auto` (ALF does it itself). Rule 1."""

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from test_workflow import Harness, read

from bdr.autonomy import level_for, sure_enough_to_send
from bdr.config import Settings
from bdr.models import Approval, Flag
from bdr.states import State

ALL_AUTO = "first_email=auto,follow_up=auto,reply=auto,booking=auto"


def sent_to(h, email="dana@test.com"):
    return [x for x in h.mailer.sends if x["to"] == email]


def approvals(h):
    with h.sf() as s:
        return list(s.scalars(select(Approval).order_by(Approval.id)))


# ------------------------------------------------------------------ the setting


def test_every_action_starts_on_approve():
    s = Settings(_env_file=None)
    assert {a: level_for(s, a) for a in ("first_email", "follow_up", "reply", "booking")} == dict.fromkeys(
        ("first_email", "follow_up", "reply", "booking"), "approve"
    )


def test_an_unknown_action_or_level_is_refused():
    with pytest.raises(ValidationError, match="unknown action"):
        Settings(_env_file=None, autonomy="everything=auto")
    with pytest.raises(ValidationError, match="approve or auto"):
        Settings(_env_file=None, autonomy="first_email=yolo")


def test_live_mode_refuses_auto_until_john_agrees_in_writing():
    with pytest.raises(ValidationError, match="John"):
        Settings(_env_file=None, mode="live", company="brewbird", autonomy="follow_up=auto")
    assert level_for(Settings(_env_file=None, mode="live", company="brewbird"), "follow_up") == "approve"


# ------------------------------------------------------------------ cold emails and follow-ups


def test_on_approve_a_person_clicks_first(session_factory):
    h = Harness(session_factory)
    h.started()
    assert h.chat.approvals and not h.mailer.sends


def test_on_auto_the_first_email_goes_by_itself_and_is_logged(session_factory):
    h = Harness(session_factory, autonomy="first_email=auto")
    cid = h.started()
    assert len(sent_to(h)) == 1 and not h.chat.approvals
    (a,) = approvals(h)
    assert (a.decision, a.decided_by) == ("approved", "auto")
    assert any("Dana" in t and "Northlake" in t and "automatically" in t for t in h.chat.alerts)
    assert h.get(cid).state is State.WAITING


def test_follow_ups_have_their_own_level(session_factory):
    h = Harness(session_factory, autonomy="follow_up=auto")
    cid = h.started()
    assert not h.mailer.sends  # email 1 still waits for a person
    h.approve(cid)
    h.business_days(3)
    assert [x["subject"].startswith("Re:") for x in sent_to(h)] == [False, True]
    assert [a.decided_by for a in approvals(h)] == ["U1", "auto"]


def test_auto_never_skips_allowed_recipients(session_factory):
    h = Harness(session_factory, autonomy=ALL_AUTO, allowed_recipients="sam@test.com")
    cid = h.started()
    assert not h.mailer.sends
    assert h.get(cid).state is State.STOPPED


def test_auto_waits_while_sending_is_paused(session_factory):
    h = Harness(session_factory, autonomy="first_email=auto")
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
    h.started()
    assert not h.mailer.sends


def test_auto_never_emails_an_opted_out_person(session_factory):
    h = Harness(session_factory, autonomy=ALL_AUTO)
    cid = h.started()
    h.reply(cid, "Please stop emailing me", read("unsubscribe"))
    h.business_days(5)
    assert len(sent_to(h)) == 1 and h.get(cid).state is State.SUPPRESSED


# ------------------------------------------------------------------ replies


def _answered(h, text, r):
    cid = h.started()
    h.reply(cid, text, r)
    return cid, [x for x in sent_to(h) if x["message_id"] != sent_to(h)[0]["message_id"]]


def test_a_reply_alf_is_sure_about_goes_by_itself(session_factory):
    h = Harness(session_factory, autonomy=ALL_AUTO)
    cid, answers = _answered(
        h, "Does it need a water line?", read("question", open_questions=["Does it need a water line?"])
    )
    assert len(answers) == 1 and not [m for m in h.chat.approvals if m != h.messages(cid)[0].id]
    assert any("Answered" in t and "automatically" in t for t in h.chat.alerts)


@pytest.mark.parametrize(
    ("text", "r"),
    [
        ("How much does it cost per month?", read("question", open_questions=["How much does it cost?"])),
        ("What are the contract terms?", read("question", open_questions=["What are the contract terms?"])),
        ("We just signed with another vendor.", read("objection")),
        ("Can we talk Tuesday at 10am?", read("meeting", time_constraints="Tuesday at 10am")),
        ("Hmm, maybe?", read("question", confidence=0.8)),
    ],
)
def test_pricing_contracts_objections_meetings_and_doubt_go_to_a_bdr(session_factory, text, r):
    h = Harness(session_factory, autonomy=ALL_AUTO)
    cid, answers = _answered(h, text, r)
    assert answers == []
    assert h.draft(cid).answers_message_id is not None  # the hand-off carries a suggested answer
    assert len(h.chat.approvals) == 1  # the reply card, for a person


def test_sure_enough_needs_a_safe_kind_high_confidence_and_no_money_talk():
    assert sure_enough_to_send(read("soft_no", 0.95), "Not right now, we're happy with our setup.")
    assert not sure_enough_to_send(read("soft_no", 0.85), "Not right now.")
    assert not sure_enough_to_send(read("question", 0.95), "Is there a discount for a year up front?")
    assert not sure_enough_to_send(read("sensitive", 0.99), "Where did you get my email?")
    assert not sure_enough_to_send(None, "Hi")


def test_an_auto_approved_email_held_by_a_long_pause_is_redrafted_not_sent(session_factory):
    h = Harness(session_factory, autonomy="first_email=auto")
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
    cid = h.started()
    (old,) = h.messages(cid, direction="out")
    h.advance(days=7)  # paused for a week: the draft's date has passed
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="false"))
    h.advance(minutes=16)
    sent = sent_to(h)
    assert len(sent) == 1 and sent[0]["message_id"] != old.id
    assert [m.status for m in h.messages(cid, direction="out")][0] == "cancelled"


@pytest.mark.parametrize(
    "text", ["Is this a bot?", "Are you a real person?", "Is this AI?", "Automated email?"]
)
def test_asking_if_it_is_a_machine_always_goes_to_a_person(text):
    assert not sure_enough_to_send(read("question", 0.99), text)
