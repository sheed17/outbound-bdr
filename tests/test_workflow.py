from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bdr.adapters.calendar import FakeCalendar
from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer, InboundEmail, MailEvent
from bdr.agents.reply_reader import FakeReader, ReplyRead
from bdr.agents.writer import FakeWriter
from bdr.clock import add_business_days, offer_slots
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Approval, CallTask, Company, Contact, Job, Message, Trigger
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
    def __init__(self, session_factory, calendar=False, **settings):
        self.sf = session_factory
        self.clock = Clock(START)
        self.mailer, self.crm, self.chat = FakeMailer(), FakeCrm(), FakeChat()
        self.writer, self.reader = FakeWriter(), FakeReader()
        settings.setdefault("allowed_recipients", ",".join(TEST_INBOXES))
        settings.setdefault("call_first_minutes", 0)  # on only in test_call_first.py
        self.settings = Settings(_env_file=None, **settings)
        self.calendar = FakeCalendar(allowed=self.settings.allowed_recipient_set) if calendar else None
        self.wf = Workflow(
            session_factory,
            self.mailer,
            self.crm,
            self.chat,
            self.writer,
            self.reader,
            self.settings,
            clock=self.clock,
            calendar=self.calendar,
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
    h.business_days(10)  # let no-op timers drain, so only real next steps count
    assert h.wf.forgotten_contacts() == [], "an active contact has no next step after 10 business days"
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
    assert {j.kind for j in wf.pending_jobs(contact_id=cid)} == {"meeting_reminder", "meeting_ask"}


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
    assert "Congrats on the new Howard St. office." in sent and sent.endswith(wf.wf.company.signoff.line())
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
    assert [d for d in wf.chat.decision_cards if d[1] == "send_unknown"]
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
    sam = wf.started("sam@test.com")
    with wf.sf.begin() as s:
        s.get(Message, wf.draft(sam).id).cc = ["lee@test.com"]
    wf.approve(sam)
    assert wf.mailer.sends[0]["cc"] == ["lee@test.com"]


def _all_jobs(wf):
    with wf.sf() as s:
        return list(s.scalars(select(Job).order_by(Job.id)))


# ======================================== Pass C: nobody gets lost


def _calls(wf, cid):
    with wf.sf() as s:
        return list(s.scalars(select(CallTask).where(CallTask.contact_id == cid).order_by(CallTask.id)))


def _eligible_for_calls(wf, n, top=0):
    """n main contacts who had email 1 two business days ago and are waiting for email 2."""
    from bdr.jobs import enqueue

    ids = []
    for i in range(n):
        co = wf.company(name=f"Co{i}", domain=f"co{i}.test", tier="top" if i < top else "standard")
        cid = wf.contact(f"p{i}@co{i}.test", company_id=co, state=State.WAITING, step=1)
        with wf.sf.begin() as s:
            sent = wf.clock.now - timedelta(days=2, minutes=i)
            s.add(Message(contact_id=cid, direction="out", step=1, status="sent", sent_at=sent, body="x"))
            enqueue(s, "follow_up", {"contact_id": cid, "step": 1}, run_at=wf.clock.now + timedelta(days=1))
        ids.append(cid)
    with wf.sf.begin() as s:  # their triggers are older than 14 days, so only tier decides the order
        s.execute(Trigger.__table__.update().values(occurred_on=date(2027, 1, 1)))
    return ids


def test_no_active_contact_without_next_action(wf):
    cid = wf.contact(state=State.WAITING, step=1)
    assert wf.wf.forgotten_contacts() == [cid]
    wf.wf.check_forgotten()
    wf.run()
    assert any("no next step" in a for a in wf.chat.alerts)
    with wf.sf.begin() as s:
        s.get(Contact, cid).state = State.STOPPED


def test_duplicate_reply_is_ignored(wf):
    cid = wf.started()
    wf.approve(cid)
    inbound = wf.reply(cid, "Tell me more", read("question"), run=False)
    assert wf.wf.on_reply(inbound) is None
    wf.run()
    assert len(wf.messages(cid, direction="in")) == 1 and len(wf.reader.calls) == 1
    assert len(wf.messages(cid, direction="out", status="draft")) == 1


def test_every_real_reply_reaches_the_reply_owner(wf):
    cid = wf.started()
    wf.approve(cid)
    cards_before = len(wf.chat.approvals)
    wf.reply(cid, "Tell me more", read("question"))
    assert len(wf.chat.approvals) == cards_before + 1 and wf.chat.approvals[-1] == wf.draft(cid).id
    wf.advance(hours=1, minutes=30)
    assert len(wf.mailer.sends) == 1


def test_unanswered_reply_goes_to_backup(session_factory):
    h = Harness(session_factory, reply_owner_slack_id="UOWNER", reply_backup_slack_id="UBACKUP")
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Tell me more", read("question"))
    h.advance(minutes=31)
    assert any("<@UOWNER>" in a for a in h.chat.alerts)
    assert not any("<@UBACKUP>" in a for a in h.chat.alerts)
    h.advance(hours=2)
    assert any("<@UBACKUP>" in a for a in h.chat.alerts)
    assert h.wf.forgotten_contacts() == []


def test_happy_with_our_setup_gets_popup_offer_not_a_stop(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "We're happy with our setup, so I'll pass", read("soft_no"))
    assert wf.get(cid).state is State.CONVERSING
    assert "pop-up" in wf.draft(cid).body


def test_second_soft_no_is_a_firm_no(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "We're happy with our setup", read("soft_no"))
    wf.approve(cid)
    wf.reply(cid, "Still a pass, thanks", read("soft_no"))
    assert wf.get(cid).state is State.STOPPED


def test_side_contact_gets_two_emails_and_no_call(wf):
    co = wf.company()
    side = wf.started("sam@test.com", company_id=co, role="side")
    for _ in range(2):
        wf.approve(side)
        wf.business_days(3)
    assert len(wf.sends_to("sam@test.com")) == 2 and wf.get(side).state is State.ENDED
    assert wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date()) == []
    assert _calls(wf, side) == []


