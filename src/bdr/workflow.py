"""Applies events to contacts, creates jobs and calls adapters.

Five rules:
1. Lock first: every handler takes the contact row FOR UPDATE.
2. Store, then block, then think: a reply is saved before any model call, and blocks sending until read.
3. Accepted is not sent: after the mailer call a message is `queued`; only a sent event marks it `sent`.
   A send that ends unclearly is looked for in Sent; if it isn't found, a person decides. Never resent.
4. A new reply replaces old drafts: once classified, unsent messages are cancelled (not for auto-replies).
5. Nobody is forgotten: every active contact has a future job, an open approval or an open decision card.
"""

import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from bdr.adapters.calendar import Calendar, CalendarRefused, SlotTaken, event_id, is_free, without
from bdr.adapters.chat import Chat, team_post_blocks
from bdr.adapters.crm import Crm
from bdr.adapters.mailer import InboundEmail, Mailer, MailEvent, MailRejected
from bdr.agents.llm import DraftFailed, ModelCapReached
from bdr.agents.reply_reader import Reader, ReplyRead
from bdr.agents.writer import ReplyContext, Writer, format_slot, same_opener
from bdr.autonomy import action_for, level_for, sure_enough_to_book, sure_enough_to_send
from bdr.booking import bookable, call_prep_note, credit_for, free_offer, search_window
from bdr.clock import (
    PT,
    add_business_days,
    add_working_hours,
    follow_up_at,
    in_send_window,
    next_send_slot,
    offer_slots,
)
from bdr.company import CompanyProfile, load_company
from bdr.config import Settings
from bdr.jobs import Handler, Reschedule, ServiceDown, enqueue
from bdr.meetings import CHANGE_JOBS, REMINDER, MeetingCare, note_kind
from bdr.memory.recall import dossier
from bdr.models import (
    Approval,
    CallTask,
    Company,
    Contact,
    ExternalRef,
    Flag,
    Job,
    Message,
    Note,
    Suppression,
    Trigger,
)
from bdr.rules import (
    PLAIN_UNSUBSCRIBE,
    body_without_footer,
    copy_problems,
    layout,
    new_text,
    recipient_problems,
    send_blockers,
    strip_ours,
    with_footer,
)
from bdr.states import SEQUENCE_STATES, TERMINAL_STATES, Event, State, transition

log = logging.getLogger(__name__)

TEMPORARY_BLOCKERS = {
    "sending_paused",
    "outside_window",
    "unprocessed_reply",
    "check_unavailable",
    "colleague_engaged",
    "company_resting",
    "mail_poll_stale",
    "inbox_daily_cap",
    "inbox_signed_out",
}
STOPPING_BLOCKERS = {"suppressed", "do_not_contact", "recipient_not_allowed"}
UNSENT = ("draft", "approved")
# Timers that belong to one contact and die with its sequence. Outside actions (CRM, chat) always run.
TIMER_KINDS = (
    "draft",
    "reply_draft",
    "expire_draft",
    "nudge_draft",
    "nudge_reply",
    "backup_reply",
    "send",
    "follow_up",
    "check_queued",
    "resume",
    "quiet",
    "over",
    "decision_reminder",
    "booking_reminder",
    "book_and_send",
    "meeting_reminder",
    *CHANGE_JOBS,
)
# Jobs that can move a contact forward. Nudges, cards and CRM writes never do.
ADVANCING_KINDS = (
    "draft",
    "reply_draft",
    "send",
    "follow_up",
    "check_queued",
    "classify",
    "resume",
    "quiet",
    "over",
    "decision_reminder",
    "booking_reminder",
    "book_and_send",
    "calendar_book",
    *CHANGE_JOBS,
)
ENGAGED = ("meeting", "question", "objection", "referral", "soft_no")
INTERESTED = ("meeting", "question", "objection")
CONFIDENCE_FLOOR = 0.75
DELETION_OR_LEGAL = re.compile(
    r"\b(delete|erase|remove) (my|our) (data|information|info)\b|\blawyer|\blegal\b", re.I
)
REPLY_NUDGE = timedelta(minutes=30)
REPLY_BACKUP_WORKING_HOURS = 2
OWNER_REMINDER_DAYS = 2
NIGHTLY_AT = time(2)
CONTACT_LIMITS = {"main": 1, "side": 2}
# While a person handles a thread, only these still act on their own.
ACT_ALONE = ("unsubscribe", "sensitive", "firm_no", "wrong_person", "auto_reply")
CALL_GAP_DAYS = 3
MAX_UNANSWERED_CALLS = 5
MAIL_POLL_EVERY = timedelta(minutes=15)
DEMO_MAIL_POLL_EVERY = timedelta(minutes=1)  # demo mode: replies show up without a long wait
MAIL_POLL_STALE = timedelta(minutes=60)  # a provider not heard from for this long stops cold sends
TRIAL_WARNING_DAYS = 5
URGENT_CALLS = ("interested_reply", "call_first", "no_show")
CALL_ORDER = {
    "call_first": 0,
    "no_show": 0,
    "interested_reply": 1,
    "promised_date": 2,
    "top_company": 3,
    "main_line": 4,  # an email bounced: call the front desk
    "follow_up": 4,
    "no_answer": 5,
}


def team_lessons(s: Session, limit: int = 15) -> list[Note]:
    """What teammates told ALF about how to work: notes that are on no person and no company."""
    q = select(Note).where(Note.contact_id.is_(None), Note.company_id.is_(None))
    return list(s.scalars(q.order_by(Note.id.desc()).limit(limit)))


def mailbox(email: str) -> str:
    """The mailbox an address delivers to: lowercased, with any "+tag" removed."""
    local, _, domain = email.strip().lower().partition("@")
    return f"{local.split('+', 1)[0]}@{domain}"


