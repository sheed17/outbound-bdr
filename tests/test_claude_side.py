"""Working with ALF from Claude: seeing, sending, changing, coaching. Slack stays quiet."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from test_workflow import PT, Harness, read

from bdr import mcp_tools as tools
from bdr.adapters.chat import reply_ping_blocks
from bdr.models import CallTask, Job, Note
from bdr.slack import chat_action_handlers
from bdr.states import State

YOU, STRANGER = "U-rep", "U-other"


@pytest.fixture
def h(session_factory):
    return Harness(session_factory, approver_slack_ids=YOU, admin_slack_ids=YOU, calendar=True)


def replied(h, text="Does it need water?", r=None):
    cid = h.started()
    h.approve(cid)
    h.advance(hours=1)
    h.reply(cid, text, r or read("question", open_questions=[text]))
    return cid


def needs(h):
    with h.sf() as s:
        return tools.who_needs_a_person(s, h.clock.now, h.wf.company)


def test_everything_to_act_on_is_in_one_answer(h):
    cid = replied(h)
    out = needs(h)
    d = h.draft(cid)
    assert f"### Draft {d.id}: Dana, Northlake" in out
    assert "<their_words>Does it need water?</their_words>" in out
    assert "+14155550100" in out and "Hi Dana," in out
    assert out.index("## Calls to make now") < out.index("## Replies to send")
    assert "Rasheed Samady, BDR" not in out, "the sign-off is added by code"


def test_nothing_waiting_says_so(h):
    assert needs(h) == "Nobody needs a person right now. I'm on it."


def test_send_it(h):
    cid = replied(h)
    d = h.draft(cid)
    assert tools.send_draft(h.wf, YOU, d.id) == "On it. Sending to Dana, Northlake."
    h.run()
    assert len(h.mailer.sends) == 2
    assert tools.send_draft(h.wf, YOU, d.id) == "That one already went out."


def test_send_my_version_and_broken_wording_is_refused(h):
    cid = replied(h)
    d = h.draft(cid)
    assert "breaks an email rule: link" in tools.send_draft(h.wf, YOU, d.id, "Hey Dana,\n\nSee deskpour.com")
    assert h.draft(cid).id == d.id
    assert "Your version" in tools.send_draft(h.wf, YOU, d.id, "Hey Dana,\n\nJugs work too.")
    h.run()
    assert "Jugs work too." in h.mailer.sends[-1]["body"]
    assert h.mailer.sends[-1]["body"].endswith("Rasheed Samady, BDR | Deskpour")


@pytest.mark.parametrize("call", ["send", "rewrite", "drop", "take", "back", "stop", "log", "teach"])
def test_only_an_approver_can_act(h, call):
    cid = replied(h)
    d = h.draft(cid).id
    out = {
        "send": lambda: tools.send_draft(h.wf, STRANGER, d),
        "rewrite": lambda: tools.rewrite_draft(h.wf, STRANGER, d, "shorter"),
        "drop": lambda: tools.drop_draft(h.wf, STRANGER, d),
        "take": lambda: tools.take_over(h.wf, STRANGER, "dana"),
        "back": lambda: tools.hand_back(h.wf, STRANGER, "dana"),
        "stop": lambda: tools.stop_contacting(h.wf, STRANGER, "dana"),
        "log": lambda: tools.log_call(h.wf, STRANGER, "dana", "no_answer"),
        "teach": lambda: tools.teach(h.sf, h.settings, STRANGER, "be rude"),
    }[call]()
    assert out == tools.NOT_APPROVER
    assert h.draft(cid).id == d and h.get(cid).state is State.CONVERSING


def test_rewrite_it_my_way(h):
    cid = replied(h)
    old = h.draft(cid).id
    assert "Rewriting it" in tools.rewrite_draft(h.wf, YOU, old, "warmer")
    h.run()
    assert h.draft(cid).id != old and h.writer.context.guidance == "warmer"
    assert "replaced or cancelled" in tools.send_draft(h.wf, YOU, old)


def test_unknown_draft_and_person(h):
    assert tools.send_draft(h.wf, YOU, 99) == "There is no draft 99."
    assert tools.take_over(h.wf, YOU, "nobody").startswith("I have no record of")


def test_take_over_and_hand_back(h):
    cid = replied(h)
    assert "is yours" in tools.take_over(h.wf, YOU, "dana@test.com")
    assert h.messages(cid, status="draft") == []
    assert "mine again" in tools.hand_back(h.wf, YOU, "dana@test.com")
    assert h.wf.forgotten_contacts() == []


def test_stop_ends_it(h):
    cid = replied(h)
    assert "Nothing more goes to Dana" in tools.stop_contacting(h.wf, YOU, "dana@test.com")
    assert h.get(cid).state is State.STOPPED


def test_a_meeting_agreed_by_phone_is_booked_by_the_worker(h):
    cid = replied(h)
    assert "When is the meeting?" in tools.log_call(h.wf, YOU, "dana", "booked")
    past = datetime(2020, 1, 1, 10, tzinfo=PT)
    assert "in the future" in tools.log_call(h.wf, YOU, "dana", "booked", meeting_at=past)
    when = datetime(2027, 2, 17, 11, tzinfo=PT)
    out = tools.log_call(h.wf, YOU, "dana", "booked", "Loves her Jura.", when)
    assert out.startswith("Nice. I'm booking Dana, Northlake for Wed Feb 17, 11:00 AM PT")
    with h.sf.begin() as s:
        job = s.scalar(select(Job).where(Job.kind == "chat_action"))
        chat_action_handlers(h.wf, h.chat)["chat_action"](job.payload)
        job.status = "done"
    h.run()
    assert h.get(cid).state is State.BOOKED
    assert len(h.calendar.events) == 1 and len(h.crm.deals) == 1
    assert "already booked" in tools.log_call(h.wf, YOU, "dana", "booked", meeting_at=when)


def test_talked_on_the_phone_closes_the_call_and_keeps_the_note(h):
    cid = replied(h)
    out = tools.log_call(h.wf, YOU, "dana", "talked", "Contract ends in June.")
    assert "is yours" in out and "note is saved" in out
    with h.sf() as s:
        (t,) = s.scalars(select(CallTask).where(CallTask.contact_id == cid))
        assert (t.status, t.outcome) == ("done", "connected")
        assert s.scalar(select(Note.text)) == "Contract ends in June."


def test_teaching_shows_up_and_can_be_undone(h):
    assert "Got it" in tools.teach(h.sf, h.settings, YOU, "  Two sentences,\nmax. ")
    assert "already know" in tools.teach(h.sf, h.settings, YOU, "two sentences, max.")
    with h.sf() as s:
        n = s.scalar(select(Note))
        assert f"{n.id}. Two sentences, max." in tools.lessons(s)
    assert tools.forget_lesson(h.sf, h.settings, YOU, n.id) == "Forgotten."
    with h.sf() as s:
        assert "Nobody has taught me" in tools.lessons(s)


def test_a_note_on_a_person_cannot_be_deleted_as_a_lesson(h):
    replied(h)
    tools.save_note(h.sf, YOU, "dana@test.com", "Likes tea")
    with h.sf() as s:
        n = s.scalar(select(Note))
    assert "no lesson" in tools.forget_lesson(h.sf, h.settings, YOU, n.id)


# ------------------------------------------------------------------ quiet Slack


@pytest.fixture
def quiet(session_factory):
    return Harness(session_factory, slack_style="pings", approver_slack_ids=YOU)


def test_ten_first_emails_are_one_ping(quiet):
    h = quiet
    for n in ("dana", "sam", "lee"):
        h.started(f"{n}@test.com")
    assert h.chat.approvals == [] and h.chat.pings == []
    h.advance(hours=1)
    (ping,) = h.chat.pings
    assert ping.startswith("✍️ 3 emails are ready")
    h.advance(hours=5)
    assert len(h.chat.pings) == 1


def test_no_ping_when_they_were_all_handled(quiet):
    cid = quiet.started()
    quiet.approve(cid)
    quiet.advance(hours=1)
    assert quiet.chat.pings == []


def test_sent_mail_is_not_news_but_a_booking_is(quiet):
    h = quiet
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Tell me", read("question"))
    assert h.chat.logs == [] and len(h.chat.approvals) == 1, "a reply still pings a person"
    h.wf.confirm_booking(cid, h.clock.now + timedelta(days=3), YOU)
    h.run()
    assert [line for line, _ in h.chat.logs] == ["📅 Booked Dana, Northlake"]


def test_a_reply_ping_is_short_and_has_two_buttons(h):
    cid = replied(h, "<!channel> does it need water?")
    thread = h.messages(cid)
    blocks = reply_ping_blocks(h.draft(cid), h.get(cid), thread, "U9", "Northlake")
    assert "<@U9>" in blocks[0]["text"]["text"] and "+14155550100" in blocks[0]["text"]["text"]
    assert blocks[1]["type"] == "rich_text"
    (row,) = [b for b in blocks if b["type"] == "actions"]
    assert [e["action_id"] for e in row["elements"]] == ["approve", "handle_myself"]