def test_colleagues_never_get_the_same_opening(wf):
    co = wf.company()
    dana = wf.started("dana@test.com", company_id=co)
    sam = wf.started("sam@test.com", company_id=co, role="side")
    assert Workflow.opening(wf.draft(dana).body) != Workflow.opening(wf.draft(sam).body)


def test_named_backup_is_suggested_as_side_contact(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(
        cid,
        "Out until Feb 19. For anything urgent contact Priya.",
        read(
            "out_of_office",
            resume_on=date(2027, 2, 19),
            referred_name="Priya",
            referred_email="priya@test.com",
        ),
    )
    assert wf.get(cid).state is State.PAUSED
    assert any("priya@test.com" in a and "side contact" in a for a in wf.chat.alerts)


def test_silent_conversation_nudges_once_then_ends(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.approve(cid)
    wf.business_days(2)
    nudge = wf.draft(cid)
    assert nudge.idempotency_key.startswith("nudge:")
    assert [t for t in _calls(wf, cid) if t.status == "open"]  # a caller is asked to follow up
    wf.approve(cid)
    wf.business_days(6)
    assert wf.get(cid).state is State.ENDED
    assert len([m for m in wf.messages(cid) if (m.idempotency_key or "").startswith("nudge:")]) == 1


def test_rejecting_a_reply_draft_keeps_the_conversation(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.wf.reject(wf.draft(cid).id, "U1")
    wf.run()
    assert wf.get(cid).state is State.CONVERSING
    assert wf.chat.decision_cards[-1][1] == "reply_rejected"
    wf.wf.decide(cid, "redraft", "U1")
    wf.run()
    assert wf.draft(cid).answers_message_id is not None


def test_emails_continue_when_nobody_calls(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(1)
    assert len(wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())) == 1
    wf.business_days(2)
    assert wf.draft(cid).step == 2


def test_call_queue_fills_every_slot(wf):
    ids = _eligible_for_calls(wf, 80, top=10)
    queue = wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())
    assert len(queue) == 50
    assert [t.reason for t in queue[:10]] == ["top_company"] * 10
    assert {t.contact_id for t in queue[:10]} == set(ids[:10])
    follow = [t.contact_id for t in queue[10:]]
    assert follow == ids[10:50]  # newest email first: contact i was emailed i minutes earlier
    wf.run()
    assert len(wf.crm.tasks) == 50 and len(wf.chat.call_cards) == 50


def test_interested_reply_jumps_a_full_queue(wf):
    _eligible_for_calls(wf, 60)
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Yes, let's talk", read("meeting"))
    queue = wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())
    assert queue[0].contact_id == cid and queue[0].reason == "interested_reply"
    assert len(queue) == 51


def test_uncalled_task_returns_tomorrow(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(1)
    (first,) = wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())
    wf.run()
    wf.clock.now += timedelta(days=1)
    (again,) = wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())
    wf.run()
    assert again.id == first.id and again.due_at > first.due_at
    assert len(wf.crm.tasks) == 1