class Workflow(MeetingCare):
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        mailer: Mailer,
        crm: Crm,
        chat: Chat,
        writer: Writer,
        reader: Reader,
        settings: Settings,
        company: CompanyProfile | None = None,
        clock: Callable[[], datetime] | None = None,
        calendar: Calendar | None = None,
    ):
        """Without a calendar, a person sets every meeting time and no invite is made (the old way)."""
        self.calendar = calendar
        self.sf = session_factory
        self.mailer, self.crm, self.chat, self.writer, self.reader = mailer, crm, chat, writer, reader
        self.settings = settings
        self.company = company or load_company(settings.company)
        self.now = clock or (lambda: datetime.now(UTC))

    def handlers(self) -> dict[str, Handler]:
        return {
            "draft": self._h_draft,
            "reply_draft": self._h_reply_draft,
            "card_approval": self._h_card_approval,
            "drafts_ping": self._h_drafts_ping,
            "expire_draft": self._h_expire_draft,
            "nudge_draft": self._h_nudge_draft,
            "nudge_reply": self._h_nudge_reply,
            "backup_reply": self._h_nudge_reply,
            "send": self._h_send,
            "check_queued": self._h_check_queued,
            "follow_up": self._h_follow_up,
            "classify": self._h_classify,
            "resume": self._h_resume,
            "quiet": self._h_quiet,
            "over": self._h_over,
            "decision_reminder": self._h_decision_reminder,
            "booking_reminder": self._h_booking_reminder,
            "alert": lambda p: self.chat.post_alert(p["text"]),
            "chat_log": lambda p: self.chat.post_log(p["line"], p.get("details", "")),
            "team_post": self._h_team_post,
            "decision_card": self._h_decision_card,
            "booking_card": self._h_booking_card,
            "call_card": self._h_call_card,
            "call_first_card": self._h_call_first_card,
            "mail_pause": self._h_mail_pause,
            "crm_upsert": self._h_crm_upsert,
            "crm_log_email": self._h_crm_log_email,
            "crm_opt_out": self._h_crm_opt_out,
            "crm_call_task": self._h_crm_call_task,
            "crm_deal": self._h_crm_deal,
            "book_and_send": self._h_book_and_send,
            "calendar_book": self._h_calendar_book,
            "crm_task_done": self._h_crm_task_done,
            "nightly_check": self._h_nightly_check,
            "mail_poll": self._h_mail_poll,
            **self.meeting_handlers(),
        }

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _lock(s: Session, contact_id: int) -> Contact:
        """The company row first, then the contact: anything touching colleagues waits its turn."""
        company_id = s.scalar(select(Contact.company_id).where(Contact.id == contact_id))
        s.execute(select(Company.id).where(Company.id == company_id).with_for_update())
        return s.get(Contact, contact_id, with_for_update=True, populate_existing=True)

    @staticmethod
    def _locked_message(s: Session, message_id: int) -> tuple[Contact | None, Message]:
        """Contact first, then message: one lock order everywhere."""
        contact_id = s.scalar(select(Message.contact_id).where(Message.id == message_id))
        c = Workflow._lock(s, contact_id) if contact_id else None
        m = s.get(Message, message_id, with_for_update=True, populate_existing=True)
        return c, m

    def _job(
        self, s: Session, job_kind: str, run_at: datetime | None = None, dedupe: str | None = None, **payload
    ):
        return enqueue(s, job_kind, payload, run_at=run_at or self.now(), dedupe_key=dedupe)

    def _alert(self, s: Session, text: str, dedupe: str | None = None) -> None:
        self._job(s, "alert", dedupe=dedupe, text=text)

    def _log(self, s: Session, c: Contact, emoji: str, verb: str, dedupe: str, details: str = "") -> None:
        """One line in ALF's channel naming the person and company (`✉️ Emailed Mike Tran, Ridgeline`).
        With SLACK_STYLE=pings only bookings are posted; Claude has the full day."""
        if self.settings.slack_style == "pings" and verb != "Booked":
            return
        who = " ".join(x for x in (c.first_name, c.last_name) if x) or c.email
        co = s.get(Company, c.company_id)
        line = f"{emoji} {verb} {who}, {co.name}" if co else f"{emoji} {verb} {who}"
        self._job(s, "chat_log", dedupe=f"chat_log:{dedupe}", line=line, details=details)

    def _fire(self, s: Session, c: Contact, event: Event, reason: str | None = None) -> State:
        t = transition(c.state, event, c.step, c.max_step)
        if t.alert:
            self._alert(s, f"{c.email}: {event.name} arrived while {c.state.name}. A person should look.")
        c.state = t.state
        if reason:
            c.state_reason = reason
        return t.state

    def _cancel_unsent(self, s: Session, c: Contact) -> None:
        s.execute(
            update(Message)
            .where(Message.contact_id == c.id, Message.direction == "out", Message.status.in_(UNSENT))
            .values(status="cancelled")
        )
        queued = s.scalar(
            select(exists().where(Message.contact_id == c.id, Message.status.in_(("queued", "sending"))))
        )
        if queued:
            self._job(s, "mail_pause", contact_id=c.id)

    def _cancel_timers(self, s: Session, contact_id: int, kinds=TIMER_KINDS) -> None:
        s.execute(
            update(Job)
            .where(
                Job.status == "pending",
                Job.kind.in_(kinds),
                Job.payload["contact_id"].as_string() == str(contact_id),
            )
            .values(status="cancelled")
        )

    def _end_sequence(self, s: Session, c: Contact) -> None:
        """For STOPPED, SUPPRESSED, BOOKED: nothing more is sent or scheduled for this contact."""
        self._cancel_unsent(s, c)
        self._cancel_timers(s, c.id)
        if c.state is not State.BOOKED:
            c.open_decision = None

    def _stop(self, s: Session, c: Contact, event: Event, reason: str) -> None:
        self._fire(s, c, event, reason)
        self._end_sequence(s, c)

    def _colleagues(self, s: Session, c: Contact) -> list[Contact]:
        ids = s.scalars(
            select(Contact.id)
            .where(Contact.company_id == c.company_id, Contact.id != c.id)
            .order_by(Contact.id)
        ).all()
        return [self._lock(s, i) for i in ids]

    def _stop_colleagues(self, s: Session, c: Contact, reason: str) -> None:
        for other in self._colleagues(s, c):
            if other.state not in TERMINAL_STATES:
                self._stop(s, other, Event.STOP, reason)

    def _company_waits(self, s: Session, c: Contact) -> datetime | None:
        """A colleague is talking to us, or the company is resting: no sequence email for now."""
        co = s.get(Company, c.company_id)
        today = self.now().astimezone(PT).date()
        if co.rest_until and co.rest_until > today:
            return datetime.combine(co.rest_until, time(9), PT).astimezone(UTC)
        referrer = int(c.state_reason.split(":")[1]) if (c.state_reason or "").startswith("referral:") else 0
        engaged = s.scalar(
            select(
                exists().where(
                    Contact.company_id == c.company_id,
                    Contact.id.not_in((c.id, referrer)),
                    Contact.state.in_((State.CONVERSING, State.HUMAN_HOLD)),
                )
            )
        )
        if engaged:
            return add_business_days(self.now(), 1, self.settings)
        return None

    def _decision(self, s: Session, c: Contact, reason: str, text: str, daily: bool = True, **extra) -> None:
        c.open_decision = reason
        self._job(s, "decision_card", contact_id=c.id, reason=reason, text=text, **extra)
        if daily:
            self._job(
                s,
                "decision_reminder",
                run_at=add_business_days(self.now(), 1, self.settings),
                contact_id=c.id,
                reason=reason,
                text=text,
            )

    def _latest_trigger(self, s: Session, company_id: int) -> Trigger | None:
        return s.scalars(
            select(Trigger)
            .where(Trigger.company_id == company_id)
            .order_by(Trigger.occurred_on.desc().nulls_last())
        ).first()

    def _thread(self, s: Session, contact_id: int) -> list[Message]:
        return list(s.scalars(select(Message).where(Message.contact_id == contact_id).order_by(Message.id)))

    def _is_suppressed(self, s: Session, email: str) -> bool:
        email = email.lower()
        return s.scalar(
            select(
                exists().where(
                    ((Suppression.scope == "email") & (func.lower(Suppression.value) == email))
                    | (
                        (Suppression.scope == "domain")
                        & (func.lower(Suppression.value) == email.rsplit("@")[-1])
                    )
                )
            )
        )

    @staticmethod
    def opening(body: str) -> str:
        """The first line after the greeting: what colleagues must never share."""
        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        return paragraphs[1] if len(paragraphs) > 1 else (paragraphs[0] if paragraphs else "")

    # ------------------------------------------------------------------ starting and drafting

    def _slot_free(self, s: Session, company_id: int, role: str, exclude: int = 0) -> bool:
        """At most one main contact and two side contacts per company at once."""
        active = s.scalar(
            select(func.count())
            .select_from(Contact)
            .where(
                Contact.company_id == company_id,
                Contact.role == role,
                Contact.id != exclude,
                Contact.state.not_in(tuple(TERMINAL_STATES)),
                (Contact.step > 0) | (Contact.state != State.READY),  # started, not just created
            )
        )
        return active < CONTACT_LIMITS[role]

    def start(self, contact_id: int) -> bool:
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            if c.state is not State.READY or c.step:
                return False
            if not self._slot_free(s, c.company_id, c.role, exclude=c.id):
                self._stop(s, c, Event.STOP, "company contact limit")
                self._alert(s, f"{c.email} was not started: the company is at its contact limit.")
                return False
            self._job(s, "crm_upsert", dedupe=f"crm_upsert:{c.id}:{c.sequence_no}", contact_id=c.id)
            self._job(s, "draft", contact_id=c.id, step=1)
            return True

    def _h_draft(self, p: dict) -> None:
        cid, step, reapprove = p["contact_id"], p["step"], p.get("reapprove", False)
        with self.sf() as s:
            c = s.get(Contact, cid)
            wanted = State.SENDING if reapprove else State.READY
            if c.state is not wanted or c.step + 1 != step:
                return
            wait = self._company_waits(s, c)
            if wait:
                raise Reschedule(wait, "company waits")
            co = s.get(Company, c.company_id)
            trigger = self._latest_trigger(s, c.company_id)
            colleague_bodies = s.scalars(
                select(Message.body)
                .join(Contact, Contact.id == Message.contact_id)
                .where(Contact.company_id == c.company_id, Contact.id != c.id, Message.step == 1)
            ).all()
            avoid = [self.opening(b) for b in colleague_bodies if b]
            avoid_templates = list(  # two people at one company never get the same version
                s.scalars(
                    select(Message.template)
                    .join(Contact, Contact.id == Message.contact_id)
                    .where(
                        Contact.company_id == c.company_id,
                        Contact.id != c.id,
                        Message.step == step,
                        Message.template.is_not(None),
                    )
                    .distinct()
                )
            )
        try:
            if step == 1:
                draft = self.writer.write_first(c, co, trigger, self.company, avoid, avoid_templates)
                if same_opener(self.opening(draft.body), avoid):
                    raise RuntimeError("writer repeated a colleague's opening")
            else:
                draft = self.writer.write_follow_up(c, co, step, self.company, avoid_templates)
        except DraftFailed as e:
            self._draft_failed(cid, wanted, e, f"email {step}")
            return
        except ModelCapReached:
            self._cap_alert()
            raise
        body = with_footer(layout(draft.body), self.company)
        if problems := copy_problems(body, company=self.company):
            raise RuntimeError(f"draft failed copy rules: {problems}")

        now = self.now()
        expires = add_business_days(now, 3, self.settings)
        if trigger and trigger.expires_on:
            expires = min(expires, datetime.combine(trigger.expires_on, time(0), PT).astimezone(UTC))
        with self.sf.begin() as s:
            c = self._lock(s, cid)
            if c.state is not wanted or c.step + 1 != step:
                return
            self._assign_inbox(s, c)
            m = Message(
                contact_id=cid,
                direction="out",
                step=step,
                subject=(self._thread_subject(s, c.id, self._sequence_thread(s, c)) if step > 1 else None)
                or draft.subject,
                body=body,
                status="draft",
                template=draft.template,
                idempotency_key=f"{cid}:{c.sequence_no}:{step}",
                expires_at=expires,
                created_at=now,
            )
            s.add(m)
            s.flush()
            if not reapprove:
                self._fire(s, c, Event.DRAFTED)
            self._post_draft(s, c, m, nudge_at=add_business_days(now, 1, self.settings), kind="nudge_draft")

    def _goes_by_itself(self, s: Session, m: Message) -> bool:
        """Rule 1: on `auto` ALF approves its own draft. A reply only when it is sure about it."""
        if note_kind(m) in ("cancelled", "rebook"):
            return self._note_goes_by_itself(s, m)
        action = action_for(m)
        if level_for(self.settings, action) != "auto":
            return False
        if action not in ("reply", "booking"):
            return True
        theirs = s.get(Message, m.answers_message_id)
        r = ReplyRead.model_validate(theirs.read) if theirs is not None and theirs.read else None
        text = strip_ours(new_text(theirs.body or ""), self.company) if theirs else ""
        if action == "booking":
            return sure_enough_to_book(r, text, m.book_at, self.now())
        return sure_enough_to_send(r, text)

    def _draft_failed(self, cid: int, wanted: State, e: DraftFailed, what: str) -> None:
        """The writer could not meet the rules. A person decides: redraft, or stop."""
        with self.sf.begin() as s:
            c = self._lock(s, cid)
            if c.state is not wanted or c.open_decision:
                return
            self._decision(
                s,
                c,
                "draft_failed",
                f"The writer could not draft {what} within the rules: {', '.join(e.problems)}",
            )

    def _cap_alert(self) -> None:
        with self.sf.begin() as s:
            today = self.now().astimezone(PT).date()
            self._alert(
                s,
                "Today's model spending cap is reached. Drafting resumes tomorrow; replies are still read.",
                dedupe=f"model_cap:{today}",
            )

    def _post_draft(self, s: Session, c: Contact, m: Message, nudge_at: datetime, kind: str) -> None:
        if self._goes_by_itself(s, m):
            if self.settings.slack_style == "pings":  # it is in the day's activity; nobody needs to act
                self._record_approval(s, c, m, "auto", self.now())
                return
            self._record_approval(s, c, m, "auto", self.now())
            who = " ".join(x for x in (c.first_name, c.last_name) if x)
            at = s.get(Company, c.company_id).name
            if m.answers_message_id is None:
                what = "the meeting reminder" if m.template == REMINDER else f"email {m.step}"
                self._alert(s, f"Sending {what} to {who} at {at} automatically.")
            elif m.book_at is not None:
                doing = "Moving" if c.state is State.BOOKED else "Booking"
                self._alert(s, f"{doing} {who} at {at} for {format_slot(m.book_at)} automatically.")
            else:
                kind_read = (s.get(Message, m.answers_message_id).read or {}).get("category", "reply")
                self._alert(s, f"Answered {who} at {at} automatically ({kind_read.replace('_', ' ')}).")
            return
        if self.settings.slack_style == "pings" and m.answers_message_id is None:
            at = self.now()  # one ping an hour, not one a draft
            if not self.settings.demo_mode:
                at = at.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            self._job(s, "drafts_ping", run_at=at, dedupe=f"drafts_ping:{at.isoformat()}")
        else:
            self._job(s, "card_approval", dedupe=f"card:{m.id}:0", message_id=m.id)
        self._job(s, "expire_draft", run_at=m.expires_at, contact_id=c.id, message_id=m.id)
        self._job(s, kind, run_at=nudge_at, contact_id=c.id, message_id=m.id)

    def _h_card_approval(self, p: dict) -> None:
        with self.sf() as s:
            m = s.get(Message, p["message_id"])
            if m.status != "draft":
                return
            c = s.get(Contact, m.contact_id)
            trigger = self._latest_trigger(s, c.company_id)
            company_name = s.get(Company, c.company_id).name
            seen = [x for x in self._thread(s, c.id) if x.status in ("sent", "queued", "received")]
            call = self._open_call(s, c.id) if m.answers_message_id is not None else None
        if call is not None:
            self.chat.post_approval(m, c, trigger, thread=seen, company_name=company_name, call=call)
        else:
            self.chat.post_approval(m, c, trigger, thread=seen, company_name=company_name)

    def _h_drafts_ping(self, p: dict) -> None:
        """One line for every first email and follow-up waiting, however many there are."""
        with self.sf() as s:
            n = s.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.status == "draft", Message.answers_message_id.is_(None))
            )
        if n:
            what = "email is" if n == 1 else "emails are"
            self.chat.post_ping(f"✍️ {n} {what} ready for your OK. In Claude, say: show me your drafts.")

    def _h_nudge_draft(self, p: dict) -> None:
        if self.settings.slack_style == "pings":
            return  # the hourly ping already said so
        with self.sf() as s:
            m = s.get(Message, p["message_id"])
            if m.status == "draft":
                self.chat.post_alert(
                    f"A draft for {s.get(Contact, m.contact_id).email} is waiting for approval."
                )

    def _h_nudge_reply(self, p: dict) -> None:
        with self.sf() as s:
            m = s.get(Message, p["message_id"])
            if m.status != "draft":
                return
            email = s.get(Contact, m.contact_id).email
        who = self.settings.reply_backup_slack_id if p.get("backup") else self.settings.reply_owner_slack_id
        self.chat.post_alert(f"<@{who}> {email} replied and the answer is still waiting for you.")

    def _h_expire_draft(self, p: dict) -> None:
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            if m.status == "draft" and m.expires_at <= self.now():
                self._expire(s, c, m)

    def _expire(self, s: Session, c: Contact, m: Message) -> None:
        """An expired draft is never sent: it is cancelled and written again."""
        m.status = "cancelled"
        if self._redraft_note(s, c, m):
            return
        if m.answers_message_id is not None:
            if c.state is State.CONVERSING:
                kind = "nudge" if (m.idempotency_key or "").startswith("nudge:") else "answer"
                self._job(s, "reply_draft", contact_id=c.id, answers=m.answers_message_id, kind=kind)
        elif c.state is State.AWAITING_APPROVAL:
            self._fire(s, c, Event.DRAFT_EXPIRED)
            self._job(s, "draft", contact_id=c.id, step=c.step + 1)
        elif c.state is State.SENDING:
            self._job(s, "draft", contact_id=c.id, step=c.step + 1, reapprove=True)

    # ------------------------------------------------------------------ approvals

    def approve(self, message_id: int, by: str, edited_body: str | None = None) -> str:
        now = self.now()
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            if m.status != "draft":
                return f"already_{m.status}"
            if m.expires_at is not None and m.expires_at <= now:
                self._expire(s, c, m)
                return "expired"
            original = None
            if edited_body is not None:
                body = with_footer(edited_body, self.company)
                if problems := copy_problems(body, cold=m.answers_message_id is None, company=self.company):
                    return "copy_problems:" + ",".join(problems)
                original, m.body = m.body, body
            self._record_approval(s, c, m, by, now, original)
            return "approved"

    def _record_approval(
        self, s: Session, c: Contact, m: Message, by: str, now: datetime, original: str | None = None
    ) -> None:
        """Approved by a person, or by ALF itself (`by="auto"`). The send still runs every check."""
        approval = Approval(
            message_id=m.id,
            decision="approved",
            decided_by=by,
            original_body=original,
            seconds_open=(now - m.created_at).total_seconds(),
            created_at=now,
        )
        s.add(approval)
        m.status = "approved"
        s.flush()
        if m.answers_message_id is None and c.state is State.AWAITING_APPROVAL:
            self._fire(s, c, Event.APPROVED)
        if self._approved_note(s, c, m, approval.id, by):
            return
        if m.book_at is not None:  # the invite first: the reply then tells the truth
            self._job(
                s, "book_and_send", dedupe=f"book:{approval.id}", contact_id=c.id, message_id=m.id, by=by
            )
            return
        self._job(s, "send", dedupe=f"send:{approval.id}", contact_id=c.id, message_id=m.id)

    def reject(self, message_id: int, by: str) -> str:
        now = self.now()
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            if m.status != "draft":
                return f"already_{m.status}"
            m.status = "cancelled"
            s.add(Approval(message_id=m.id, decision="rejected", decided_by=by, created_at=now))
            if m.answers_message_id is None:
                if c.state is State.AWAITING_APPROVAL:
                    self._fire(s, c, Event.REJECTED, reason=f"draft rejected by {by}")
                    self._end_sequence(s, c)
                elif c.state is State.SENDING:  # a re-approval draft: rejecting it stops, like the first
                    self._stop(s, c, Event.STOP, f"draft rejected by {by}")
            else:
                self._decision(
                    s,
                    c,
                    "reply_rejected",
                    "The suggested answer was rejected. Redraft, I'll answer myself, or stop?",
                    answers=m.answers_message_id,
                )
            return "rejected"

    # ------------------------------------------------------------------ sending

    def _h_send(self, p: dict) -> None:
        now = self.now()
        with self.sf() as s:  # a worker died during the mailer call: look in Sent, never resend
            m = s.get(Message, p["message_id"])
            if m.status == "sending":
                c = s.get(Contact, m.contact_id)
                died = (c, m)
            else:
                died = None
        if died:
            self._after_unclear_send(*died, why="the worker stopped mid-send")
            return
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            if m.status == "sending":  # a worker died after the mailer call: never resend
                self._send_unknown(s, c, m, "the worker stopped mid-send")
                return
            if m.status != "approved":
                return
            is_reply = m.answers_message_id is not None
            expected = State.CONVERSING if is_reply else State.SENDING
            if p.get("booked"):  # the reply to a meeting already on the calendar
                expected = State.BOOKED
            if c.state is not expected:
                m.status = "cancelled"  # the contact moved on since this was approved
                return
            blockers = send_blockers(s, c, m, self.settings, company=self.company, now=now)
            if not is_reply and self._poll_stale(s, now):
                blockers.append("mail_poll_stale")
            blockers += self._inbox_blockers(s, c, m, now)
            if not in_send_window(now, self.settings) and not is_reply:
                blockers.append("outside_window")
            if not is_reply and (wait := self._company_waits(s, c)):
                blockers.append("company_resting" if wait.date() != now.date() else "colleague_engaged")
            temporary = [b for b in blockers if b in TEMPORARY_BLOCKERS]
            permanent = [b for b in blockers if b not in TEMPORARY_BLOCKERS]
            if permanent:
                if set(permanent) & STOPPING_BLOCKERS and not self._main_blocked(s, c):
                    bad = [x for x in m.cc or [] if recipient_problems(s, x, self.settings)]
                    m.status = "cancelled"
                    self._decision(
                        s,
                        c,
                        "cc_blocked",
                        f"Email to {c.email} was cancelled: CC {', '.join(bad)} can't be emailed. "
                        "Redraft without them, or stop?",
                    )
                    return
                self._blocked(s, c, m, permanent)
                return
            if temporary:
                if "outside_window" in temporary:
                    raise Reschedule(next_send_slot(now, self.settings), "outside_window")
                if "inbox_daily_cap" in temporary:
                    with self.sf.begin() as own:  # its own transaction: the reschedule rolls this one back
                        self._alert(
                            own,
                            f"{c.sender} reached its daily limit; email to {c.email} waits for tomorrow.",
                            dedupe=f"inbox_cap:{c.sender}:{now.astimezone(PT).date()}",
                        )
                    raise Reschedule(next_send_slot(self._tomorrow(now), self.settings), "inbox_daily_cap")
                raise Reschedule(now + timedelta(minutes=15), ",".join(temporary))
            thread_ref = self._thread_ref(s, c, m)
            references = self._references(s, c, thread_ref) if thread_ref else []
            m.sender = c.sender
            m.rfc822_id = m.rfc822_id or self._new_message_id(c.sender)
            m.dispatched_at = now
            m.status = "sending"
        try:
            if thread_ref:
                ref = self.mailer.send_in_thread(c, m, thread_ref, references)
            else:
                ref = self.mailer.send_first(c, m)
        except (MailRejected, ServiceDown):  # a mailer raises these only when nothing was sent
            with self.sf.begin() as s:
                m2 = s.get(Message, m.id, with_for_update=True)
                m2.status, m2.dispatched_at = "approved", None
            raise
        except Exception as e:  # a timeout or anything unclear: look in Sent; never resend blindly
            self._after_unclear_send(c, m, why=type(e).__name__)
            return
        with self.sf.begin() as s:
            c, m = self._locked_message(s, m.id)
            m.provider_id = ref
            if m.status != "sending":  # another worker already handed it to a person: keep that
                self._alert(s, f"Email to {c.email} was accepted ({ref}) after it was marked needs_human.")
                return
            m.status = "queued"
            self._job(
                s,
                "check_queued",
                run_at=add_business_days(now, 1, self.settings),
                contact_id=c.id,
                message_id=m.id,
            )
        try:  # accepted is not sent: it is sent once the provider shows it in the Sent folder
            self._confirm_queued(m.id)
        except Exception as e:
            log.warning(
                "email %s is queued; confirming it failed (%s), the poll will retry", m.id, type(e).__name__
            )

    def _after_unclear_send(self, c: Contact, m: Message, why: str) -> None:
        try:
            found = self.mailer.find_sent(c, m)
        except Exception as e:
            log.warning("searching Sent for email %s failed: %s", m.id, type(e).__name__)
            found = None
        with self.sf.begin() as s:
            c, m = self._locked_message(s, m.id)
            if m.status != "sending":  # already resolved by someone else
                return
            if found is None or not found.provider_id:
                self._send_unknown(s, c, m, f"{why}; not found in Sent")
                return
            m.provider_id, m.status = found.provider_id, "queued"
        self.on_mail_event(found)

    # ------------------------------------------------------------------ sending inboxes

    def _day_start(self, now: datetime) -> datetime:
        return datetime.combine(now.astimezone(PT).date(), time(0), PT).astimezone(UTC)

    def _tomorrow(self, now: datetime) -> datetime:
        return datetime.combine(now.astimezone(PT).date() + timedelta(days=1), time(0), PT).astimezone(UTC)

    def _sent_today(self, s: Session, inbox: str, now: datetime) -> int:
        """Every email the agent handed over from this inbox today (Pacific), follow-ups included.
        Answers to a prospect's reply are a person's and don't count."""
        return s.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.direction == "out", func.lower(Message.sender) == inbox.lower())
            .where(Message.answers_message_id.is_(None), Message.dispatched_at >= self._day_start(now))
        )

    def _waiting(self, s: Session, inbox: str, now: datetime, follow_ups: bool) -> int:
        """Emails for this inbox's contacts still to go out: unsent follow-ups plus follow-up timers due
        today, or (follow_ups=False) unsent first emails."""
        on_inbox = select(Contact.id).where(func.lower(Contact.sender) == inbox.lower())
        drafts = s.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.contact_id.in_(on_inbox), Message.direction == "out", Message.status.in_(UNSENT))
            .where(
                Message.answers_message_id.is_(None), Message.step > 1 if follow_ups else Message.step == 1
            )
        )
        if not follow_ups:
            return drafts
        timers = s.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.kind == "follow_up", Job.status == "pending", Job.run_at < self._tomorrow(now))
            .where(Job.payload["contact_id"].as_integer().in_(on_inbox))
        )
        return drafts + timers

    def _assign_inbox(self, s: Session, c: Contact) -> None:
        """A new contact gets their company's inbox, or else the least-used inbox under its daily limit
        (ties go to the first listed). Either way they keep it for the whole sequence."""
        if not self.company.sending_inboxes or self.company.inbox(c.sender):
            return
        now = self.now()
        co = s.get(Company, c.company_id, with_for_update=True)
        if not self.company.inbox(co.sender):
            loads = []
            for n, inbox in enumerate(self.company.sending_inboxes):
                used = self._sent_today(s, inbox.email, now)
                used += self._waiting(s, inbox.email, now, True) + self._waiting(s, inbox.email, now, False)
                loads.append((used >= inbox.daily_limit, used, n, inbox.email))
            co.sender = min(loads)[3]
        c.sender = co.sender

    def _inbox_blockers(self, s: Session, c: Contact, m: Message, now: datetime) -> list[str]:
        if not self.company.sending_inboxes:
            return []
        self._assign_inbox(s, c)  # contacts drafted before inboxes were configured
        inbox = self.company.inbox(c.sender)
        if inbox is None:
            return ["inbox_not_configured"]
        if inbox.email.lower() in getattr(self.mailer, "inbox_problems", {}):
            return ["inbox_signed_out"]  # waits without using a retry; the poll alerts once a day
        if m.answers_message_id is not None:
            return []
        used = self._sent_today(s, inbox.email, now)
        if m.step == 1:  # follow-ups go first; new contacts get what is left
            used += self._waiting(s, inbox.email, now, follow_ups=True)
        return ["inbox_daily_cap"] if used >= inbox.daily_limit else []

    def _blockers(self, s: Session, c: Contact, m: Message, now: datetime) -> tuple[list[str], list[str]]:
        """Why this reply may not go now: (temporary, permanent). Checked before the calendar changes."""
        found = send_blockers(s, c, m, self.settings, company=self.company, now=now)
        found += self._inbox_blockers(s, c, m, now)
        temporary = [b for b in found if b in TEMPORARY_BLOCKERS]
        return temporary, [b for b in found if b not in TEMPORARY_BLOCKERS]

    @staticmethod
    def _new_message_id(sender: str | None) -> str:
        domain = (sender or "bdr.invalid").rpartition("@")[2]
        return f"<bdr-{uuid.uuid4().hex}@{domain}>"

    def _references(self, s: Session, c: Contact, thread_ref: str) -> list[str]:
        """The Message-IDs of the thread so far, oldest first; the last is what this email answers."""
        return list(
            s.scalars(
                select(Message.rfc822_id)
                .where(Message.contact_id == c.id, Message.thread_ref == thread_ref)
                .where(Message.status.in_(("sent", "received")), Message.rfc822_id.is_not(None))
                .order_by(Message.id)
            )
        )

    def _thread_subject(self, s: Session, cid: int, thread_ref: str | None = None) -> str | None:
        """ "Re: <first subject>" for an email that goes into an existing thread."""
        q = select(Message.subject).where(
            Message.contact_id == cid, Message.direction == "out", Message.status == "sent"
        )
        q = (
            q.where(Message.thread_ref == thread_ref)
            if thread_ref
            else q.where(Message.thread_ref.is_not(None))
        )
        first = s.scalar(q.where(Message.subject.is_not(None)).order_by(Message.id).limit(1))
        if not first:
            return None
        return first if first.lower().startswith("re:") else f"Re: {first}"

    def _thread_ref(self, s: Session, c: Contact, m: Message) -> str | None:
        if m.answers_message_id is not None:
            return s.get(Message, m.answers_message_id).thread_ref
        return None if m.step == 1 else self._sequence_thread(s, c)

    @staticmethod
    def _sequence_thread(s: Session, c: Contact) -> str | None:
        """The thread this sequence's first email started. A comeback never continues the old one."""
        return s.scalar(
            select(Message.thread_ref)
            .where(Message.contact_id == c.id, Message.direction == "out", Message.status == "sent")
            .where(Message.idempotency_key.like(f"{c.id}:{c.sequence_no}:%"))
            .where(Message.thread_ref.is_not(None))
            .order_by(Message.id)
            .limit(1)
        )

    def _main_blocked(self, s: Session, c: Contact) -> bool:
        return (
            bool(recipient_problems(s, c.email, self.settings)) or s.get(Company, c.company_id).do_not_contact
        )

    def _blocked(self, s: Session, c: Contact, m: Message, reasons: list[str]) -> None:
        if set(reasons) & STOPPING_BLOCKERS:
            m.status = "cancelled"
            if c.state is not State.SUPPRESSED:
                self._stop(s, c, Event.STOP, "blocked: " + ",".join(sorted(set(reasons) & STOPPING_BLOCKERS)))
        elif "expired" in reasons:
            self._expire(s, c, m)
        elif "superseded" in reasons:
            m.status = "cancelled"
        else:  # copy problems or a missing footer: back to a person
            m.status = "draft"
            self._job(s, "card_approval", message_id=m.id)
            self._alert(s, f"Email to {c.email} was blocked before sending: {', '.join(reasons)}.")

    def _send_unknown(self, s: Session, c: Contact, m: Message, why: str) -> None:
        m.status = "needs_human"
        if m.answers_message_id is None and c.state is State.SENDING:
            self._fire(s, c, Event.SEND_UNKNOWN, reason=why)
        self._decision(
            s,
            c,
            "send_unknown",
            f"We can't tell whether the email to {c.email} went out ({why}). It was sent / It was not sent",
            message_id=m.id,
        )

    def _h_check_queued(self, p: dict) -> None:
        """Queued for a business day: ask the provider what happened; if it can't say, ask a person."""
        with self.sf() as s:
            m = s.get(Message, p["message_id"])
            if m.status != "queued":
                return
            since, ref = m.created_at, m.provider_id
        for event in self.mailer.fetch_events(since):
            if event.provider_id == ref and event.kind in ("sent", "bounce"):
                self.on_mail_event(event)
        self._confirm_queued(p["message_id"])
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            if m.status == "queued":
                self._send_unknown(s, c, m, "queued for over a business day")

    # ------------------------------------------------------------------ polling the provider

    def _poll_stale(self, s: Session, now: datetime) -> bool:
        """With a polled provider, cold email waits while we can't hear back from it."""
        if not getattr(self.mailer, "polls", False):
            return False
        flag = s.get(Flag, "mail_poll_ok")
        return flag is None or now - datetime.fromisoformat(flag.value) > MAIL_POLL_STALE

    def _confirm_queued(self, message_id: int) -> None:
        with self.sf() as s:
            m = s.get(Message, message_id)
            if m.status != "queued":
                return
            c = s.get(Contact, m.contact_id)
        if event := self.mailer.check_sent(c, m):
            self.on_mail_event(event)

    def _poll_every(self) -> timedelta:
        return DEMO_MAIL_POLL_EVERY if self.settings.demo_mode else MAIL_POLL_EVERY

    def _schedule_poll(self, at: datetime) -> None:
        slot = at.replace(second=0, microsecond=0)
        with self.sf.begin() as s:
            self._job(s, "mail_poll", run_at=slot, dedupe=f"mail_poll:{slot.isoformat()}")

    def _h_mail_poll(self, p: dict) -> None:
        """Every 15 minutes (every minute in demo mode): new replies and bounces, emails waiting to be
        confirmed, and the trial."""
        now = self.now()
        self._schedule_poll(now + self._poll_every())  # first, so a failing poll never stops polling
        with self.sf() as s:
            flag = s.get(Flag, "mail_poll_ok")
            # The very first poll starts from now, so mail already in the inboxes (welcome emails, tests)
            # is never read as a reply. Later polls overlap the last one; events are idempotent.
            since = datetime.fromisoformat(flag.value) - self._poll_every() if flag else now
            queued = list(
                s.scalars(select(Message.id).where(Message.status == "queued").order_by(Message.id))
            )
        for event in self.mailer.fetch_events(since):
            self.on_mail_event(event)
        for mid in queued:
            try:
                self._confirm_queued(mid)
            except Exception as e:  # one email's check never stops the others; check_queued is the backstop
                log.warning("confirming email %s failed: %s", mid, type(e).__name__)
        ends = self.mailer.trial_ends_on()
        today = now.astimezone(PT).date()
        with self.sf.begin() as s:
            for inbox, why in getattr(self.mailer, "inbox_problems", {}).items():
                self._alert(
                    s,
                    f"{inbox} can't sign in to Gmail: {why}. Its email waits; the other inboxes carry on. "
                    f"Run bdr.cli gmail-login {inbox}, then update GMAIL_REFRESH_TOKENS on the worker.",
                    dedupe=f"inbox_signin:{inbox}:{today}",
                )
            if ends and ends - now.astimezone(PT).date() <= timedelta(days=TRIAL_WARNING_DAYS):
                self._alert(s, f"The email provider's trial ends on {ends}.", dedupe=f"trial_end:{ends}")
            s.merge(Flag(name="mail_poll_ok", value=now.isoformat()))

    # ------------------------------------------------------------------ provider events

    def on_mail_event(self, event: MailEvent) -> None:
        if event.kind == "reply" and event.inbound is not None:
            self.on_reply(event.inbound)
            return
        if event.kind == "unsubscribe" and event.email:
            self.opt_out(event.email, "email", by="provider")
            return
        now = event.at or self.now()
        with self.sf.begin() as s:
            mid = None
            if event.provider_id:
                mid = s.scalar(select(Message.id).where(Message.provider_id == event.provider_id))
            elif event.rfc822_id and (
                found := s.scalar(
                    select(Message.id).where(Message.rfc822_id == event.rfc822_id, Message.direction == "out")
                )
            ):
                mid = found
            elif event.thread_ref:  # a bounce names the thread, not our email
                mid = s.scalar(
                    select(Message.id)
                    .where(Message.thread_ref == event.thread_ref, Message.direction == "out")
                    .where(Message.status.in_(("queued", "sent")))
                    .order_by(Message.id.desc())
                    .limit(1)
                )
            if mid is None:
                ref = event.provider_id or event.thread_ref
                what = "a bounce" if event.kind == "bounce" else f"provider event {event.kind}"
                self._alert(
                    s,
                    f"We couldn't match {what} ({ref}) to any email we sent. A person should look.",
                    dedupe=f"unknown_event:{event.kind}:{ref}",
                )
                return
            c, m = self._locked_message(s, mid)
            if event.kind == "bounce":
                if c.state not in TERMINAL_STATES:
                    self._stop(s, c, Event.STOP, "bounced")
                self._alert(
                    s, f"Email to {c.email} bounced. The contact is stopped.", dedupe=f"bounce:{m.id}"
                )
                return
            if m.status == "sent":
                return
            m.status, m.sent_at = "sent", now
            m.thread_ref = event.thread_ref or m.thread_ref
            m.rfc822_id = event.rfc822_id or m.rfc822_id
            self._job(s, "crm_log_email", dedupe=f"log:{m.id}", contact_id=c.id, message_id=m.id)
            what = f"email {m.step}" if m.answers_message_id is None else "our reply"
            what = "meeting reminder" if m.template == REMINDER else what
            self._log(s, c, "✉️", "Emailed", f"sent:{m.id}", details=f"{what}: {m.subject or ''}")
            if m.answers_message_id is None:
                c.step = max(c.step, m.step or 0)
                if self._fire(s, c, Event.SENT) is State.WAITING:
                    self._job(
                        s,
                        "follow_up",
                        run_at=follow_up_at(now, self.settings),
                        dedupe=f"follow:{m.id}",
                        contact_id=c.id,
                        step=c.step,
                    )
            elif c.state is State.CONVERSING and not (m.idempotency_key or "").startswith("nudge:"):
                self._job(
                    s,
                    "quiet",
                    run_at=add_business_days(now, 2, self.settings),
                    dedupe=f"quiet:{m.id}",
                    contact_id=c.id,
                    anchor=m.id,
                )

    def _h_follow_up(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            if c.state is not State.WAITING or c.step != p["step"]:
                return
            if self._fire(s, c, Event.FOLLOW_UP_DUE) is State.READY:
                self._job(s, "draft", contact_id=c.id, step=c.step + 1)

    # ------------------------------------------------------------------ replies

    def on_reply(self, inbound: InboundEmail) -> int | None:
        """Stores the reply in its own transaction before any model sees it. Returns the stored id."""
        sender = inbound.from_email.strip().lower()
        try:
            with self.sf.begin() as s:
                if s.scalar(select(exists().where(Message.provider_id == inbound.provider_id))):
                    return None
                cid, unknown_sender = self._match_reply(s, inbound, sender)
                m = Message(
                    contact_id=cid,
                    direction="in",
                    status="received",
                    body=inbound.new_text,
                    provider_id=inbound.provider_id,
                    thread_ref=inbound.thread_ref,
                    rfc822_id=inbound.rfc822_id,
                    cc=inbound.cc,
                    created_at=self.now(),
                )
                if cid is None:
                    m.category = "unmatched"
                s.add(m)
                s.flush()
                if cid is None:
                    self._alert(s, f"A reply from {sender} matches no contact. It is stored for a person.")
                else:
                    self._job(
                        s,
                        "classify",
                        dedupe=f"classify:{m.id}",
                        contact_id=cid,
                        message_id=m.id,
                        sender=sender,
                        unknown_sender=unknown_sender,
                    )
                return m.id
        except IntegrityError:  # the same webhook, twice at once
            return None

    @staticmethod
    def _match_reply(s: Session, inbound: InboundEmail, sender: str) -> tuple[int | None, bool]:
        """Which contact a reply belongs to, and whether a person must confirm it (`unknown_sender`).

        The thread comes first, the From address last. In one of our threads the reply is certain when
        it comes from the contact's mailbox: the address itself, or the same mailbox without a
        "+tag" (dana+x@ answered from dana@). Anyone else in the thread goes to a person; nothing is
        guessed.
        """
        if inbound.thread_ref:
            cid = s.scalar(
                select(Message.contact_id)
                .where(Message.thread_ref == inbound.thread_ref, Message.direction == "out")
                .limit(1)
            )
            if cid is not None:
                return cid, mailbox(s.get(Contact, cid).email) != mailbox(sender)
        return s.scalar(select(Contact.id).where(func.lower(Contact.email) == sender)), False

    def _h_classify(self, p: dict) -> None:
        with self.sf() as s:
            m = s.get(Message, p["message_id"])
            if m.category is not None:
                return
            c = s.get(Contact, m.contact_id)
            from_suppressed = c.state is State.SUPPRESSED or self._is_suppressed(s, p["sender"])
            thread = [  # what the prospect actually saw or wrote; never unsent drafts
                x.body or ""
                for x in self._thread(s, c.id)
                if x.id != m.id and x.status in ("sent", "queued", "received")
            ]
        if from_suppressed:
            with self.sf.begin() as s:
                c, m = self._locked_message(s, p["message_id"])
                m.category = "from_suppressed"
                self._alert(
                    s, f"{p['sender']} is suppressed but wrote to us. Nothing was drafted; please read it."
                )
            return
        text = m.body or ""
        text = strip_ours(new_text(text), self.company)  # quoted text and our footer are never theirs
        if PLAIN_UNSUBSCRIBE.match(text):
            result = ReplyRead(category="unsubscribe", confidence=1.0)
        elif not text:
            result = ReplyRead(category="unclear", confidence=0.0)
        else:
            result = self.reader.read(text, thread, self.now().astimezone(PT).date())
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            if m.category is not None:
                return
            self._route(s, c, m, result, p["sender"], p["unknown_sender"])
            self._job(  # memory/jobs.py: its own job, so it can never hold up an answer
                s,
                "remember",
                dedupe=f"remember:reply:{m.id}",
                source_type="reply",
                source_id=m.id,
                said_by=p["sender"],
                sure_who=not p["unknown_sender"],
            )

    def _route(
        self, s: Session, c: Contact, m: Message, r: ReplyRead, sender: str, unknown_sender: bool
    ) -> None:
        m.category, m.read = r.category, r.model_dump(mode="json")
        cat = r.category
        if cat == "auto_reply":
            return
        self._log(s, c, "💬", "Reply from", f"read:{m.id}", details=f"Read as {cat.replace('_', ' ')}.")
        if cat != "unsubscribe" and (unknown_sender or r.confidence < CONFIDENCE_FLOOR):
            cat = "unclear"
        if cat == "soft_no" and c.soft_nos >= 1:
            cat = "firm_no"  # a second soft no counts as a firm no
        if c.open_decision == "owner_handling" and cat not in ACT_ALONE:
            self._alert(
                s,
                f"<@{self.settings.reply_owner_slack_id}> {c.email} wrote again in a thread you handle.",
            )
            return
        self._cancel_unsent(s, c)
        self._cancel_timers(s, c.id, kinds=("quiet", "over", "reply_draft", "decision_reminder"))
        co = s.get(Company, c.company_id)

        if r.whole_company:
            co.do_not_contact = True
            self._stop_colleagues(s, c, "company asked not to be contacted")

        if cat == "unsubscribe":
            self._suppress(s, {sender, c.email.lower()}, "email", "unsubscribed by reply")
        elif cat == "sensitive":
            if DELETION_OR_LEGAL.search(m.body or ""):
                self._suppress(s, {sender, c.email.lower()}, "email", "deletion or legal request")
            else:
                self._hold(s, c, "sensitive", "A sensitive reply needs a person. No draft was made.")
            self._alert(s, f"<@{self.settings.reply_owner_slack_id}> {c.email} sent a sensitive reply.")
        elif c.state is State.BOOKED and self._booked_reply(s, c, m, r, cat):
            pass  # moving or cancelling their meeting
        elif cat in ("firm_no", "wrong_person"):
            self._stop(s, c, Event.REPLY_STOP, cat)
            if cat == "firm_no":
                co.rest_until = self.now().astimezone(PT).date() + timedelta(days=90)
        elif cat == "out_of_office":
            self._out_of_office(s, c, m, r)
        elif cat == "check_back":
            self._check_back(s, c, m, r)
        elif cat in ENGAGED:
            self._engaged(s, c, m, r, cat)
        else:
            self._hold(s, c, "reply", "We couldn't read this reply with confidence. What should happen?")

    def _hold(self, s: Session, c: Contact, reason: str, text: str) -> None:
        self._cancel_timers(s, c.id)
        if c.state is not State.CONVERSING:  # in a conversation the card alone asks the person
            self._fire(s, c, Event.REPLY_UNCLEAR, reason=reason)
        if c.state not in TERMINAL_STATES:
            self._decision(s, c, reason, text)

    def _normalize_date(self, d: date | None) -> date | None:
        """A past date means next year if that is within 60 days. Beyond 180 days, ask a person."""
        if d is None:
            return None
        today = self.now().astimezone(PT).date()
        if d < today:
            d = d.replace(year=d.year + 1)
            if (d - today).days > 60:
                return None
        return d if (d - today).days <= 180 else None

    def _out_of_office(self, s: Session, c: Contact, m: Message, r: ReplyRead) -> None:
        back = self._normalize_date(r.resume_on)
        if back:
            resume_at = add_business_days(datetime.combine(back, time(9), PT), 1, self.settings)
        else:
            resume_at = self.now() + timedelta(days=7)
        if r.referred_name or r.referred_email:
            self._alert(
                s,
                f"{c.email} is out of office and named "
                f"{' '.join(filter(None, [r.referred_name, r.referred_email]))}. Add them as a side contact?",
            )
        if c.state in SEQUENCE_STATES:
            self._cancel_timers(s, c.id)
            self._fire(s, c, Event.REPLY_OUT_OF_OFFICE)
            c.resume_at = resume_at
            self._job(
                s, "resume", run_at=resume_at, contact_id=c.id, kind="sequence", token=resume_at.isoformat()
            )
        elif c.state is State.CONVERSING:  # only the quiet timer moves
            self._job(s, "quiet", run_at=resume_at, contact_id=c.id, anchor=m.id)
        elif c.state is State.HUMAN_HOLD:
            self._job(
                s, "decision_reminder", run_at=resume_at, contact_id=c.id, reason=c.open_decision, text=""
            )

    def _check_back(self, s: Session, c: Contact, m: Message, r: ReplyRead) -> None:
        when = self._normalize_date(r.resume_on)
        if when is None:
            self._hold(s, c, "reply", "They asked us to check back, but the date is unclear or far away.")
            return
        self._cancel_timers(s, c.id)
        if self._fire(s, c, Event.REPLY_CHECK_BACK) is not State.PAUSED:
            return
        resume_at = datetime.combine(when, time(9), PT).astimezone(UTC)
        c.resume_at = resume_at
        self._job(
            s,
            "resume",
            run_at=resume_at,
            contact_id=c.id,
            kind="check_back",
            answers=m.id,
            token=resume_at.isoformat(),
        )
        if (when - self.now().astimezone(PT).date()).days <= 60:
            self._alert(s, f"{c.email} asked us to check back on {when}. Send a placeholder invite today?")

    def _engaged(self, s: Session, c: Contact, m: Message, r: ReplyRead, cat: str) -> None:
        if self._fire(s, c, Event.REPLY_ENGAGED) is not State.CONVERSING:
            return
        c.open_decision = None
        if cat == "soft_no":
            c.soft_nos += 1
        if cat == "meeting" and r.chosen_time and self.calendar is None:
            local = r.chosen_time.astimezone(PT).strftime("%a %b %d %H:%M PT")
            theirs = r.timezone or "their time zone unknown"
            c.open_decision = "booking"
            self._job(
                s,
                "booking_card",
                contact_id=c.id,
                starts_at=r.chosen_time.isoformat(),
                words=m.body,
                note=f"{local} ({theirs})",
            )
        elif self._call_first(c, r, cat):
            answers_at = add_working_hours(self.now(), self.settings.call_first_minutes / 60, self.settings)
            self._job(s, "reply_draft", run_at=answers_at, contact_id=c.id, answers=m.id, kind="answer")
            self._call_task(s, c, "call_first", self.now(), card=False)
            self._job(
                s, "call_first_card", contact_id=c.id, message_id=m.id, answers_at=answers_at.isoformat()
            )
            return
        else:
            self._job(s, "reply_draft", contact_id=c.id, answers=m.id, kind="answer")
        if cat in INTERESTED:
            self._call_task(s, c, "interested_reply", self.now() + timedelta(hours=1))
        if cat == "referral" and r.referred_email:
            self._referral(s, c, r)

    def _call_first(self, c: Contact, r: ReplyRead, cat: str) -> bool:
        """A "not now", or interest with nothing asked: a call books more of these than an email does. A
        clear question, a meeting or a concern is answered at once, and a person calls as well."""
        vague = cat == "soft_no" or (cat == "question" and not r.open_questions)
        can_call = c.role == "main" and bool(c.phone) and not c.do_not_call
        return self.settings.call_first_minutes > 0 and vague and can_call

    def _h_call_first_card(self, p: dict) -> None:
        with self.sf() as s:
            c, m = s.get(Contact, p["contact_id"]), s.get(Message, p["message_id"])
            if self._open_call(s, c.id) is None:
                return
            co = s.get(Company, c.company_id)
        owner = next(
            (b.slack_id for b in self.company.bdrs if co.bdr in (b.name, b.value) and b.slack_id),
            self.settings.reply_owner_slack_id,
        )
        at = datetime.fromisoformat(p["answers_at"])
        self.chat.post_call_first(c, co.name, m.category, m.body or "", owner, at)

    def take_call(self, contact_id: int, by: str, talked: bool = False) -> str:
        """ "I've got it" on a call-now card: ALF holds its answer and that person owns the conversation.
        `talked`: they already spoke, so the call task is done as well."""
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            if talked:
                self._close_calls(s, c, "connected")
            if c.state is not State.CONVERSING:
                return f"already_{c.state.value}"
            if c.open_decision == "owner_handling":
                return "already_taken"
            last_in = select(func.max(Message.id)).where(
                Message.contact_id == c.id, Message.direction == "in"
            )
            answered = s.scalar(
                select(
                    exists().where(
                        Message.contact_id == c.id,
                        Message.answers_message_id == last_in.scalar_subquery(),
                        Message.status.in_(("approved", "sending", "queued", "sent", "needs_human")),
                    )
                )
            )
            if answered and not talked:
                return "already_answered"
            self._cancel_unsent(s, c)
            self._cancel_timers(s, c.id, kinds=("decision_reminder",))
            self._owner_handles(s, c)
            return "taken"

    def _answer_now(self, s: Session, contact_id: int) -> None:
        """They didn't pick up, so ALF stops waiting for a call and writes back."""
        s.execute(
            update(Job)
            .where(
                Job.kind == "reply_draft",
                Job.status == "pending",
                Job.payload["contact_id"].as_string() == str(contact_id),
                Job.run_at > self.now(),
            )
            .values(run_at=self.now())
        )

    def _referral(self, s: Session, c: Contact, r: ReplyRead) -> None:
        email = r.referred_email.strip().lower()
        exists_already = s.scalar(select(exists().where(func.lower(Contact.email) == email)))
        if not self._slot_free(s, c.company_id, "side"):
            self._alert(
                s, f"{c.email} referred {email}, but the company is at its contact limit. No intro drafted."
            )
            return
        if self._is_suppressed(s, email) or exists_already:
            self._alert(
                s, f"{c.email} referred {email}, who is suppressed or already a contact. No intro drafted."
            )
            return
        new = Contact(
            company_id=c.company_id,
            first_name=r.referred_name or email.split("@")[0].title(),
            email=email,
            role="side",
            max_step=2,
            state_reason=f"referral:{c.id}",
            created_at=self.now(),
        )
        s.add(new)
        s.flush()
        self._job(s, "crm_upsert", dedupe=f"crm_upsert:{new.id}:1", contact_id=new.id)
        self._job(s, "draft", contact_id=new.id, step=1)

    def _h_reply_draft(self, p: dict) -> None:
        cid, answers, kind = p["contact_id"], p["answers"], p.get("kind", "answer")
        key = f"nudge:{answers}" if kind == "nudge" else f"reply:{answers}"
        with self.sf() as s:
            c = s.get(Contact, cid)
            if c.state is not State.CONVERSING:
                return
            newer = s.scalar(
                select(
                    exists().where(Message.contact_id == cid, Message.direction == "in", Message.id > answers)
                )
            )
            live = s.scalar(
                select(exists().where(Message.idempotency_key == key, Message.status != "cancelled"))
            )
            if newer or live:
                return
            msgs = self._thread(s, cid)
            last_out = max((x.id for x in msgs if x.direction == "out" and x.status == "sent"), default=0)
            unanswered = [x.body or "" for x in msgs if x.direction == "in" and x.id > last_out] or [
                s.get(Message, answers).body or ""
            ]
            src = s.get(Message, answers)
            r = ReplyRead.model_validate(src.read) if src.read else None
            context = self._reply_context(s, c, p.get("guidance", ""))
        book_at = None
        if r and r.category == "meeting" and kind == "answer" and self.calendar is not None:
            book_at, offer = self._plan_meeting(c, r)
        else:
            offer = self._times_to_offer(r, kind)
        try:
            draft = self.writer.write_reply(
                c, unanswered, r, self.company, kind, offer, booked=book_at, context=context
            )
        except DraftFailed as e:
            self._draft_failed(cid, State.CONVERSING, e, "a reply")
            with self.sf.begin() as s:  # no reply card, so the call task gets its own card
                if (t := self._open_call(s, cid)) is not None:
                    self._job(s, "call_card", contact_id=cid, task_id=t.id, alone=True)
            return
        except ModelCapReached:
            self._cap_alert()
            raise
        body = with_footer(layout(draft.body), self.company)
        if problems := copy_problems(body, cold=False, company=self.company):
            raise RuntimeError(f"reply draft failed copy rules: {problems}")
        now = self.now()
        expires = add_business_days(now, 1, self.settings)
        if offer:  # never let them pick a time we can no longer honour
            expires = max(min(expires, offer[0] - timedelta(hours=20)), now + timedelta(hours=1))
        if book_at:
            expires = max(min(expires, book_at - timedelta(hours=2)), now + timedelta(minutes=30))
        with self.sf.begin() as s:
            c = self._lock(s, cid)
            if c.state is not State.CONVERSING:
                return
            m = Message(
                contact_id=cid,
                direction="out",
                subject=self._thread_subject(s, cid, src.thread_ref) or draft.subject,
                body=body,
                status="draft",
                template=draft.template,
                idempotency_key=key,
                answers_message_id=answers,
                thread_ref=src.thread_ref,
                expires_at=expires,
                book_at=book_at,
                created_at=now,
            )
            s.add(m)
            s.flush()
            self._post_draft(s, c, m, nudge_at=now + REPLY_NUDGE, kind="nudge_reply")
            backup_at = add_working_hours(now, REPLY_BACKUP_WORKING_HOURS, self.settings)
            self._job(s, "backup_reply", run_at=backup_at, contact_id=cid, message_id=m.id, backup=True)

    def _times_to_offer(self, r: ReplyRead | None, kind: str) -> tuple | None:
        """Two free times for every reply where a rep would propose them: we always take the lead."""
        wanted = kind in ("nudge", "check_back") or (r is not None and r.category in INTERESTED)
        if not wanted or (r is not None and r.category == "soft_no" and kind != "check_back"):
            return None
        if self.calendar is None:
            return offer_slots(self.now(), self.settings)
        now, minutes = self.now(), self.company.meeting_minutes
        try:
            busy = self.calendar.busy(*search_window(now, self.settings, None))
        except (CalendarRefused, ServiceDown):  # the usual times, unchecked; booking checks them again
            busy = None
        return free_offer(now, busy, self.settings, minutes) or free_offer(now, None, self.settings, minutes)

    def _reply_context(self, s: Session, c: Contact, guidance: str) -> ReplyContext:
        """What a good rep has in mind before answering: the whole conversation, who they are, why we
        wrote, and what teammates have taught ALF."""
        co = s.get(Company, c.company_id)
        trigger = self._latest_trigger(s, c.company_id)
        history = []
        for m in self._thread(s, c.id):
            if m.direction == "in":
                history.append(f"Them: {strip_ours(new_text(m.body or ''), self.company)}")
            elif m.status in ("sent", "queued"):
                history.append(f"Us: {body_without_footer(m.body or '', self.company)}")
        return ReplyContext(
            company=co.name,
            title=c.title or "",
            why_we_wrote=trigger.summary if trigger else "",
            history=history[-12:],
            known=dossier(s, c.company_id, c.id, self.now().astimezone(PT).date()).sayable()[:8],
            lessons=[n.text for n in team_lessons(s)],
            edits=self._recent_edits(s, c.id),
            guidance=guidance,
        )

    def _recent_edits(self, s: Session, contact_id: int, limit: int = 4) -> list[tuple[str, str]]:
        """The last replies a person rewrote before sending: the best lesson in how they want it said."""
        rows = s.execute(
            select(Approval.original_body, Message.body)
            .join(Message, Message.id == Approval.message_id)
            .where(Approval.original_body.is_not(None), Message.answers_message_id.is_not(None))
            .where(Message.contact_id != contact_id)
            .order_by(Approval.id.desc())
            .limit(limit)
        ).all()
        return [tuple(body_without_footer(x or "", self.company) for x in row) for row in rows]

    def redraft(self, message_id: int, by: str, how: str) -> str:
        """A person wants a reply draft written again, their way ("shorter, and offer the tasting")."""
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            if m.status != "draft":
                return f"already_{m.status}"
            if m.answers_message_id is None:
                return "not_a_reply"
            m.status = "cancelled"
            s.add(Approval(message_id=m.id, decision="redraft", decided_by=by, created_at=self.now()))
            kind = "nudge" if (m.idempotency_key or "").startswith("nudge:") else "answer"
            self._job(
                s, "reply_draft", contact_id=c.id, answers=m.answers_message_id, kind=kind, guidance=how[:500]
            )
            return "redrafting"

    def _h_resume(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            if c.state is not State.PAUSED or (c.resume_at and c.resume_at.isoformat() != p["token"]):
                return
            c.resume_at = None
            if p["kind"] == "check_back":
                self._fire(s, c, Event.RESUME_CONVERSATION)
                self._job(s, "reply_draft", contact_id=c.id, answers=p["answers"], kind="check_back")
            elif self._fire(s, c, Event.RESUME_SEQUENCE) is State.READY:
                self._job(s, "draft", contact_id=c.id, step=c.step + 1)

    def _newer_reply(self, s: Session, cid: int, anchor: int) -> bool:
        """A reply after `anchor` that is not an auto-reply. Unread replies count, to be safe."""
        return s.scalar(
            select(
                exists().where(
                    Message.contact_id == cid,
                    Message.direction == "in",
                    Message.id > anchor,
                    or_(Message.category.is_(None), Message.category != "auto_reply"),
                )
            )
        )

    def _h_quiet(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            if c.state is not State.CONVERSING or self._newer_reply(s, c.id, p["anchor"]):
                return
            if c.open_decision == "owner_handling":
                return
            self._fire(s, c, Event.CONVERSATION_QUIET)
            last_in = s.scalar(
                select(func.max(Message.id)).where(Message.contact_id == c.id, Message.direction == "in")
            )
            if last_in:
                self._job(s, "reply_draft", contact_id=c.id, answers=last_in, kind="nudge")
            self._call_task(s, c, "follow_up", self.now())
            self._job(
                s,
                "over",
                run_at=add_business_days(self.now(), 5, self.settings),
                contact_id=c.id,
                anchor=p["anchor"],
            )

    def _h_over(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            if c.state is not State.CONVERSING or self._newer_reply(s, c.id, p["anchor"]):
                return
            if c.open_decision == "owner_handling":
                return
            self._cancel_unsent(s, c)
            self._cancel_timers(s, c.id)
            self._fire(s, c, Event.CONVERSATION_OVER)

    # ------------------------------------------------------------------ calls and bookings

    def _call_task(
        self, s: Session, c: Contact, reason: str, due_at: datetime, card: bool = True
    ) -> CallTask | None:
        if c.role != "main" or not c.phone or c.do_not_call:
            return None
        open_task = s.scalars(
            select(CallTask).where(CallTask.contact_id == c.id, CallTask.status == "open")
        ).first()
        if open_task:
            if CALL_ORDER[reason] < CALL_ORDER.get(open_task.reason, 9):
                open_task.reason, open_task.due_at = reason, due_at
            return open_task
        task = CallTask(
            contact_id=c.id,
            reason=reason,
            brief=f"{reason.replace('_', ' ')}: {c.first_name} at {s.get(Company, c.company_id).name}",
            due_at=due_at,
            sequence_no=c.sequence_no,
            created_at=self.now(),
        )
        s.add(task)
        s.flush()
        self._job(s, "crm_call_task", dedupe=f"crm_call_task:{task.id}", contact_id=c.id, task_id=task.id)
        if card:
            self._job(s, "call_card", contact_id=c.id, task_id=task.id)
        return task

    def on_call_outcome(self, contact_id: int, outcome: str, starts_at: datetime | None = None) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            task = s.scalars(
                select(CallTask).where(CallTask.contact_id == c.id, CallTask.status == "open")
            ).first()
            if task:
                task.status, task.outcome = "done", outcome
                self._job(s, "crm_task_done", dedupe=f"crm_task_done:{task.id}", task_id=task.id)
            else:
                s.add(
                    CallTask(
                        contact_id=c.id,
                        reason="logged",
                        due_at=self.now(),
                        status="done",
                        outcome=outcome,
                        sequence_no=c.sequence_no,
                        created_at=self.now(),
                    )
                )
            if outcome == "no_answer":
                self._fire(s, c, Event.CALL_NO_ANSWER)
                self._answer_now(s, c.id)
            elif outcome == "connected":
                if self._fire(s, c, Event.CALL_CONNECTED) is State.HUMAN_HOLD:
                    self._cancel_unsent(s, c)
                    self._cancel_timers(s, c.id)
                    self._decision(s, c, "call", f"You talked to {c.email}. What happens next?")
            elif outcome == "stop":
                self._stop(s, c, Event.CALL_STOP, "stop by phone")
            elif outcome == "booked":
                self._booked(s, c, Event.CALL_BOOKED, starts_at)
            else:
                raise ValueError(f"unknown call outcome {outcome}")

    def _booked(
        self,
        s: Session,
        c: Contact,
        event: Event,
        starts_at: datetime | None,
        by: str = "",
        on_calendar: bool = False,
    ) -> None:
        self._fire(s, c, event)
        self._end_sequence(s, c)
        self._stop_colleagues(s, c, "a colleague booked a meeting")
        self._close_calls(s, c, "booked")
        if starts_at:
            c.open_decision = None
            how = f"by <@{by}>" if by and by != "auto" else "by ALF"
            details = f"For {format_slot(starts_at)}, {how}."
            n = self._round(s, c)  # over 1 when an earlier meeting was lost: a new event, the same deal
            once = self._round_key("booked", c.id, c.sequence_no, n)
            self._log(s, c, "📅", "Booked", once, details=details)
            if self.calendar is not None and not on_calendar:  # the invite first, then the deal
                self._job(
                    s,
                    "calendar_book",
                    dedupe=self._round_key("calendar_book", c.id, c.sequence_no, n),
                    contact_id=c.id,
                    starts_at=starts_at.isoformat(),
                    by=by,
                )
                return
            if self.calendar is None:
                self._record_booking(s, c, starts_at, None)
            self._job(
                s,
                "crm_deal",
                dedupe=self._round_key("crm_deal", c.id, c.sequence_no, n),
                contact_id=c.id,
                starts_at=starts_at.isoformat(),
                by=by,
            )
        else:
            c.open_decision = "booking_time"
            self._job(s, "booking_card", contact_id=c.id, starts_at=None, words="", note="Confirm the time")
            self._job(
                s,
                "booking_reminder",
                run_at=add_business_days(self.now(), 1, self.settings),
                contact_id=c.id,
            )

    def confirm_booking(self, contact_id: int, starts_at: datetime, by: str) -> str:
        """A person confirms the meeting time. "booked", "already_booked" (a second click, or a second
        person: still one deal and one meeting) or "suppressed"."""
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            if c.state is State.SUPPRESSED:
                self._alert(s, f"{c.email} is suppressed; no meeting was booked.")
                return "suppressed"
            if self.booking_of(contact_id, s) is not None:
                return "already_booked"
            self._booked(s, c, Event.MEETING_BOOKED, starts_at, by=by)
            return "booked"

    def booking_of(self, contact_id: int, s: Session | None = None) -> tuple[str, datetime] | None:
        """Who confirmed this sequence's meeting, and for when; None if nobody has yet."""

        def find(s: Session):
            c = s.get(Contact, contact_id)
            n = self._round(s, c)
            keys = [self._round_key(k, c.id, c.sequence_no, n) for k in ("crm_deal", "calendar_book")]
            job = s.scalars(select(Job).where(Job.dedupe_key.in_(keys)).order_by(Job.id)).first()
            if job is None:
                return None
            return job.payload.get("by", ""), datetime.fromisoformat(job.payload["starts_at"])

        if s is not None:
            return find(s)
        with self.sf() as own:
            return find(own)

    def _h_booking_reminder(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            done = self.booking_of(c.id, s) is not None
            if c.state is not State.BOOKED or done or c.open_decision != "booking_time":
                return
            self._job(s, "booking_card", contact_id=c.id, starts_at=None, words="", note="Confirm the time")
            self._job(
                s, "booking_reminder", run_at=add_business_days(self.now(), 1, self.settings), contact_id=c.id
            )

    def _close_calls(self, s: Session, c: Contact, outcome: str) -> None:
        """A booked meeting closes the open call task here and in HubSpot."""
        for t in s.scalars(select(CallTask).where(CallTask.contact_id == c.id, CallTask.status == "open")):
            t.status, t.outcome = "done", outcome
            self._job(s, "crm_task_done", dedupe=f"crm_task_done:{t.id}", task_id=t.id)

    def _h_crm_task_done(self, p: dict) -> None:
        with self.sf() as s:
            t = s.get(CallTask, p["task_id"])
            external = t.external_id
            making = s.scalar(
                select(exists().where(Job.dedupe_key == f"crm_call_task:{t.id}", Job.status != "done"))
            )
        if external is None and making:
            raise RuntimeError("the HubSpot call task is not made yet; retry")
        if external is not None:
            self.crm.complete_call_task(external)

    def _booked_by(self, by: str) -> str:
        """For the note the account executive reads: a name, never a Slack id."""
        if by in ("", "auto"):
            return "Booked by ALF from an email reply."
        name = next((b.name for b in self.company.bdrs if b.slack_id == by), "a teammate")
        return f"Booked by {name}."

    # ------------------------------------------------------------------ calendar booking

    def _plan_meeting(
        self, c: Contact, r: ReplyRead, ours: tuple[datetime, datetime] | None = None
    ) -> tuple[datetime | None, tuple | None]:
        """The time to book (clear, free, in working hours) or else two free times to offer. `ours` is the
        meeting being moved, which doesn't block its own new time."""
        now, minutes = self.now(), self.company.meeting_minutes
        proposed = r.chosen_time or r.suggested_time
        start, end = search_window(now, self.settings, proposed)
        try:
            busy = self.calendar.busy(start, end)
        except CalendarRefused as e:
            with self.sf.begin() as s:
                self._alert(
                    s,
                    f"The account executive's calendar can't be read ({e}). {c.email}'s reply offers two "
                    "usual times, unchecked; book the meeting by hand.",
                    dedupe=f"calendar_unreadable:{now.astimezone(PT).date()}",
                )
            return None, free_offer(now, None, self.settings, minutes)
        others = without(busy, ours)
        if bookable(proposed, now, self.settings, minutes) and is_free(others, proposed, minutes):
            return proposed, None
        return None, free_offer(now, busy, self.settings, minutes) or free_offer(
            now, None, self.settings, minutes
        )

    def _event_text(self, c: Contact, co: Company) -> tuple[str, str]:
        title = self.company.meeting_title.format(company=co.name, us=self.company.name)
        how = f" on {self.company.meeting_platform}" if self.company.meeting_platform else ""
        about = f"{self.company.name} and {co.name}: a {self.company.meeting_minutes}-minute chat{how}."
        return title, about

    def _calendar_failed(self, s: Session, c: Contact, why: str, replied: bool) -> None:
        """Nothing was booked. A person must arrange it; the prospect has not been told anything new."""
        sent = "Our reply was not sent." if not replied else ""
        self._alert(
            s,
            f"<@{self.settings.reply_owner_slack_id}> URGENT: the meeting with {c.email} could not be put on "
            f"the calendar ({why}). No invite, no deal. {sent}".strip(),
        )
        self._decision(
            s,
            c,
            "calendar_failed",
            f"The calendar refused the meeting with {c.email} ({why}). Book it by hand.",
        )

    def _h_book_and_send(self, p: dict) -> None:
        """Send and book: the invite first. Only once it exists does the reply go out and the deal follow."""
        now = self.now()
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            if m.status != "approved":
                return
            if c.state is not State.CONVERSING:
                m.status = "cancelled"
                self._alert(
                    s, f"The meeting reply to {c.email} was not sent: the contact moved on ({c.state.value})."
                )
                return
            blockers = send_blockers(s, c, m, self.settings, company=self.company, now=now)
            blockers += self._inbox_blockers(s, c, m, now)
            temporary = [b for b in blockers if b in TEMPORARY_BLOCKERS]
            permanent = [b for b in blockers if b not in TEMPORARY_BLOCKERS]
            if permanent:
                self._blocked(s, c, m, permanent)
                return
            if temporary:
                raise Reschedule(now + timedelta(minutes=15), ",".join(temporary))
            co = s.get(Company, c.company_id)
            n = self._round(s, c)
            key = self._round_key("booking", c.id, c.sequence_no, n)
            title, about = self._event_text(c, co)
            email, starts_at, seq = c.email, m.book_at, c.sequence_no
        try:
            booking = self.calendar.book(
                event_id(key), email, starts_at, self.company.meeting_minutes, title, about
            )
        except SlotTaken:
            with self.sf.begin() as s:
                c, m = self._locked_message(s, p["message_id"])
                m.status = "cancelled"
                self._alert(
                    s,
                    f"{format_slot(starts_at)} is no longer free for {c.email}. Nothing was sent; a new "
                    "reply offering two free times is being drafted.",
                )
                self._job(s, "reply_draft", contact_id=c.id, answers=m.answers_message_id, kind="answer")
            return
        except CalendarRefused as e:
            with self.sf.begin() as s:
                c, m = self._locked_message(s, p["message_id"])
                m.status = "cancelled"
                self._calendar_failed(s, c, str(e), replied=False)
            return
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            self._remember_event(s, c.id, seq, booking.event_id, n)
            self._booked(s, c, Event.MEETING_BOOKED, starts_at, by=p.get("by", ""), on_calendar=True)
            self._record_booking(s, c, starts_at, booking.event_id)
            m.status = "approved"  # the booking ends the sequence; this reply still goes, and only it
            self._job(s, "send", dedupe=f"send:book:{m.id}", contact_id=c.id, message_id=m.id, booked=True)

    def _remember_event(self, s: Session, cid: int, seq: int, external: str, n: int = 1) -> None:
        key = self._round_key("calendar", cid, seq, n)
        if not s.scalar(select(exists().where(ExternalRef.key == key))):
            s.add(ExternalRef(key=key, external_id=external, created_at=self.now()))

    def _h_calendar_book(self, p: dict) -> None:
        """A person booked it (a call, or the time picker): make the invite, then the deal. A person agreed
        this time with the prospect, so it is booked even over something else on the calendar."""
        now = self.now()
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
            paused = s.get(Flag, "sending_paused")
            if paused and paused.value == "true":
                raise Reschedule(now + timedelta(minutes=15), "sending_paused")
            co = s.get(Company, c.company_id)
            title, about = self._event_text(c, co)
            seq, n = c.sequence_no, self._round(s, c)
        starts_at = datetime.fromisoformat(p["starts_at"])
        key = self._round_key("booking", c.id, seq, n)
        try:
            booking = self.calendar.book(
                event_id(key),
                c.email,
                starts_at,
                self.company.meeting_minutes,
                title,
                about,
                check_free=False,
            )
        except CalendarRefused as e:
            with self.sf.begin() as s:
                self._calendar_failed(s, self._lock(s, c.id), str(e), replied=True)
            return
        with self.sf.begin() as s:
            self._remember_event(s, c.id, seq, booking.event_id, n)
            self._record_booking(s, self._lock(s, c.id), starts_at, booking.event_id)
            self._job(
                s,
                "crm_deal",
                dedupe=self._round_key("crm_deal", c.id, seq, n),
                contact_id=c.id,
                starts_at=starts_at.isoformat(),
                by=p.get("by", ""),
            )

    def call_queue(self, capacity: int, today: date, cards: bool = True) -> list[CallTask]:
        """Fills every caller slot, best first. Interested replies always get in, beyond capacity."""
        now = self.now()
        with self.sf.begin() as s:
            open_tasks = list(s.scalars(select(CallTask).where(CallTask.status == "open")))
            start_of_day = datetime.combine(today, time(8), PT).astimezone(UTC)
            for t in open_tasks:  # a call not made returns to the queue the next day
                if t.due_at < start_of_day:
                    t.due_at = start_of_day
            busy = {t.contact_id for t in open_tasks}
            candidates: list[tuple[int, float, Contact, str]] = []
            for c in s.scalars(
                select(Contact).where(
                    Contact.role == "main",
                    Contact.phone.is_not(None),
                    Contact.do_not_call.is_(False),
                    Contact.step >= 1,
                    Contact.state.not_in((State.BOOKED, State.STOPPED, State.SUPPRESSED)),
                )
            ):
                if c.id in busy:
                    continue
                reason = self._call_reason(s, c, now, today)
                if reason:
                    last = self._last_sent(s, c.id) or now
                    candidates.append((CALL_ORDER[reason], -last.timestamp(), c, reason))
            urgent = [t for t in open_tasks if t.reason in URGENT_CALLS]
            others = sorted((t for t in open_tasks if t.reason not in URGENT_CALLS), key=lambda t: t.due_at)
            room = max(capacity - len(others), 0)
            for _, _, c, reason in sorted(candidates, key=lambda x: (x[0], x[1]))[:room]:
                others.append(self._call_task(s, c, reason, start_of_day, card=cards))
            others.sort(key=lambda t: CALL_ORDER.get(t.reason, 9))
            chosen = urgent + others[:capacity]
            s.flush()
            return chosen

    def _last_sent(self, s: Session, cid: int) -> datetime | None:
        return s.scalar(
            select(func.max(Message.sent_at)).where(
                Message.contact_id == cid, Message.direction == "out", Message.answers_message_id.is_(None)
            )
        )

    def _call_reason(self, s: Session, c: Contact, now: datetime, today: date) -> str | None:
        calls = s.scalars(
            select(CallTask.created_at).where(
                CallTask.contact_id == c.id,
                CallTask.outcome == "no_answer",
                CallTask.sequence_no == c.sequence_no,
            )
        ).all()
        if len(calls) >= MAX_UNANSWERED_CALLS:
            return None
        if calls and add_business_days(max(calls), CALL_GAP_DAYS, self.settings) > now:
            return None
        last = self._last_sent(s, c.id)
        if last is None:
            return None
        if c.state is State.PAUSED and c.resume_at and c.resume_at.astimezone(PT).date() <= today:
            return "promised_date"
        if c.state is State.ENDED:
            return "no_answer" if add_business_days(last, 2, self.settings) <= now else None
        if add_business_days(last, 1, self.settings) > now:
            return None
        co = s.get(Company, c.company_id)
        fresh = s.scalar(
            select(
                exists().where(Trigger.company_id == co.id, Trigger.occurred_on >= today - timedelta(days=14))
            )
        )
        return "top_company" if co.tier == "top" or fresh else "follow_up"

    # ------------------------------------------------------------------ human decisions

    def decide(self, contact_id: int, choice: str, by: str) -> None:
        """Answers a decision card: interested, not_now, stop, unsubscribe, continue,
        sent / not_sent (an email we could not confirm), redraft / self (a rejected reply draft)."""
        if choice == "unsubscribe":
            with self.sf() as s:
                email = s.get(Contact, contact_id).email
            self.opt_out(email, "email", by)
            return
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            reason, c.open_decision = c.open_decision, None
            self._cancel_timers(s, c.id, kinds=("decision_reminder",))
            if choice == "stop":
                self._stop(s, c, Event.STOP, f"stopped by {by}")
            elif choice in ("sent", "not_sent"):
                self._resolve_unknown(s, c, choice == "sent")
            elif choice == "interested":
                if c.state is State.HUMAN_HOLD:
                    self._fire(s, c, Event.HUMAN_ENGAGE)
                last_in = s.scalar(
                    select(func.max(Message.id)).where(Message.contact_id == c.id, Message.direction == "in")
                )
                if last_in:
                    self._job(s, "reply_draft", contact_id=c.id, answers=last_in, kind="answer")
                self._job(
                    s,
                    "quiet",
                    run_at=add_business_days(self.now(), 2, self.settings),
                    contact_id=c.id,
                    anchor=last_in or 0,
                )
            elif choice == "not_now":
                self._fire(s, c, Event.REPLY_CHECK_BACK)
                resume_at = self.now() + timedelta(days=90)
                c.resume_at = resume_at
                self._job(
                    s,
                    "resume",
                    run_at=resume_at,
                    contact_id=c.id,
                    kind="sequence",
                    token=resume_at.isoformat(),
                )
            elif choice == "continue":
                self._continue(s, c)
            elif choice == "redraft" and reason in ("reply_rejected", "cc_blocked", "draft_failed"):
                if c.state is State.SENDING:  # a sequence email: same step, a new draft and a new approval
                    self._job(s, "draft", contact_id=c.id, step=c.step + 1, reapprove=True)
                elif c.state is State.READY:
                    self._job(s, "draft", contact_id=c.id, step=c.step + 1)
                elif not self._redraft_note(s, c):
                    last_in = s.scalar(
                        select(func.max(Message.id)).where(
                            Message.contact_id == c.id, Message.direction == "in"
                        )
                    )
                    self._job(s, "reply_draft", contact_id=c.id, answers=last_in, kind="answer")
            elif choice == "self":
                self._owner_handles(s, c)
            elif choice == "hand_back":
                self._continue(s, c)
            elif choice == "close":
                if c.state is State.CONVERSING:
                    self._cancel_unsent(s, c)
                    self._cancel_timers(s, c.id)
                    self._fire(s, c, Event.CONVERSATION_OVER, reason=f"closed by {by}")
            else:
                raise ValueError(f"unknown choice {choice}")

    def handle_myself(self, message_id: int, by: str) -> str:
        """ "I'll handle it" on a reply card: the suggested answer is dropped and a person owns the thread."""
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            if m.status != "draft":
                return f"already_{m.status}"
            m.status = "cancelled"
            s.add(Approval(message_id=m.id, decision="handling", decided_by=by, created_at=self.now()))
            self._cancel_timers(s, c.id, kinds=("decision_reminder",))
            self._owner_handles(s, c)
            return "handling"

    def _owner_handles(self, s: Session, c: Contact) -> None:
        """A person answers; nothing is drafted and we remind them until they hand it back or close it."""
        self._cancel_timers(s, c.id, kinds=("quiet", "over", "reply_draft"))
        c.open_decision = "owner_handling"
        self._job(
            s,
            "decision_reminder",
            run_at=add_business_days(self.now(), OWNER_REMINDER_DAYS, self.settings),
            contact_id=c.id,
            reason="owner_handling",
            text="You said you'd answer this one. Hand it back, or close it?",
            every=OWNER_REMINDER_DAYS,
        )

    def _continue(self, s: Session, c: Contact) -> None:
        if c.state is State.CONVERSING:  # carry on the conversation: the quiet timer is the next step
            anchor = s.scalar(select(func.max(Message.id)).where(Message.contact_id == c.id)) or 0
            self._job(
                s,
                "quiet",
                run_at=add_business_days(self.now(), 2, self.settings),
                contact_id=c.id,
                anchor=anchor,
            )
            return
        if c.state is not State.HUMAN_HOLD:
            return
        if self._fire(s, c, Event.HUMAN_CONTINUE) is State.READY:
            self._job(s, "draft", contact_id=c.id, step=c.step + 1)
        else:
            self._job(
                s, "follow_up", run_at=follow_up_at(self.now(), self.settings), contact_id=c.id, step=c.step
            )

    def _resolve_unknown(self, s: Session, c: Contact, was_sent: bool) -> None:
        m = s.scalars(
            select(Message)
            .where(Message.contact_id == c.id, Message.status == "needs_human")
            .with_for_update()
        ).first()
        if m is None:
            return
        if was_sent:
            m.status, m.sent_at = "sent", self.now()
            if m.answers_message_id is None:
                c.step = max(c.step, m.step or 0)
        else:
            m.status = "cancelled"  # a new draft, and a new approval, replace it
        if m.answers_message_id is None:
            self._continue(s, c)
        elif not was_sent and self._redraft_note(s, c, m):
            pass
        elif not was_sent:
            self._job(s, "reply_draft", contact_id=c.id, answers=m.answers_message_id, kind="answer")
        elif c.state is State.CONVERSING:
            self._job(
                s,
                "quiet",
                run_at=add_business_days(self.now(), 2, self.settings),
                contact_id=c.id,
                anchor=m.id,
            )

    def _h_decision_card(self, p: dict) -> None:
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
        self.chat.post_decision_card(c, p["reason"], p["text"])

    def _h_decision_reminder(self, p: dict) -> None:
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            if not c.open_decision or c.state in TERMINAL_STATES:
                return
            self._job(
                s, "decision_card", contact_id=c.id, reason=c.open_decision, text=p["text"] or "Reminder"
            )
            every = p.get("every", 1)
            self._job(
                s,
                "decision_reminder",
                run_at=add_business_days(self.now(), every, self.settings),
                contact_id=c.id,
                reason=c.open_decision,
                text=p["text"],
                every=every,
            )

    # ------------------------------------------------------------------ suppression and the kill switch

    def opt_out(self, value: str, scope: str, by: str) -> None:
        with self.sf.begin() as s:
            self._suppress(s, {value.strip().lower()}, scope, f"opt-out by {by}")

    def _suppress(self, s: Session, values: set[str], scope: str, reason: str) -> None:
        for v in values:
            s.execute(
                insert(Suppression)
                .values(value=v, scope=scope, reason=reason, created_at=self.now())
                .on_conflict_do_nothing(index_elements=["value"])
            )
        if scope == "domain":
            match = func.split_part(func.lower(Contact.email), "@", 2).in_(values)
        else:
            match = func.lower(Contact.email).in_(values)
        for cid in s.scalars(select(Contact.id).where(match).order_by(Contact.company_id, Contact.id)).all():
            c = self._lock(s, cid)
            self._fire(s, c, Event.REPLY_UNSUBSCRIBE, reason)
            self._end_sequence(s, c)
            self._unsubscribed(s, c)
            self._job(s, "crm_opt_out", dedupe=f"opt_out:{c.id}", contact_id=c.id)  # shown in HubSpot (038)

    def pause_all(self, by: str) -> None:
        with self.sf.begin() as s:
            s.merge(Flag(name="sending_paused", value="true"))
            for cid in s.scalars(select(Message.contact_id).where(Message.status == "queued").distinct()):
                self._job(s, "mail_pause", contact_id=cid)
            self._alert(s, f"Sending paused by {by}.")

    def resume_all(self, by: str) -> None:
        """Re-runs every blocker, spreads sends across the window, and re-asks for stale approvals."""
        now = self.now()
        with self.sf.begin() as s:
            s.merge(Flag(name="sending_paused", value="false"))
            jobs = list(
                s.scalars(
                    select(Job)
                    .where(Job.kind == "send", Job.status == "pending")
                    .order_by(Job.id)
                    .with_for_update()
                )
            )
            slot = next_send_slot(now, self.settings)
            spread = 0
            for job in jobs:
                m = s.get(Message, job.payload["message_id"])
                approved_at = s.scalar(
                    select(func.max(Approval.created_at)).where(
                        Approval.message_id == m.id, Approval.decision == "approved"
                    )
                )
                if (
                    m.status == "approved"
                    and approved_at
                    and add_business_days(approved_at, 1, self.settings) <= now
                ):
                    m.status, job.status = "draft", "cancelled"
                    self._job(s, "card_approval", message_id=m.id)
                    continue
                job.run_at = slot + timedelta(minutes=3 * spread)
                spread += 1
            # Mail recalled at the provider has no resume call yet: a person says whether it went out.
            for mid in s.scalars(select(Message.id).where(Message.status == "queued")).all():
                c, m = self._locked_message(s, mid)
                if m.status == "queued":
                    self._send_unknown(s, c, m, "recalled when sending was paused")
            self._alert(s, f"Sending resumed by {by}.")

    # ------------------------------------------------------------------ outside actions, one job each

    def _h_mail_pause(self, p: dict) -> None:
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
        self.mailer.pause_contact(c)

    def _h_crm_upsert(self, p: dict) -> None:
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
            co = s.get(Company, c.company_id)
        hubspot_id = self.crm.upsert_contact(c, co)
        with self.sf.begin() as s:
            s.get(Contact, c.id, with_for_update=True).hubspot_id = hubspot_id
        company_hs = self.crm.link_company(hubspot_id, co)  # the contact shows its company (016)
        with self.sf.begin() as s:
            s.get(Company, co.id, with_for_update=True).hubspot_id = company_hs
            deals = s.scalars(select(ExternalRef).where(ExternalRef.key.like(f"crm_deal:{c.id}:%"))).all()
            done = set(s.scalars(select(ExternalRef.key).where(ExternalRef.key.like("deal_company:%"))))
            unlinked = [(d.key, d.external_id) for d in deals if f"deal_company:{d.key}" not in done]
        for key, deal in unlinked:  # made while the company link was failing (relay 033)
            self.crm.link_deal_company(deal, company_hs)
            with self.sf.begin() as s:
                s.add(ExternalRef(key=f"deal_company:{key}", external_id=company_hs, created_at=self.now()))

    def _h_crm_opt_out(self, p: dict) -> None:
        """Their reply, a note and ALF's opt-out field on the HubSpot contact. Waits for a HubSpot record
        still being made; a contact that never had one has nothing to mark."""
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
            reply = s.scalar(
                select(Message)
                .where(Message.contact_id == c.id, Message.direction == "in")
                .order_by(Message.id.desc())
                .limit(1)
            )
            making = s.scalar(
                select(Job.id).where(
                    Job.kind == "crm_upsert",
                    Job.status.in_(("pending", "running")),
                    Job.payload["contact_id"].as_integer() == c.id,
                )
            )
        if not c.hubspot_id:
            if making:
                raise Reschedule(self.now() + timedelta(minutes=10), "waiting for the HubSpot record")
            return
        self.crm.mark_opted_out(c, reply, self.now())

    def _h_crm_log_email(self, p: dict) -> None:
        with self.sf() as s:
            c, m = s.get(Contact, p["contact_id"]), s.get(Message, p["message_id"])
        self.crm.log_email(c, m)

    def _open_call(self, s: Session, contact_id: int) -> CallTask | None:
        return s.scalars(
            select(CallTask).where(CallTask.contact_id == contact_id, CallTask.status == "open")
        ).first()

    def _reply_card_coming(self, s: Session, contact_id: int) -> bool:
        """A reply card is drafted or on its way; it shows the call task in its Slack thread."""
        drafting = select(Job.id).where(
            Job.kind == "reply_draft",
            Job.status.in_(("pending", "running")),
            Job.payload["contact_id"].as_integer() == contact_id,
        )
        drafted = select(Message.id).where(
            Message.contact_id == contact_id,
            Message.direction == "out",
            Message.answers_message_id.is_not(None),
            Message.status == "draft",
        )
        return bool(s.scalar(select(exists(drafting))) or s.scalar(select(exists(drafted))))

    def _h_call_card(self, p: dict) -> None:
        with self.sf() as s:
            c, t = s.get(Contact, p["contact_id"]), s.get(CallTask, p["task_id"])
            if t.reason == "interested_reply" and not p.get("alone") and self._reply_card_coming(s, c.id):
                return  # shown under the reply card instead of as its own post
        self.chat.post_call_card(c, t.brief)

    def _h_booking_card(self, p: dict) -> None:
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
        starts = datetime.fromisoformat(p["starts_at"]) if p["starts_at"] else None
        self.chat.post_booking_card(c, starts, p["words"])

    def _h_crm_call_task(self, p: dict) -> None:
        key = f"call_task:{p['task_id']}"
        with self.sf() as s:
            if s.scalar(select(exists().where(ExternalRef.key == key))):
                return
            c, t = s.get(Contact, p["contact_id"]), s.get(CallTask, p["task_id"])
            co = s.get(Company, c.company_id)
        external = self.crm.find_call_task(key) or self.crm.create_call_task(
            c, t.brief, t.due_at, key=key, reason=t.reason, company=co
        )
        with self.sf.begin() as s:
            s.add(ExternalRef(key=key, external_id=external, created_at=self.now()))
            s.get(CallTask, t.id).external_id = external

    def _h_crm_deal(self, p: dict) -> None:
        with self.sf() as s:
            c = s.get(Contact, p["contact_id"])
            key = f"crm_deal:{c.id}:{c.sequence_no}"
            made = s.scalar(select(exists().where(ExternalRef.key == key)))
            again = made and self._round(s, c) > 1
        if again:  # booked again after a lost meeting: the same deal, with its meeting at the new time
            self._h_crm_meeting({"contact_id": c.id, "sequence_no": c.sequence_no})
        if made:
            return
        with self.sf() as s:
            co = s.get(Company, c.company_id)
            starts_at = datetime.fromisoformat(p["starts_at"])
            trigger = self._latest_trigger(s, co.id)
            why = f"{trigger.kind}: {trigger.summary}" if trigger else ""
            deals_so_far = s.scalar(select(func.count()).where(ExternalRef.key.like("crm_deal:%")))
            credit = credit_for(co, self.company.bdrs, deals_so_far, why) if self.company.bdrs else None
            how = self._booked_by(p.get("by", ""))
            notes = call_prep_note(
                contact=c,
                company_row=co,
                starts_at=starts_at,
                how=how,
                trigger=why,
                platform=self.company.meeting_platform,
                people=self._people_at(s, co.id),
            )
        deal = self.crm.create_deal_and_meeting(c, co, starts_at, notes, key=key, credit=credit)
        with self.sf.begin() as s:
            s.add(ExternalRef(key=key, external_id=deal, created_at=self.now()))
            if co.hubspot_id:  # made with its company: never linked again
                s.add(
                    ExternalRef(key=f"deal_company:{key}", external_id=co.hubspot_id, created_at=self.now())
                )
            if credit is not None:
                s.get(Company, co.id, with_for_update=True).bdr = credit.bdr  # their account from now on
            # Live: the customer's HubSpot posts to its team channel when the deal is made. Never twice.
            if self.settings.mode == "proof" and self.settings.team_slack_channel_id:
                self._job(
                    s,
                    "team_post",
                    dedupe=f"team_post:{key}",
                    contact_id=c.id,
                    deal_id=deal,
                    bdr=credit.bdr if credit else "",
                )
        if not co.hubspot_id:  # the company link may have landed while the deal was being made
            with self.sf() as s:
                company_now = s.get(Company, co.id).hubspot_id
            if company_now:
                self.crm.link_deal_company(deal, company_now)
                with self.sf.begin() as s:
                    s.add(
                        ExternalRef(key=f"deal_company:{key}", external_id=company_now, created_at=self.now())
                    )

    def _h_team_post(self, p: dict) -> None:
        """One post per deal in the team channel, short layout: headline, BDR, AE, company, one button."""
        key = f"team_post:{p['deal_id']}"
        with self.sf() as s:
            if s.scalar(select(exists().where(ExternalRef.key == key))):
                return  # posted already; a retried job never posts twice
            c = s.get(Contact, p["contact_id"])
            co = s.get(Company, c.company_id)
            who = " ".join(x for x in (c.first_name, c.last_name) if x) or c.email
        profile = self.company
        ae = profile.account_executive_name or profile.account_executive
        url = f"https://app.hubspot.com/contacts/{profile.hubspot.portal_id}/record/0-3/{p['deal_id']}"
        headline = f"🔔 Meeting booked: {who}, {co.name}"
        blocks = team_post_blocks(headline, p["bdr"] or "none", ae, co.name, url)
        with self.sf.begin() as s:  # recorded first, so a crash after posting can never post it twice
            s.add(ExternalRef(key=key, external_id="posting", created_at=self.now()))
        try:
            self.chat.post_team(headline, blocks)
        except Exception:
            with self.sf.begin() as s:
                s.execute(delete(ExternalRef).where(ExternalRef.key == key))
            raise

    def _people_at(self, s: Session, company_id: int) -> list[tuple]:
        out = []
        for x in s.scalars(select(Contact).where(Contact.company_id == company_id).order_by(Contact.id)):
            said = next(
                (
                    strip_ours(new_text(m.body or ""), self.company)
                    for m in reversed(self._thread(s, x.id))
                    if m.direction == "in" and m.status == "received"
                ),
                "",
            )
            name = " ".join(y for y in (x.first_name, x.last_name) if y)
            out.append((name, x.title, x.email, x.state.value, " ".join(said.split())[:300]))
        return out

    # ------------------------------------------------------------------ rule 5

    def forgotten_contacts(self) -> list[int]:
        """Active contacts with no future job, no open approval and no open decision."""
        with self.sf() as s:
            active = s.scalars(
                select(Contact).where(
                    Contact.state.not_in(tuple(TERMINAL_STATES)), Contact.open_decision.is_(None)
                )
            ).all()
            out = []
            for c in active:
                has_job = s.scalar(
                    select(
                        exists().where(
                            Job.status.in_(("pending", "running")),
                            Job.kind.in_(ADVANCING_KINDS),
                            Job.payload["contact_id"].as_string() == str(c.id),
                        )
                    )
                )
                has_message = s.scalar(  # an open approval
                    select(exists().where(Message.contact_id == c.id, Message.status == "draft"))
                )
                if not (has_job or has_message):
                    out.append(c.id)
            return out

    def ensure_schedules(self, now: datetime | None = None) -> None:
        """Schedules the next nightly check at 02:00 Pacific, once, and the provider poll if it has one."""
        now = now or self.now()
        local = now.astimezone(PT)
        night = local.date() + timedelta(days=0 if local.time() < NIGHTLY_AT else 1)
        self._schedule_night(night)
        if self.calendar is not None:
            self.start_watch(now)
        if getattr(self.mailer, "polls", False):
            with self.sf() as s:
                running = s.scalar(
                    select(exists().where(Job.kind == "mail_poll", Job.status.in_(("pending", "running"))))
                )
            if not running:
                self._schedule_poll(now)

    def _schedule_night(self, night: date) -> None:
        with self.sf.begin() as s:
            run_at = datetime.combine(night, NIGHTLY_AT, PT).astimezone(UTC)
            self._job(s, "nightly_check", run_at=run_at, dedupe=f"nightly:{night}", night=night.isoformat())

    def _h_nightly_check(self, p: dict) -> None:
        self.check_forgotten()
        self._schedule_night(date.fromisoformat(p["night"]) + timedelta(days=1))

    def check_forgotten(self) -> None:
        missing = self.forgotten_contacts()
        if missing:
            with self.sf.begin() as s:
                self._alert(s, f"{len(missing)} active contacts have no next step: {missing}")
