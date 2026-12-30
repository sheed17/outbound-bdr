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


# ======================================== Pass A: the happy path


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


# ======================================== Pass B: nothing goes out that should not


class Crash(BaseException):
    """The process dies: not an Exception, so nothing in our code catches it."""


def _to_second_draft(wf, cid):
    wf.approve(cid)
    wf.business_days(3)
    return wf.draft(cid)


def test_double_approve_sends_once(wf):
    cid = wf.started()
    mid = wf.draft(cid).id
    assert wf.wf.approve(mid, "U1") == "approved"
    assert wf.wf.approve(mid, "U1") == "already_approved"
    assert wf.wf.approve(mid, "U2") == "already_approved"
    wf.run()
    assert len(wf.mailer.sends) == 1


def test_crash_after_send_is_not_resent(wf):
    cid = wf.started()
    wf.mailer.fail_after_accept = Crash()
    wf.wf.approve(wf.draft(cid).id, "U1")
    with pytest.raises(Crash):
        wf.run()
    wf.advance(minutes=10)  # the lease expires; another worker picks the job up
    wf.advance(days=1)
    assert len(wf.mailer.sends) == 1
    (m,) = wf.messages(cid, direction="out")
    assert m.status == "needs_human"
    assert [d for d in wf.chat.decision_cards if d[1] == "send_unknown"][:1]
    assert len([d for d in wf.chat.decision_cards if d[1] == "send_unknown"]) >= 1
    assert wf.get(cid).state is State.HUMAN_HOLD


def test_timeout_is_never_resent_and_not_sent_needs_new_approval(wf):
    cid = wf.started()
    wf.mailer.fail_next = TimeoutError("provider timed out")
    wf.approve(cid)
    assert wf.messages(cid, direction="out")[0].status == "needs_human" and wf.mailer.sends == []
    wf.wf.decide(cid, "not_sent", "U1")
    wf.run()
    assert wf.mailer.sends == [] and wf.get(cid).state is State.AWAITING_APPROVAL
    wf.approve(cid)
    assert len(wf.mailer.sends) == 1


def test_provider_rejection_is_retried(wf):
    from bdr.adapters.mailer import MailRejected

    cid = wf.started()
    wf.mailer.fail_next = MailRejected("rate limited")
    wf.approve(cid)
    assert wf.mailer.sends == [] and wf.messages(cid, direction="out")[0].status == "approved"
    wf.advance(minutes=2)
    assert len(wf.mailer.sends) == 1


def test_approve_while_reply_unread_sends_nothing(wf):
    cid = wf.started()
    second = _to_second_draft(wf, cid)
    wf.reader.down = True
    wf.reply(cid, "Actually, can you tell me more?", read("question"))
    wf.wf.approve(second.id, "U1")
    wf.advance(minutes=20)
    assert len(wf.mailer.sends) == 1
    wf.reader.down = False
    wf.advance(minutes=31)
    assert len(wf.mailer.sends) == 1
    assert {m.id: m.status for m in wf.messages(cid)}[second.id] == "cancelled"
    assert wf.get(cid).state is State.CONVERSING


def test_reply_cancels_approved_but_unsent_message(wf):
    cid = wf.started()
    wf.clock.now = datetime(2027, 2, 9, 18, tzinfo=PT).astimezone(UTC)  # after hours
    wf.approve(cid)
    assert wf.mailer.sends == []
    wf.reply(cid, "Who is this?", read("question"))
    wf.business_days(1)
    assert wf.mailer.sends == []
    assert wf.messages(cid, direction="out")[0].status == "cancelled"


