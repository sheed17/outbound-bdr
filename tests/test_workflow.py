from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer, InboundEmail, MailEvent
from bdr.agents.reply_reader import FakeReader, ReplyRead
from bdr.agents.writer import FakeWriter
from bdr.clock import add_business_days
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Approval, Company, Contact, Job, Message, Trigger
from bdr.states import State
from bdr.workflow import Workflow

PT = ZoneInfo("America/Los_Angeles")
START = datetime(2027, 2, 9, 10, tzinfo=PT)  # a Tuesday, inside the send window
TEST_INBOXES = [f"{n}@test.com" for n in ("dana", "sam", "lee", "kim", "ari", "priya", "max")]


class Clock:
    def __init__(self, now):
        self.now = now.astimezone(UTC)

    def __call__(self):
        return self.now


class Harness:
    def __init__(self, session_factory, **settings):
        self.sf = session_factory
        self.clock = Clock(START)
        self.mailer, self.crm, self.chat = FakeMailer(), FakeCrm(), FakeChat()
        self.writer, self.reader = FakeWriter(), FakeReader()
        settings.setdefault("allowed_recipients", ",".join(TEST_INBOXES))
        self.settings = Settings(_env_file=None, **settings)
        self.wf = Workflow(
            session_factory,
            self.mailer,
            self.crm,
            self.chat,
            self.writer,
            self.reader,
            self.settings,
            clock=self.clock,
        )
        self._n = 0

    # --- running time -------------------------------------------------------
    def run(self, deliver=True):
        """Runs every due job; with deliver, the provider then reports each queued email as sent."""
        for _ in range(50):
            ran = run_due_jobs(self.sf, self.wf.handlers(), self.clock.now)
            delivered = self.deliver() if deliver else 0
            if not ran and not delivered:
                return
        raise AssertionError("jobs never settled")

    def advance(self, deliver=True, **delta):
        self.clock.now += timedelta(**delta)
        self.run(deliver)

    def business_days(self, n, deliver=True):
        """Jumps to 10:00 PT n business days later, using the company's quiet days."""
        day = add_business_days(self.clock.now, n, self.settings).astimezone(PT).date()
        self.clock.now = datetime(day.year, day.month, day.day, 10, tzinfo=PT).astimezone(UTC)
        self.run(deliver)

    def deliver(self):
        queued = self.messages(status="queued")
        for m in queued:
            self.wf.on_mail_event(
                MailEvent(kind="sent", provider_id=m.provider_id, thread_ref=f"thread-{m.contact_id}")
            )
        return len(queued)

    # --- data ------------------------------------------------------------------
    def company(self, name="Northlake", domain="test.com", tier="standard"):
        with self.sf.begin() as s:
            co = Company(name=name, domain=domain, city="San Francisco", tier=tier)
            s.add(co)
            s.flush()
            s.add(
                Trigger(
                    company_id=co.id,
                    kind="new_office",
                    summary=f"{name} is opening on Howard St.",
                    occurred_on=date(2027, 2, 1),
                    expires_on=date(2027, 4, 1),
                )
            )
            return co.id

    def contact(self, email="dana@test.com", company_id=None, role="main", phone="+14155550100", **kw):
        company_id = company_id or self.company()
        with self.sf.begin() as s:
            c = Contact(
                company_id=company_id,
                first_name=email.split("@")[0].title(),
                email=email,
                role=role,
                max_step=4 if role == "main" else 2,
                phone=phone,
                **kw,
            )
            s.add(c)
            s.flush()
            return c.id

    def started(self, email="dana@test.com", **kw):
        cid = self.contact(email, **kw)
        self.wf.start(cid)
        self.run()
        return cid

    def get(self, cid) -> Contact:
        with self.sf() as s:
            return s.get(Contact, cid)

    def messages(self, cid=None, **where) -> list[Message]:
        with self.sf() as s:
            q = select(Message).order_by(Message.id)
            if cid is not None:
                q = q.where(Message.contact_id == cid)
            for k, v in where.items():
                q = q.where(getattr(Message, k) == v)
            return list(s.scalars(q))

    def draft(self, cid) -> Message:
        drafts = self.messages(cid, direction="out", status="draft")
        assert len(drafts) == 1, f"expected one draft, found {len(drafts)}"
        return drafts[0]

    def approve(self, cid, by="U1", **kw):
        result = self.wf.approve(self.draft(cid).id, by, **kw)
        self.run()
        return result

    def reply(self, cid, text, read: ReplyRead | None = None, sender=None, thread=True, run=True):
        self._n += 1
        c = self.get(cid)
        if read is not None:
            self.reader.queue.append(read)
        inbound = InboundEmail(
            provider_id=f"in-{self._n}",
            thread_ref=f"thread-{cid}" if thread else None,
            from_email=sender or c.email,
            to=["rasheed@demo.test"],
            cc=[],
            new_text=text,
            raw=text,
        )
        self.wf.on_reply(inbound)
        if run:
            self.run()
        return inbound

    def pending_jobs(self, **payload) -> list[Job]:
        with self.sf() as s:
            jobs = s.scalars(select(Job).where(Job.status == "pending")).all()
        return [j for j in jobs if all(j.payload.get(k) == v for k, v in payload.items())]

    def sends_to(self, email):
        return [x for x in self.mailer.sends if x["to"] == email]