def test_do_not_call_number_never_queued(wf):
    cid = wf.started(do_not_call=True)
    wf.approve(cid)
    wf.reply(cid, "Yes, let's talk", read("meeting"))
    wf.business_days(1)
    assert wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date()) == []
    assert _calls(wf, cid) == []


def test_logged_no_answer_changes_nothing(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(1)
    wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())
    wf.wf.on_call_outcome(cid, "no_answer")
    wf.run()
    assert wf.get(cid).state is State.WAITING
    wf.clock.now += timedelta(hours=1)
    assert wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date()) == []
    wf.business_days(3)
    assert wf.draft(cid).step == 2  # email 2 arrived on time regardless of the call
    assert len(wf.wf.call_queue(50, wf.clock.now.astimezone(PT).date())) == 1


def test_late_call_booked_cancels_pending_draft(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(3)
    pending = wf.draft(cid)
    wf.wf.on_call_outcome(cid, "booked", starts_at=datetime(2027, 2, 18, 10, tzinfo=PT))
    wf.run()
    assert wf.get(cid).state is State.BOOKED
    assert {m.id: m.status for m in wf.messages(cid)}[pending.id] == "cancelled"
    assert wf.wf.approve(pending.id, "U1") == "already_cancelled"


def test_call_booked_without_time_keeps_asking(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.wf.on_call_outcome(cid, "booked")
    wf.run()
    assert len(wf.chat.booking_cards) == 1
    wf.business_days(1)
    wf.business_days(1)
    assert len(wf.chat.booking_cards) == 3
    wf.wf.confirm_booking(cid, datetime(2027, 2, 19, 10, tzinfo=PT), "U1")
    wf.business_days(2)
    assert len(wf.chat.booking_cards) == 3 and len(wf.crm.deals) == 1


def test_out_of_office_in_conversation_never_restarts_sequence(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.approve(cid)
    wf.reply(cid, "I'm away until Feb 22", read("out_of_office", resume_on=date(2027, 2, 22)))
    wf.business_days(10)
    assert wf.get(cid).state in (State.CONVERSING, State.ENDED)
    assert [m.step for m in wf.messages(cid, direction="out") if m.step] == [1]


def test_january_date_read_in_december_is_next_year(session_factory):
    h = Harness(session_factory)
    h.clock.now = datetime(2026, 12, 28, 10, tzinfo=PT).astimezone(UTC)
    cid = h.started()
    h.reply(cid, "Back Jan 5", read("out_of_office", resume_on=date(2026, 1, 5)), thread=False)
    c = h.get(cid)
    assert c.state is State.PAUSED and c.resume_at.astimezone(PT).date() == date(2027, 1, 6)


def test_cancelled_step_can_be_redrafted_after_resume(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(3)
    old = wf.draft(cid)
    wf.reply(cid, "Out until Feb 17", read("out_of_office", resume_on=date(2027, 2, 17)))
    assert {m.id: m.status for m in wf.messages(cid)}[old.id] == "cancelled"
    wf.business_days(4)
    new = wf.draft(cid)
    assert new.step == 2 and new.idempotency_key == old.idempotency_key and new.id != old.id


def test_referral_drafts_an_intro(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(
        cid, "Talk to Priya instead", read("referral", referred_name="Priya", referred_email="priya@test.com")
    )
    with wf.sf() as s:
        priya = s.scalars(select(Contact).where(Contact.email == "priya@test.com")).one()
    assert priya.role == "side" and wf.draft(priya.id).step == 1
    assert wf.draft(cid).answers_message_id is not None  # the thank-you


def test_referral_to_suppressed_colleague_never_drafts(wf):
    wf.wf.opt_out("priya@test.com", "email", "U1")
    cid = wf.started()
    wf.approve(cid)
    wf.reply(
        cid, "Talk to Priya instead", read("referral", referred_name="Priya", referred_email="priya@test.com")
    )
    with wf.sf() as s:
        assert not s.scalars(select(Contact).where(Contact.email == "priya@test.com")).first()
    assert any("priya@test.com" in a for a in wf.chat.alerts)


def test_sensitive_question_gets_a_human_not_a_draft(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Are you a bot?", read("sensitive"))
    assert wf.get(cid).state is State.HUMAN_HOLD
    assert wf.messages(cid, status="draft") == [] and wf.chat.decision_cards


def test_deletion_request_also_suppresses(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Where did you get my email? Delete my data.", read("sensitive"))
    assert wf.get(cid).state is State.SUPPRESSED


def test_unclear_reply_asks_daily(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "no", read("question", confidence=0.4))
    assert wf.get(cid).state is State.HUMAN_HOLD
    wf.business_days(1)
    assert len([d for d in wf.chat.decision_cards if d[1] == "reply"]) == 2
    wf.wf.decide(cid, "continue", "U1")
    wf.business_days(3)
    assert wf.draft(cid).step == 2


def test_reply_from_suppressed_person_alerts_only(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.wf.opt_out("dana@test.com", "email", "U1")
    wf.reply(cid, "Wait, actually I'm interested", read("question"))
    assert wf.reader.calls == [] and wf.messages(cid, status="draft") == []
    assert any("suppressed" in a for a in wf.chat.alerts)
    assert len(wf.messages(cid, direction="in")) == 1


def test_send_recorded_after_reply_race(wf):
    cid = wf.started()
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    wf.reply(cid, "Tell me more", read("question"), thread=False, run=False)
    wf.run(deliver=False)
    assert wf.get(cid).state is State.CONVERSING
    wf.deliver()
    wf.run()
    c = wf.get(cid)
    assert c.state is State.CONVERSING and c.step == 1
    assert wf.messages(cid, direction="out", step=1)[0].status == "sent"
    assert [j for j in wf.pending_jobs(contact_id=cid) if j.kind == "follow_up"] == []


def test_call_task_timeout_then_retry_creates_one_task(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.crm.timeout_after_create = True
    wf.reply(cid, "Yes, let's talk", read("meeting"))
    wf.advance(minutes=2)
    assert len(wf.crm.tasks) == 1
    (task,) = _calls(wf, cid)
    assert task.external_id == next(iter(wf.crm.tasks))


def test_auto_reply_changes_nothing(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(3)
    pending = wf.draft(cid)
    wf.reply(cid, "Your ticket #4411 has been received.", read("auto_reply"))
    assert wf.get(cid).state is State.AWAITING_APPROVAL and wf.draft(cid).id == pending.id
    wf.approve(cid)
    assert len(wf.mailer.sends) == 2


def test_auto_reply_in_conversation_keeps_the_quiet_timer(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.approve(cid)
    wf.reply(cid, "Thanks, your message was received.", read("auto_reply"))
    wf.business_days(2)
    assert wf.draft(cid).idempotency_key.startswith("nudge:")


# ======================================== Final review fixes


def _conversing(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.approve(cid)
    return cid


def test_interested_on_unclear_reply_mid_conversation_drafts_an_answer(wf):
    cid = _conversing(wf)
    wf.reply(cid, "hmm maybe", read("question", confidence=0.4))
    assert wf.chat.decision_cards[-1][1] == "reply"
    wf.wf.decide(cid, "interested", "U1")
    wf.run()
    assert wf.get(cid).state is State.CONVERSING and wf.draft(cid).answers_message_id


def test_continue_on_unclear_reply_mid_conversation_keeps_a_next_step(wf):
    cid = _conversing(wf)
    wf.reply(cid, "hmm maybe", read("question", confidence=0.4))
    wf.wf.decide(cid, "continue", "U1")
    wf.business_days(10)
    assert wf.wf.forgotten_contacts() == []


def test_rejecting_a_reapproval_draft_stops_the_contact(wf):
    cid = wf.started()
    wf.wf.pause_all("U1")
    wf.approve(cid)
    wf.business_days(2)
    wf.wf.resume_all("U1")
    wf.run()
    wf.wf.reject(wf.draft(cid).id, "U1")
    wf.run()
    assert wf.get(cid).state is State.STOPPED


def test_reply_marked_sent_after_unclear_send_gets_a_quiet_timer(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Tell me more", read("question"))
    wf.mailer.fail_next = TimeoutError("timed out")
    wf.approve(cid)
    wf.wf.decide(cid, "sent", "U1")
    wf.business_days(2)
    assert wf.draft(cid).idempotency_key.startswith("nudge:")


def test_sent_event_before_queued_is_recorded_is_reconciled(wf):
    cid = wf.started()
    original = wf.mailer.send_first

    def racing_send(contact, message):
        ref = original(contact, message)
        event = MailEvent(kind="sent", provider_id=ref, thread_ref=f"thread-{cid}", at=wf.clock.now)
        wf.mailer.events.append(event)
        wf.wf.on_mail_event(event)  # the webhook beats our own write
        return ref

    wf.mailer.send_first = racing_send
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    assert wf.messages(cid, direction="out")[0].status == "queued"
    wf.business_days(1, deliver=False)
    c = wf.get(cid)
    assert wf.messages(cid, direction="out")[0].status == "sent" and c.state is State.WAITING


def test_queued_too_long_asks_a_person(wf):
    cid = wf.started()
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    wf.business_days(1, deliver=False)
    assert wf.messages(cid, direction="out")[0].status == "needs_human"
    assert [d for d in wf.chat.decision_cards if d[1] == "send_unknown"]


def test_resume_after_recall_asks_a_person(wf):
    cid = wf.started()
    wf.wf.approve(wf.draft(cid).id, "U1")
    wf.run(deliver=False)
    wf.wf.pause_all("U1")
    wf.run(deliver=False)
    wf.wf.resume_all("U1")
    wf.run(deliver=False)
    assert wf.messages(cid, direction="out")[0].status == "needs_human"
    assert wf.get(cid).state is State.HUMAN_HOLD and len(wf.mailer.sends) == 1


def test_slow_send_never_overwrites_needs_human(wf):
    cid = wf.started()
    original = wf.mailer.send_first

    def slow_send(contact, message):
        ref = original(contact, message)
        run_due_jobs(wf.sf, wf.wf.handlers(), wf.clock.now + timedelta(minutes=10))  # lease expired
        return ref

    wf.mailer.send_first = slow_send
    wf.approve(cid)
    (m,) = wf.messages(cid, direction="out")
    assert m.status == "needs_human" and m.provider_id and len(wf.mailer.sends) == 1


# ======================================== Fixes before Task 6


# (1)
def test_unanswered_call_limit_is_per_sequence(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.business_days(1)
    with wf.sf.begin() as s:
        for i in range(5):
            long_ago = wf.clock.now - timedelta(days=30 + i)
            s.add(
                CallTask(
                    contact_id=cid,
                    reason="follow_up",
                    due_at=long_ago,
                    status="done",
                    outcome="no_answer",
                    sequence_no=1,
                    created_at=long_ago,
                )
            )
    today = wf.clock.now.astimezone(PT).date()
    assert wf.wf.call_queue(50, today) == []
    with wf.sf.begin() as s:
        s.get(Contact, cid).sequence_no = 2  # a new sequence starts the count again
    assert len(wf.wf.call_queue(50, today)) == 1


def test_call_tasks_record_their_sequence(wf):
    cid = wf.started(sequence_no=3)
    wf.approve(cid)
    wf.reply(cid, "Yes, let's talk", read("meeting"))
    assert [t.sequence_no for t in _calls(wf, cid)] == [3]


# (2)
def _answering_myself(wf):
    cid = _conversing(wf)
    wf.reply(cid, "One more question", read("question"))
    wf.wf.reject(wf.draft(cid).id, "U1")
    wf.run()
    wf.wf.decide(cid, "self", "U1")
    wf.run()
    return cid


def test_answering_myself_never_ends_silently(wf):
    cid = _answering_myself(wf)
    for _ in range(10):
        wf.business_days(1)
    assert wf.get(cid).state is State.CONVERSING
    assert len([d for d in wf.chat.decision_cards if d[1] == "owner_handling"]) >= 4
    assert wf.messages(cid, status="draft") == []
    wf.wf.decide(cid, "close", "U1")
    wf.run()
    assert wf.get(cid).state is State.ENDED


def test_first_owner_reminder_comes_after_two_business_days(wf):
    cid = _answering_myself(wf)
    wf.business_days(1)
    assert not [d for d in wf.chat.decision_cards if d[1] == "owner_handling"]
    wf.business_days(1)
    assert [d for d in wf.chat.decision_cards if d[1] == "owner_handling"]
    assert wf.get(cid).open_decision == "owner_handling"


def test_reply_while_owner_handles_it_makes_no_draft(wf):
    cid = _answering_myself(wf)
    wf.reply(cid, "Following up on my question", read("question"))
    assert wf.messages(cid, status="draft") == []
    assert any("thread you handle" in a for a in wf.chat.alerts)
    assert wf.get(cid).open_decision == "owner_handling"


def test_hand_back_restarts_the_conversation_timers(wf):
    cid = _answering_myself(wf)
    wf.wf.decide(cid, "hand_back", "U1")
    wf.run()
    wf.business_days(2)
    assert wf.draft(cid).idempotency_key.startswith("nudge:")


# (3)
def test_backup_nudge_waits_two_working_hours(session_factory):
    h = Harness(session_factory, reply_owner_slack_id="UOWNER", reply_backup_slack_id="UBACKUP")
    cid = h.started()
    h.approve(cid)
    h.clock.now = datetime(2027, 2, 9, 16, 30, tzinfo=PT).astimezone(UTC)
    h.reply(cid, "Tell me more", read("question"))
    h.clock.now = datetime(2027, 2, 9, 23, 0, tzinfo=PT).astimezone(UTC)
    h.run()
    assert not any("<@UBACKUP>" in a for a in h.chat.alerts)
    h.clock.now = datetime(2027, 2, 10, 10, 31, tzinfo=PT).astimezone(UTC)
    h.run()
    assert any("<@UBACKUP>" in a for a in h.chat.alerts)


# (4)
def test_blocked_cc_cancels_the_email_and_asks_without_stopping(wf):
    cid = wf.started()
    first = wf.draft(cid)
    with wf.sf.begin() as s:
        s.get(Message, first.id).cc = ["outsider@elsewhere.com"]
    wf.approve(cid)
    assert wf.mailer.sends == []
    assert wf.get(cid).state is not State.STOPPED
    assert {m.id: m.status for m in wf.messages(cid)}[first.id] == "cancelled"
    assert [d for d in wf.chat.decision_cards if d[1] == "cc_blocked"]
    wf.wf.decide(cid, "redraft", "U1")
    wf.run()
    assert wf.draft(cid).cc == []
    wf.approve(cid)
    assert len(wf.mailer.sends) == 1 and wf.mailer.sends[0]["cc"] == []


def test_blocked_main_recipient_still_stops(wf):
    cid = wf.started("stranger@elsewhere.com")
    wf.approve(cid)
    assert wf.mailer.sends == [] and wf.get(cid).state is State.STOPPED


# (5)
def test_quoted_opt_out_line_is_not_an_unsubscribe(wf):
    cid = wf.started()
    wf.approve(cid)
    text = (
        "Yes please, Thursday works.\n\nOn Tue, Feb 9, 2027 at 10:00 AM Rasheed\n<r@demo.test> wrote:\n"
        '> Reply "stop" and I won\'t email you again.'
    )
    wf.reply(cid, text, read("meeting"))
    assert wf.get(cid).state is State.CONVERSING
    assert wf.reader.calls == ["Yes please, Thursday works."]


def test_our_footer_pasted_back_is_not_an_unsubscribe(wf):
    from bdr.rules import with_footer

    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, with_footer("Thanks, sounds good. Tell me more.", wf.wf.company), read("question"))
    assert wf.get(cid).state is State.CONVERSING
    assert wf.reader.calls == ["Thanks, sounds good. Tell me more."]


def test_plain_stop_still_unsubscribes(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Stop.")
    assert wf.get(cid).state is State.SUPPRESSED


# (6)
def test_company_allows_one_main_and_two_sides(wf):
    co = wf.company()
    wf.started("dana@test.com", company_id=co)
    wf.started("sam@test.com", company_id=co, role="side")
    wf.started("lee@test.com", company_id=co, role="side")
    extra_side = wf.contact("kim@test.com", company_id=co, role="side")
    second_main = wf.contact("ari@test.com", company_id=co)
    assert wf.wf.start(extra_side) is False and wf.wf.start(second_main) is False
    wf.run()
    for cid in (extra_side, second_main):
        assert wf.get(cid).state is State.STOPPED and wf.messages(cid) == []
    assert len([a for a in wf.chat.alerts if "contact limit" in a]) == 2


def test_ended_contacts_free_their_slot(wf):
    co = wf.company()
    wf.started("dana@test.com", company_id=co)
    sides = [wf.started(e, company_id=co, role="side") for e in ("sam@test.com", "lee@test.com")]
    with wf.sf.begin() as s:
        s.get(Contact, sides[0]).state = State.ENDED
    third = wf.contact("kim@test.com", company_id=co, role="side")
    assert wf.wf.start(third) is True


def test_referral_to_a_full_company_alerts_instead(wf):
    co = wf.company()
    dana = wf.started("dana@test.com", company_id=co)
    wf.started("sam@test.com", company_id=co, role="side")
    wf.started("lee@test.com", company_id=co, role="side")
    wf.approve(dana)
    wf.reply(dana, "Talk to Priya", read("referral", referred_name="Priya", referred_email="priya@test.com"))
    with wf.sf() as s:
        assert not s.scalars(select(Contact).where(Contact.email == "priya@test.com")).first()
    assert any("priya@test.com" in a and "contact limit" in a for a in wf.chat.alerts)


# (7)
def test_colleagues_are_locked_in_a_fixed_order(wf):
    """One transaction holds Sam and then wants Dana; a booking for Dana wants Sam. No deadlock."""
    import threading
    import time

    from sqlalchemy import text

    co = wf.company()
    dana = wf.started("dana@test.com", company_id=co)
    sam = wf.started("sam@test.com", company_id=co, role="side")
    errors = []
    other = wf.sf()
    other.execute(text("set lock_timeout = '5s'"))
    Workflow._lock(other, sam)

    def book():
        try:
            wf.wf.on_call_outcome(dana, "booked", starts_at=datetime(2027, 2, 12, 10, tzinfo=PT))
        except Exception as e:  # a deadlock would land here
            errors.append(e)

    t = threading.Thread(target=book)
    t.start()
    time.sleep(0.5)
    try:
        Workflow._lock(other, dana)
        other.commit()
    except Exception as e:
        errors.append(e)
        other.rollback()
    t.join(10)
    assert errors == []
    wf.run()
    assert wf.get(dana).state is State.BOOKED and wf.get(sam).state is State.STOPPED


# (8)
def test_reply_draft_expires_well_before_the_first_offered_time(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.clock.now = datetime(2027, 2, 9, 16, tzinfo=PT).astimezone(UTC)
    wf.reply(cid, "Sure, when works?", read("meeting"))
    first, _ = offer_slots(wf.clock.now, wf.settings)
    assert wf.draft(cid).expires_at == first - timedelta(hours=20)


# ======================================== Task 6: templates and failed drafts


def test_message_records_template_version(wf):
    cid = wf.started()
    assert wf.draft(cid).template == "fake-1@v1"


def test_colleagues_never_get_the_same_template(wf):
    co = wf.company()
    wf.started("dana@test.com", company_id=co)
    wf.started("sam@test.com", company_id=co, role="side")
    firsts = [c for c in wf.writer.calls if c[0] == "first"]
    assert firsts[1][3] == ("fake-1@v1",)  # the second contact was told to avoid the first one's template


def test_failed_draft_asks_a_person_then_redrafts(wf):
    from bdr.agents.llm import DraftFailed

    wf.writer.fail_next = DraftFailed(["unsupported_detail:March"])
    cid = wf.contact()
    wf.wf.start(cid)
    wf.run()
    assert wf.get(cid).open_decision == "draft_failed"
    assert any(r == "draft_failed" and "March" in t for _, r, t in wf.chat.decision_cards)
    assert not wf.messages(cid, direction="out")
    wf.wf.decide(cid, "redraft", "U1")
    wf.run()
    assert wf.draft(cid).step == 1 and wf.get(cid).open_decision is None


def test_failed_reply_draft_asks_a_person(wf):
    from bdr.agents.llm import DraftFailed

    cid = wf.started()
    wf.approve(cid)
    wf.writer.fail_next = DraftFailed(["denies_automation"])
    wf.reply(cid, "What does it cost?", read("question"))
    assert wf.get(cid).open_decision == "draft_failed"
    wf.wf.decide(cid, "redraft", "U1")
    wf.run()
    assert wf.messages(cid, direction="out", status="draft")


def test_model_cap_reschedules_the_draft_and_alerts_once(wf):
    from bdr.agents.llm import ModelCapReached

    wf.writer.fail_next = ModelCapReached(wf.clock.now + timedelta(hours=14))
    cid = wf.contact()
    wf.wf.start(cid)
    wf.run()
    assert not wf.messages(cid, direction="out")
    assert sum("model spending cap" in a for a in wf.chat.alerts) == 1
    wf.advance(hours=15)
    assert wf.draft(cid).step == 1


# ------------------------------------------------------------------ opt-outs show in HubSpot (relay 038)


def test_an_unsubscribe_is_marked_in_hubspot_with_their_reply(wf):
    cid = wf.started()
    wf.approve(cid)
    wf.reply(cid, "Please remove me from this list", read("unsubscribe"))
    wf.run()
    (marked,) = wf.crm.opted_out
    reply = [m for m in wf.messages(cid) if m.direction == "in"][-1]
    assert marked == ("dana@test.com", reply.id)


def test_an_opt_out_with_no_hubspot_record_marks_nothing(wf):
    from bdr.models import Contact

    cid = wf.started()
    with wf.sf.begin() as s:
        s.get(Contact, cid).hubspot_id = None
        for j in s.scalars(select(Job).where(Job.kind == "crm_upsert")):
            j.status = "done"
    wf.reply(cid, "STOP")
    wf.run()
    assert wf.crm.opted_out == []