def test_second_reply_replaces_first_reply_draft(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Interesting. What does it cost?", read("question"))
    first = wf.draft(cid)
    wf.reply(cid, "Also, do you do oat milk?", read("question"))
    second = wf.draft(cid)
    assert second.id != first.id and second.answers_message_id > first.answers_message_id
    assert {m.id: m.status for m in wf.messages(cid)}[first.id] == "cancelled"


def test_expired_draft_redrafts_and_sends_nothing(wf):
    cid = wf.started()
    old = wf.draft(cid)
    wf.business_days(4)
    assert wf.wf.approve(old.id, "U1") == "already_cancelled"
    new = wf.draft(cid)
    assert new.id != old.id and new.step == 1 and new.idempotency_key == old.idempotency_key
    assert wf.mailer.sends == [] and wf.get(cid).state is State.AWAITING_APPROVAL


def test_reply_using_our_opt_out_wording_suppresses(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "STOP")
    assert wf.get(cid).state is State.SUPPRESSED and wf.reader.calls == []


def test_low_confidence_unsubscribe_still_suppresses(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "pls no more of these lol", read("unsubscribe", confidence=0.3))
    assert wf.get(cid).state is State.SUPPRESSED


def test_unsubscribe_from_alias_suppresses_both(wf):
    from bdr.models import Suppression

    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Please remove me from this list", read("unsubscribe"), sender="dana.lee@test.com")
    with wf.sf() as s:
        values = set(s.scalars(select(Suppression.value)))
    assert {"dana@test.com", "dana.lee@test.com"} <= values
    assert wf.get(cid).state is State.SUPPRESSED


def test_company_wide_refusal_blocks_colleagues(wf):
    co = wf.company()
    dana = wf.started("dana@test.com", company_id=co)
    sam = wf.started("sam@test.com", company_id=co, role="side")
    wf.approve(dana)
    wf.reply(dana, "Don't contact anyone here again.", read("firm_no", whole_company=True))
    wf.business_days(5)
    assert wf.get(dana).state is State.STOPPED and wf.get(sam).state is State.STOPPED
    assert wf.sends_to("sam@test.com") == []
    with wf.sf() as s:
        assert s.get(Company, co).do_not_contact


def test_pause_then_resume_sends_once(wf):
    cid = wf.started()
    wf.wf.pause_all("U1")
    wf.approve(cid)
    wf.advance(hours=1)
    assert wf.mailer.sends == []
    wf.wf.resume_all("U1")
    wf.run()
    assert len(wf.mailer.sends) == 1
    (send_job,) = [j for j in _all_jobs(wf) if j.kind == "send"]
    assert send_job.attempts == 0


def test_resume_sends_stale_approvals_back(wf):
    cid = wf.started()
    wf.wf.pause_all("U1")
    wf.approve(cid)
    wf.business_days(2)
    wf.wf.resume_all("U1")
    wf.run()
    assert wf.mailer.sends == [] and wf.draft(cid)


def test_pause_recalls_queued_mail(wf):
    cid = wf.started()
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    wf.wf.pause_all("U1")
    wf.run(deliver=False)
    assert wf.mailer.paused == ["dana@test.com"]
    wf.deliver()


def test_out_of_office_after_email_four_never_sends_a_fifth(wf):
    cid = wf.started()
    for _ in range(3):
        wf.approve(cid)
        wf.business_days(3)
    wf.approve(cid)
    assert wf.get(cid).step == 4
    wf.reply(cid, "I'm out until Feb 26", read("out_of_office", resume_on=date(2027, 2, 26)))
    assert wf.get(cid).state is State.PAUSED
    wf.business_days(15)
    assert len(wf.mailer.sends) == 4 and wf.get(cid).state is State.ENDED


def test_cc_recipients_pass_the_send_gate(wf):
    cid = wf.started()
    with wf.sf.begin() as s:
        s.get(Message, wf.draft(cid).id).cc = ["outsider@elsewhere.com"]
    wf.approve(cid)
    assert wf.mailer.sends == [] and wf.get(cid).state is State.STOPPED

    sam = wf.started("sam@test.com")
    with wf.sf.begin() as s:
        s.get(Message, wf.draft(sam).id).cc = ["lee@test.com"]
    wf.approve(sam)
    assert wf.mailer.sends[0]["cc"] == ["lee@test.com"]


def _all_jobs(wf):
    with wf.sf() as s:
        return list(s.scalars(select(Job).order_by(Job.id)))
