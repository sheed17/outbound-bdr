"""A "not now" gets a call first; ALF answers by itself when nobody takes it (relay 015)."""

from datetime import timedelta

import pytest
from sqlalchemy import select
from test_workflow import Harness, read

from bdr.adapters.chat import call_first_blocks
from bdr.models import CallTask, Contact
from bdr.slack import chat_action_handlers
from bdr.states import State

NOT_NOW = "We're happy with our setup right now, maybe down the road."


@pytest.fixture
def h(session_factory):
    h = Harness(session_factory, call_first_minutes=30, reply_owner_slack_id="UOWNER")
    yield h
    assert h.wf.forgotten_contacts() == [], "an active contact has no next step"


def replied(h, text=NOT_NOW, r=None, **kw):
    cid = h.started(**kw)
    h.approve(cid)
    h.advance(hours=1)
    h.reply(cid, text, r or read("soft_no"))
    return cid


def click(h, action, cid):
    chat_action_handlers(h.wf, h.chat)["chat_action"](
        {"action": action, "by": "U1", "contact_id": cid, "channel": "C", "ts": "1"}
    )
    h.run()
    return h.chat.finished[-1][2]


def drafts(h, cid):
    return [m for m in h.messages(cid, status="draft") if m.answers_message_id]


def test_a_not_now_pings_a_person_and_alf_waits_half_an_hour(h):
    cid = replied(h)
    ((email, owner, at),) = h.chat.call_first
    assert (email, owner) == ("dana@test.com", "UOWNER")
    assert at == h.clock.now + timedelta(minutes=30)
    assert h.chat.call_cards == [], "one card, not two"
    assert drafts(h, cid) == []
    h.advance(minutes=29)
    assert drafts(h, cid) == []
    h.advance(minutes=1)
    assert len(drafts(h, cid)) == 1


def test_interest_with_no_question_also_gets_a_call(h):
    replied(h, "Sounds interesting", read("question"))
    assert len(h.chat.call_first) == 1


@pytest.mark.parametrize(
    "r",
    [
        read("question", open_questions=["Do you clean the machine?"]),
        read("meeting"),
        read("objection"),
        read("soft_no", confidence=0.5),
    ],
)
def test_everything_else_is_answered_at_once(h, r):
    replied(h, "Do you clean the machine?", r)
    assert h.chat.call_first == []


def test_a_firm_no_stays_automatic(h):
    cid = replied(h, "Not interested.", read("firm_no"))
    assert h.chat.call_first == [] and h.get(cid).state is State.STOPPED


def test_no_phone_or_do_not_call_means_no_ping_and_no_wait(h):
    cid = replied(h, phone=None)
    assert h.chat.call_first == [] and len(drafts(h, cid)) == 1
    other = replied(h, email="sam@test.com", do_not_call=True)
    assert h.chat.call_first == [] and len(drafts(h, other)) == 1


def test_taking_it_holds_alf_until_handed_back(h):
    cid = replied(h)
    assert "<@U1> has this one" in click(h, "take_call", cid)
    assert h.get(cid).open_decision == "owner_handling"
    h.advance(hours=3)
    assert drafts(h, cid) == [] and len(h.mailer.sends) == 1
    assert "already has this one" in click(h, "take_call", cid)


def test_taking_it_after_the_draft_cancels_the_draft(h):
    cid = replied(h)
    h.advance(minutes=30)
    assert "has this one" in click(h, "take_call", cid)
    assert drafts(h, cid) == []


def test_taking_it_too_late_says_alf_answered(h):
    cid = replied(h)
    h.advance(minutes=30)
    h.approve(cid)
    assert "already answered" in click(h, "take_call", cid)
    assert h.get(cid).open_decision is None


def test_no_answer_makes_alf_write_back_now(h):
    cid = replied(h)
    click(h, "call_no_answer", cid)
    assert len(drafts(h, cid)) == 1


def test_booking_or_stopping_on_the_call_sends_nothing(h):
    cid = replied(h)
    click(h, "call_booked", cid)
    h.advance(hours=1)
    assert h.get(cid).state is State.BOOKED and len(h.mailer.sends) == 1


def test_a_new_reply_replaces_the_wait(h):
    cid = replied(h)
    h.reply(cid, "Actually, do you clean it?", read("question", open_questions=["Do you clean it?"]))
    assert len(drafts(h, cid)) == 1
    h.advance(minutes=31)
    assert len(drafts(h, cid)) == 1


def test_an_evening_reply_waits_for_working_hours(h):
    cid = h.started()
    h.approve(cid)
    h.advance(hours=9)  # 7 PM
    h.reply(cid, NOT_NOW, read("soft_no"))
    ((_, _, at),) = h.chat.call_first
    assert at - h.clock.now == timedelta(hours=14, minutes=30)  # 9:30 AM


def test_an_open_call_task_becomes_urgent_instead_of_doubling(h):
    cid = replied(h)
    with h.sf() as s:
        (task,) = s.scalars(select(CallTask).where(CallTask.contact_id == cid))
    assert (task.reason, task.status) == ("call_first", "open")


def test_the_card_shows_their_words_as_plain_text():
    c = Contact(id=7, first_name="Dana", last_name="R", email="d@t.com", phone="+1415", title="Ops")
    from datetime import UTC, datetime

    blocks = call_first_blocks(
        c, "North<lake", "soft_no", "<!channel> not now", "U9", datetime(2027, 2, 9, 19, tzinfo=UTC)
    )
    assert "<@U9>" in blocks[0]["text"]["text"] and "North&lt;lake" in blocks[0]["text"]["text"]
    assert blocks[2]["type"] == "rich_text"
    assert [b["action_id"] for b in blocks[-1]["elements"]][0] == "take_call"