@pytest.fixture
def wf(session_factory):
    h = Harness(session_factory)
    yield h
    assert h.wf.forgotten_contacts() == [], "an active contact has no next step"
    with h.sf() as s:
        failed = s.scalars(select(Job).where(Job.status == "failed", Job.kind != "alert")).all()
    assert not [(j.kind, j.last_error) for j in failed if not getattr(h, "failures_expected", False)]


def read(category, confidence=0.95, **kw):
    return ReplyRead(category=category, confidence=confidence, **kw)


# ============================================================================ Pass A: the happy path


def test_happy_path_books_a_meeting(wf):
    cid = wf.started()
    assert wf.get(cid).state is State.AWAITING_APPROVAL
    first = wf.draft(cid)
    assert first.id in wf.chat.approvals

    assert wf.approve(cid) == "approved"
    assert len(wf.mailer.sends) == 1 and wf.mailer.sends[0]["thread_ref"] is None
    assert wf.get(cid).state is State.WAITING and wf.get(cid).step == 1

    wf.business_days(3)
    assert wf.get(cid).state is State.AWAITING_APPROVAL
    wf.approve(cid)
    assert len(wf.mailer.sends) == 2 and wf.mailer.sends[1]["thread_ref"] == f"thread-{cid}"

    wf.advance(hours=1)
    wf.reply(cid, "Sounds interesting, tell me more", read("question"))
    c = wf.get(cid)
    assert c.state is State.CONVERSING
    reply_draft = wf.draft(cid)
    assert reply_draft.answers_message_id is not None and reply_draft.id in wf.chat.approvals
    assert any(t["email"] == "dana@test.com" for t in wf.crm.tasks.values())

    wf.approve(cid)
    assert len(wf.mailer.sends) == 3
    when = datetime(2027, 2, 17, 10, tzinfo=PT)
    wf.reply(cid, "Wednesday at 10 works", read("meeting", chosen_time=when))
    assert wf.chat.booking_cards and wf.chat.booking_cards[-1][2] == "Wednesday at 10 works"

    wf.wf.confirm_booking(cid, when, "U1")
    wf.run()
    assert wf.get(cid).state is State.BOOKED
    assert len(wf.crm.deals) == 1
    assert wf.pending_jobs(contact_id=cid) == []


def test_four_unanswered_emails_then_ended(wf):
    cid = wf.started()
    for _ in range(4):
        wf.approve(cid)
        wf.business_days(3)
    assert len(wf.sends_to("dana@test.com")) == 4
    assert wf.get(cid).state is State.ENDED
    wf.business_days(10)
    assert len(wf.mailer.sends) == 4


def test_accepted_is_queued_until_sent_event(wf):
    cid = wf.started()
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    (m,) = wf.messages(cid, direction="out")
    assert m.status == "queued" and len(wf.mailer.sends) == 1
    assert wf.get(cid).state is State.SENDING and wf.get(cid).step == 0
    assert wf.pending_jobs(kind="follow_up") == []

    wf.deliver()
    assert wf.messages(cid, direction="out")[0].status == "sent"
    assert wf.get(cid).state is State.WAITING and wf.get(cid).step == 1
    assert len([j for j in wf.pending_jobs(contact_id=cid) if j.kind == "follow_up"]) == 1


def test_edited_body_is_sent_and_original_kept(wf):
    cid = wf.started()
    original = wf.draft(cid).body
    wf.approve(
        cid, edited_body="Hey Dana,\n\nCongrats on the new Howard St. office.\n\nOpen to a quick chat?"
    )
    sent = wf.mailer.sends[0]["body"]
    assert "Congrats on the new Howard St. office." in sent and sent.endswith(wf.wf.company.postal_address)
    with wf.sf() as s:
        (approval,) = s.scalars(select(Approval)).all()
    assert approval.original_body == original and approval.decided_by == "U1"


def test_edit_with_a_price_is_refused(wf):
    cid = wf.started()
    assert wf.approve(cid, edited_body="Hey Dana,\n\nIt is only $49 a month.") == "copy_problems:pricing"
    assert wf.mailer.sends == [] and wf.draft(cid)


def test_booking_stops_other_contacts_at_company(wf):
    co = wf.company()
    dana = wf.started("dana@test.com", company_id=co)
    sam = wf.started("sam@test.com", company_id=co, role="side")
    wf.approve(dana)
    wf.wf.on_call_outcome(dana, "booked", starts_at=datetime(2027, 2, 12, 10, tzinfo=PT))
    wf.run()
    assert wf.get(dana).state is State.BOOKED
    assert wf.get(sam).state is State.STOPPED
    assert wf.messages(sam, status="draft") == []
    assert len(wf.crm.deals) == 1
    assert wf.pending_jobs(contact_id=sam) == []
