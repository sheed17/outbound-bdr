"""Memory wired into the real workflow, on fakes."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from test_workflow import PT, Harness, read

from bdr import mcp_tools as tools
from bdr.jobs import run_due_jobs
from bdr.memory.extract import FakeExtractor, Found
from bdr.memory.jobs import memory_handlers
from bdr.memory.store import Memory
from bdr.models import Job, Message, Note, Trigger
from bdr.states import State


@pytest.fixture
def h(session_factory):
    h = Harness(session_factory)
    h.memory = FakeExtractor()
    extra = memory_handlers(session_factory, h.memory, h.settings, h.clock)
    base = h.wf.handlers
    h.wf.handlers = lambda: {**base(), **extra}
    return h


def memories(h):
    with h.sf() as s:
        return list(s.scalars(select(Memory).order_by(Memory.id)))


def june():
    return Found(
        topic="contract_end",
        text="Our contract ends in June.",
        quote="contract ends in June",
        event_date=date(2027, 6, 1),
        told_us_directly=True,
    )


def test_a_reply_is_remembered_after_it_is_read(h):
    cid = h.started()
    h.approve(cid)
    h.memory.queue.append([june()])
    h.reply(cid, "Our contract ends in June.\n\nOn Tue, we wrote:\n> old text", read("objection"))
    (m,) = memories(h)
    assert (m.contact_id, m.said_by, m.said_on) == (cid, "dana@test.com", date(2027, 2, 9))
    assert "old text" not in h.memory.calls[0].text


def test_memory_being_down_never_holds_up_an_answer(h):
    cid = h.started()
    h.approve(cid)
    h.memory.down = True
    h.reply(cid, "Our contract ends in June.", read("objection"))
    assert h.draft(cid).answers_message_id
    h.memory.down = False
    h.memory.queue.append([june()])
    h.advance(minutes=31)
    assert len(memories(h)) == 1


def test_an_unsubscribe_is_never_read_for_facts(h):
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "STOP")
    assert h.memory.calls == [] and h.get(cid).state is State.SUPPRESSED


def test_a_stranger_in_the_thread_is_uncertain_and_not_filed_as_the_contact(h):
    cid = h.started()
    h.approve(cid)
    h.memory.queue.append([june()])
    h.reply(cid, "Our contract ends in June.", read("objection"), sender="other@test.com")
    (m,) = memories(h)
    assert (m.contact_id, m.said_by, m.certainty) == (None, "other@test.com", "uncertain")


def test_a_note_is_remembered_and_look_up_shows_it_fenced(h):
    h.started()
    h.memory.queue.append([june()])
    tools.save_note(h.sf, "U-rep", "dana@test.com", "Dana said our contract ends in June.")
    h.clock.now = datetime.now(UTC)  # notes are stamped with the real time
    with h.sf() as s:
        run_due_jobs(h.sf, {"remember": h.wf.handlers()["remember"]}, h.clock.now + timedelta(minutes=1))
        out = tools.look_up(s, "dana@test.com")
    assert "What we know:" in out
    assert "- <their_words>Our contract ends in June. (<" not in out  # brackets are cleaned
    assert "- <their_words>Our contract ends in June. (" in out


def test_a_note_on_nobody_is_a_style_lesson_and_never_account_memory(h):
    with h.sf.begin() as s:
        note = Note(text="Keep emails short.", by="U-rep")
        s.add(note)
        s.flush()
        payload = {"source_type": "note", "source_id": note.id}
    h.wf.handlers()["remember"](payload)
    assert h.memory.calls == [] and memories(h) == []


def test_an_old_contract_date_brings_them_back_in_may_through_the_normal_approval(h):
    """January: "our contract ends in June". Nobody answers after that. In May a new sequence starts."""
    cid = h.started()
    h.approve(cid)
    h.memory.queue.append([june()])
    h.reply(cid, "Our contract ends in June.", read("soft_no"))
    h.approve(cid)
    h.business_days(3)
    h.business_days(6)
    assert h.get(cid).state is State.ENDED
    sent = len(h.mailer.sends)
    h.clock.now = datetime(2027, 5, 17, 10, tzinfo=PT).astimezone(UTC)
    h.run()
    c = h.get(cid)
    assert (c.sequence_no, c.state) == (2, State.AWAITING_APPROVAL) and len(h.mailer.sends) == sent
    with h.sf() as s:
        assert s.scalars(select(Trigger.summary).where(Trigger.kind == "comeback")).one() == (
            "Dana told us in February 2027: Our contract ends in June."
        )
    h.approve(cid)
    assert len(h.mailer.sends) == sent + 1 and h.mailer.sends[-1]["thread_ref"] is None
    with h.sf.begin() as s:  # the provider gave the comeback its own thread
        first = s.scalar(select(Message).where(Message.idempotency_key == f"{cid}:2:1"))
        first.thread_ref = "thread-new"
    h.business_days(3)
    h.approve(cid)
    assert h.mailer.sends[-1]["thread_ref"] == "thread-new"
    assert h.wf.forgotten_contacts() == []


def test_the_morning_run_is_scheduled_once_for_each_business_day(h):
    memory_handlers(h.sf, h.memory, h.settings, h.clock)
    h.clock.now = datetime(2027, 2, 12, 6, tzinfo=PT).astimezone(UTC)  # a Friday before Presidents' Day
    h.run()
    with h.sf() as s:
        jobs = s.scalars(select(Job).where(Job.kind == "comebacks").order_by(Job.id)).all()
    assert [(j.payload["day"], j.status) for j in jobs] == [("2027-02-10", "done"), ("2027-02-16", "pending")]
    assert jobs[-1].run_at == datetime(2027, 2, 16, 5, 30, tzinfo=PT)
