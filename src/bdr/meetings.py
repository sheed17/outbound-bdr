"""Looking after a booked meeting until it is held: reminder, move, cancel, watch, outcome.

A mixin for `Workflow`, which owns the locks, jobs, drafts and send checks used here. Three things hold:
- One meeting row is one calendar event. A move keeps both; booking again after a loss makes a new round,
  still under the same HubSpot deal.
- The calendar changes first, then the email that says so. If the calendar can't confirm the change, the
  email waits and a person is told.
- Moving or cancelling follows the `booking` autonomy level: on `approve` nothing changes until a click."""

import logging
import re
from datetime import datetime, time, timedelta

from sqlalchemy import exists, or_, select, update
from sqlalchemy.orm import Session

from bdr.adapters.calendar import CalendarRefused, SlotTaken
from bdr.agents.llm import DraftFailed, ModelCapReached
from bdr.agents.reply_reader import ReplyRead
from bdr.agents.writer import format_slot
from bdr.autonomy import level_for, sure_enough_to_cancel
from bdr.booking import free_offer
from bdr.clock import (
    PT,
    add_business_days,
    add_working_hours,
    in_send_window,
    is_business_day,
    next_send_slot,
    offer_slots,
)
from bdr.jobs import Reschedule, ServiceDown
from bdr.models import Company, Contact, ExternalRef, Job, Meeting, Message
from bdr.rules import copy_problems, layout, new_text, strip_ours, with_footer
from bdr.states import Event, State

log = logging.getLogger(__name__)

WATCH_EVERY = timedelta(minutes=15)
REMINDER = "meeting-reminder@v1"
REMIND_AT, ASK_AT = time(10), time(17, 30)  # Pacific: the business day before, and the end of the day
REMIND_IF_AHEAD = timedelta(hours=24)
NOTE_KINDS = ("reschedule", "cancelled", "rebook")  # what the writer is asked for
CHANGE_JOBS = ("meeting_reply", "move_and_send", "cancel_and_send")
MEETING_TIMERS = ("meeting_reminder", "meeting_ask")
OUTCOMES = ("held", "no_show")
CRM_OUTCOMES = {"held": "COMPLETED", "no_show": "NO_SHOW", "booked": "SCHEDULED"}  # anything else: CANCELED

_CANCEL = re.compile(r"\bcancel(?:l?ed|l?ing)?\b|\bcall (?:it|this|the meeting) off\b", re.I)
_MOVE = re.compile(
    r"\bre-?schedul|\bsomething(?:'s| has)? c[ao]me up\b|\banother (?:time|day)\b|\bdifferent (?:time|day)\b"
    r"|\bcan(?:'|’)?t (?:make|do)\b|\bcannot make\b|\bwon(?:'|’)?t be able to\b|\binstead\b|\bconflict\b"
    r"|\b(?:move|push|bump|shift) (?:it|this|our|the|back)\b|\b(?:can|could) we do\b|\bhow about\b"
    r"|\bwhat about\b",
    re.I,
)
# A change to the meeting can hide in any of these. The rest keep their own handling.
_CHANGE_CATEGORIES = ("meeting", "question", "objection", "check_back", "soft_no")


def change_asked(read: ReplyRead, text: str, current: datetime) -> str | None:
    """ "move", "cancel" or None: what a reply from someone booked wants done with their meeting."""
    when = read.chosen_time or read.suggested_time
    new_time = when is not None and when != current
    asked = read.meeting_change
    if asked is None and _CANCEL.search(text) and not _MOVE.search(text):
        asked = "cancel"
    if asked is None and (_MOVE.search(text) or (new_time and read.category == "meeting")):
        asked = "move"
    if asked == "move" and read.category == "check_back" and not new_time:
        return None  # "can we push this to March?": a person picks the date
    return asked


def note_kind(m: Message) -> str | None:
    """Which meeting note this email is ("reschedule", "cancelled", "rebook"), or None."""
    kind = (m.idempotency_key or "").split(":")[0]
    return kind if kind in NOTE_KINDS else None


class MeetingCare:
    """The part of `Workflow` that runs once a meeting is booked."""

    def meeting_handlers(self) -> dict:
        return {
            "meeting_reminder": self._h_meeting_reminder,
            "meeting_reply": self._h_meeting_reply,
            "move_and_send": self._h_move_and_send,
            "cancel_and_send": self._h_cancel_and_send,
            "meeting_watch": self._h_meeting_watch,
            "meeting_ask": self._h_meeting_ask,
            "record_meeting": lambda p: self.record_meeting(p["contact_id"], p["outcome"], p["by"]),
            "crm_meeting": self._h_crm_meeting,
            "calendar_remove": self._h_calendar_remove,
        }

    # ------------------------------------------------------------------ the meeting row

    @staticmethod
    def _meeting(s: Session, c: Contact) -> Meeting | None:
        """This sequence's latest meeting, whatever became of it."""
        return s.scalars(
            select(Meeting)
            .where(Meeting.contact_id == c.id, Meeting.sequence_no == c.sequence_no)
            .order_by(Meeting.round.desc())
            .limit(1)
        ).first()

    def _round(self, s: Session, c: Contact) -> int:
        """The booking this is: 1, then one more each time a meeting was lost and is booked again."""
        mt = self._meeting(s, c)
        if mt is None:
            return 1
        lost = mt.status != "booked" and mt.meeting_outcome != "held"
        return mt.round + 1 if lost else mt.round

    @staticmethod
    def _round_key(kind: str, contact_id: int, sequence_no: int, round: int) -> str:
        return f"{kind}:{contact_id}:{sequence_no}" + (f":{round}" if round > 1 else "")

    def _record_booking(self, s: Session, c: Contact, starts_at: datetime, event_id: str | None) -> None:
        """The meeting is really booked: from here ALF looks after it."""
        before = self._meeting(s, c)
        n = self._round(s, c)
        if before is not None and before.round == n:
            return  # a second report of the same meeting
        mt = Meeting(
            contact_id=c.id,
            sequence_no=c.sequence_no,
            round=n,
            event_id=event_id,
            starts_at=starts_at,
            status="booked",
            created_at=self.now(),
        )
        s.add(mt)
        s.flush()
        self._time_meeting(s, c, mt)
        if before is not None and before.status == "declined" and before.event_id:
            self._job(s, "calendar_remove", contact_id=c.id, event_id=before.event_id)  # never two events

    def _time_meeting(self, s: Session, c: Contact, mt: Meeting) -> None:
        """Sets the reminder and the end-of-day question for the meeting's time, replacing any others."""
        self._drop_reminder(s, c)
        self._cancel_timers(s, c.id, kinds=("meeting_ask",))
        at = mt.starts_at.isoformat()
        ask = datetime.combine(mt.starts_at.astimezone(PT).date(), ASK_AT, PT)
        self._job(s, "meeting_ask", run_at=ask, contact_id=c.id, meeting_id=mt.id, starts_at=at)
        if remind := self._remind_at(mt.starts_at):
            self._job(s, "meeting_reminder", run_at=remind, contact_id=c.id, meeting_id=mt.id, starts_at=at)

    def _drop_reminder(self, s: Session, c: Contact) -> None:
        self._cancel_timers(s, c.id, kinds=("meeting_reminder",))
        s.execute(
            update(Message)
            .where(Message.contact_id == c.id, Message.template == REMINDER)
            .where(Message.status.in_(("draft", "approved")))
            .values(status="cancelled")
        )

    def _remind_at(self, starts_at: datetime) -> datetime | None:
        """10:00 PT the business day before. None under 24 hours ahead, or if that day's window is over."""
        now = self.now()
        if starts_at - now < REMIND_IF_AHEAD:
            return None
        day = starts_at.astimezone(PT).date() - timedelta(days=1)
        while not is_business_day(day, self.settings):
            day -= timedelta(days=1)
        at = max(datetime.combine(day, REMIND_AT, PT), now)
        late = at.astimezone(PT).date() > day or not in_send_window(at, self.settings)
        return None if late else at

    def _bdr_mention(self, s: Session, c: Contact) -> str:
        co = s.get(Company, c.company_id)
        who = next(
            (b.slack_id for b in self.company.bdrs if co.bdr in (b.name, b.value) and b.slack_id),
            self.settings.reply_owner_slack_id,
        )
        return f"<@{who}>"

    @property
    def _ae(self) -> str:
        return self.company.account_executive_name or self.company.account_executive or "our team"

    # ------------------------------------------------------------------ the reminder

    def _h_meeting_reminder(self, p: dict) -> None:
        now = self.now()
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            mt = s.get(Meeting, p["meeting_id"])
            if not self._still_on(c, mt, p["starts_at"]) or self._change_open(s, c.id):
                return
            text = self.company.meeting_reminder.format(
                first_name=c.first_name,
                when=format_slot(mt.starts_at),
                ae=self._ae,
                platform=self.company.meeting_platform or "a call",
            )
            body = with_footer(layout(text), self.company)
            if problems := copy_problems(body, company=self.company):
                raise RuntimeError(f"the meeting reminder breaks the copy rules: {problems}")
            m = Message(
                contact_id=c.id,
                direction="out",
                subject=self._thread_subject(s, c.id) or f"{self.company.name}: {format_slot(mt.starts_at)}",
                body=body,
                status="draft",
                template=REMINDER,
                idempotency_key=f"reminder:{mt.id}:{p['starts_at']}",
                expires_at=mt.starts_at - timedelta(hours=2),
                created_at=now,
            )
            s.add(m)
            s.flush()
            self._post_draft(s, c, m, nudge_at=now + timedelta(hours=2), kind="nudge_draft")

    def _still_on(self, c: Contact, mt: Meeting | None, starts_at: str) -> bool:
        return (
            c.state is State.BOOKED
            and mt is not None
            and mt.status == "booked"
            and mt.starts_at == datetime.fromisoformat(starts_at)
            and mt.starts_at > self.now()
        )

    @staticmethod
    def _change_open(s: Session, contact_id: int) -> bool:
        """They asked for a change and it is being drafted, waits for a click, or is being made."""
        job = select(Job.id).where(
            Job.kind.in_(CHANGE_JOBS),
            Job.status.in_(("pending", "running")),
            Job.payload["contact_id"].as_integer() == contact_id,
        )
        mail = select(Message.id).where(
            Message.contact_id == contact_id,
            or_(*(Message.idempotency_key.like(f"{k}:%") for k in NOTE_KINDS)),
            Message.status.in_(("draft", "approved", "sending")),
        )
        return bool(s.scalar(select(exists(job))) or s.scalar(select(exists(mail))))

    # ------------------------------------------------------------------ a reply from someone booked

    def _booked_reply(self, s: Session, c: Contact, m: Message, r: ReplyRead, cat: str) -> bool:
        """Starts the answer when they want to move or cancel. False leaves it to a person, as before."""
        mt = self._meeting(s, c)
        if self.calendar is None or mt is None or mt.event_id is None or r.whole_company:
            return False
        if c.state is not State.BOOKED or mt.status != "booked" or mt.starts_at <= self.now():
            return False
        if cat not in _CHANGE_CATEGORIES:
            return False
        change = change_asked(r, strip_ours(new_text(m.body or ""), self.company), mt.starts_at)
        if change is None:
            return False
        self._drop_reminder(s, c)
        wants = "cancel" if change == "cancel" else "move"
        self._alert(
            s,
            f"{self._bdr_mention(s, c)} {c.email} asked to {wants} the meeting with {self._ae} on "
            f"{format_slot(mt.starts_at)}. ALF is writing the answer; the calendar changes on approval.",
        )
        self._note_job(s, c, mt, "cancelled" if change == "cancel" else "reschedule", m.id)
        return True

    def _note_job(self, s: Session, c: Contact, mt: Meeting, kind: str, answers: int) -> None:
        """An answer is written at once. A rebooking note answers nobody, so it waits for working hours."""
        at = next_send_slot(self.now(), self.settings) if kind == "rebook" else None
        self._job(
            s, "meeting_reply", run_at=at, contact_id=c.id, meeting_id=mt.id, kind=kind, answers=answers
        )

    def _redraft_note(self, s: Session, c: Contact, m: Message | None = None) -> bool:
        """An expired, rejected or unsent meeting note is written again as what it was."""
        if m is None:
            m = s.scalars(
                select(Message)
                .where(Message.contact_id == c.id, Message.direction == "out")
                .order_by(Message.id.desc())
                .limit(1)
            ).first()
        if m is None or note_kind(m) is None:
            return False
        kind, meeting_id, answers = m.idempotency_key.split(":")
        self._note_job(s, c, s.get(Meeting, int(meeting_id)), kind, int(answers))
        return True

    def _plan_note(self, c: Contact, mt: Meeting, kind: str, r: ReplyRead) -> tuple:
        """The time to move to, or two free times to offer."""
        now, minutes = self.now(), self.company.meeting_minutes
        if self.calendar is None:
            return None, offer_slots(now, self.settings)
        if kind != "reschedule":
            r = ReplyRead(category="meeting", confidence=1.0)
        ours = (mt.starts_at, mt.starts_at + timedelta(minutes=minutes)) if mt.status == "booked" else None
        book_at, offer = self._plan_meeting(c, r, ours)
        if book_at is None and offer is None:
            offer = free_offer(now, None, self.settings, minutes)
        return book_at, offer

    def _h_meeting_reply(self, p: dict) -> None:
        """Drafts the answer to a move or a cancel, or the one note that offers new times after a loss."""
        cid, kind, answers = p["contact_id"], p["kind"], p["answers"]
        key = f"{kind}:{p['meeting_id']}:{answers}"
        with self.sf() as s:
            c, mt, src = s.get(Contact, cid), s.get(Meeting, p["meeting_id"]), s.get(Message, answers)
            wanted = State.BOOKED if mt.status == "booked" else State.CONVERSING
            live = s.scalar(
                select(exists().where(Message.idempotency_key == key, Message.status != "cancelled"))
            )
            stale = wanted is State.BOOKED and mt.starts_at <= self.now()
            if c.state is not wanted or live or stale or self._newer_reply(s, cid, answers):
                return
            said = [src.body or ""] if src.direction == "in" else []
            r = ReplyRead.model_validate(src.read) if src.read else None
        r = r or ReplyRead(category="meeting", confidence=1.0)
        book_at, offer = self._plan_note(c, mt, kind, r)
        if kind == "rebook":  # what they last asked was answered long ago
            r = ReplyRead(category="meeting", confidence=1.0, timezone=r.timezone)
        about = r.model_copy(update={"category": "meeting"})  # the writer's rules for naming times apply
        try:
            with self.sf() as s:
                context = self._reply_context(s, c, "")
            draft = self.writer.write_reply(
                c, said, about, self.company, kind, offer, booked=book_at, context=context
            )
        except DraftFailed as e:
            self._draft_failed(cid, wanted, e, "the answer about their meeting")
            return
        except ModelCapReached:
            self._cap_alert()
            raise
        body = with_footer(layout(draft.body), self.company)
        if problems := copy_problems(body, cold=False, company=self.company):
            raise RuntimeError(f"meeting note failed copy rules: {problems}")
        now = self.now()
        named = [book_at] if book_at else list(offer or ())
        expires = min([add_business_days(now, 1, self.settings), *(t - timedelta(hours=2) for t in named)])
        if wanted is State.BOOKED:  # no use once the meeting they wrote about has begun
            expires = min(expires, mt.starts_at)
        with self.sf.begin() as s:
            c = self._lock(s, cid)
            if c.state is not wanted or self._newer_reply(s, cid, answers):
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
                expires_at=max(expires, now + timedelta(minutes=30)),
                book_at=book_at,
                created_at=now,
            )
            s.add(m)
            s.flush()
            self._post_draft(s, c, m, nudge_at=now + timedelta(minutes=30), kind="nudge_reply")
            backup_at = add_working_hours(now, 2, self.settings)
            self._job(s, "backup_reply", run_at=backup_at, contact_id=cid, message_id=m.id, backup=True)

    def _note_goes_by_itself(self, s: Session, m: Message) -> bool:
        """`cancelled`: booking and reply on auto, and the reader is sure. `rebook`: reply on auto, since
        nothing of theirs is being interpreted."""
        if level_for(self.settings, "reply") != "auto":
            return False
        if note_kind(m) == "rebook":
            return True
        theirs = s.get(Message, m.answers_message_id)
        r = ReplyRead.model_validate(theirs.read) if theirs.read else None
        text = strip_ours(new_text(theirs.body or ""), self.company)
        return level_for(self.settings, "booking") == "auto" and sure_enough_to_cancel(r, text)

    def _approved_note(self, s: Session, c: Contact, m: Message, approval_id: int, by: str) -> bool:
        """After approval: the calendar first when the note says it changed. False: send it as usual."""
        kind, booked = note_kind(m), c.state is State.BOOKED
        if kind is None and m.template != REMINDER:
            return False
        if booked and kind == "cancelled":
            job, extra = "cancel_and_send", {"by": by}
        elif booked and kind == "reschedule" and m.book_at is not None:
            job, extra = "move_and_send", {"by": by}
        else:
            job, extra = "send", {"booked": True} if booked else {}
        self._job(s, job, dedupe=f"{job}:{approval_id}", contact_id=c.id, message_id=m.id, **extra)
        return True

    # ------------------------------------------------------------------ changing the calendar

    def _ready_to_change(self, message_id: int) -> tuple[Contact, Message, Meeting] | None:
        """The checks before a change: still booked, still ahead, and the email that tells them may go."""
        now = self.now()
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            if m.status != "approved":
                return None
            mt = self._meeting(s, c)
            on = c.state is State.BOOKED and mt is not None and mt.status == "booked"
            if not on or mt.starts_at <= now:
                m.status = "cancelled"
                self._alert(
                    s,
                    f"The meeting change for {c.email} was not made: the meeting is over or no longer on. "
                    "A person should look.",
                )
                return None
            temporary, permanent = self._blockers(s, c, m, now)
            if permanent:
                self._blocked(s, c, m, permanent)
                return None
            if temporary:
                raise Reschedule(now + timedelta(minutes=15), ",".join(temporary))
            return c, m, mt

    def _change_refused(self, message_id: int, what: str, why: str) -> None:
        with self.sf.begin() as s:
            c, m = self._locked_message(s, message_id)
            m.status = "cancelled"
            text = (
                f"The calendar could not {what} the meeting with {c.email} ({why}). Our reply was not sent."
            )
            self._alert(s, f"{self._bdr_mention(s, c)} URGENT: {text} Please do it by hand.")
            self._decision(s, c, "calendar_failed", text)

    def _h_move_and_send(self, p: dict) -> None:
        """Moves the same event, then sends the reply that says so."""
        if (ready := self._ready_to_change(p["message_id"])) is None:
            return
        c, m, mt = ready
        try:
            self.calendar.move(mt.event_id, m.book_at, self.company.meeting_minutes)
        except SlotTaken:
            with self.sf.begin() as s:
                c, m = self._locked_message(s, p["message_id"])
                m.status = "cancelled"
                self._alert(
                    s,
                    f"{format_slot(m.book_at)} is no longer free for {c.email}. The meeting stays where it "
                    "was and nothing was sent; a new answer is being drafted.",
                )
                self._redraft_note(s, c, m)
            return
        except CalendarRefused as e:
            self._change_refused(p["message_id"], "move", str(e))
            return
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            mt = s.get(Meeting, mt.id, with_for_update=True)
            self._moved(s, c, mt, m.book_at)
            if c.state is State.BOOKED and m.status == "approved":
                self._job(
                    s, "send", dedupe=f"send:move:{m.id}", contact_id=c.id, message_id=m.id, booked=True
                )

    def _moved(self, s: Session, c: Contact, mt: Meeting, starts_at: datetime) -> None:
        was, mt.starts_at = mt.starts_at, starts_at
        self._time_meeting(s, c, mt)
        self._job(s, "crm_meeting", contact_id=c.id, sequence_no=mt.sequence_no)
        details = f"From {format_slot(was)} to {format_slot(starts_at)}, with {self._ae}."
        self._log(s, c, "📅", "Moved the meeting with", f"moved:{mt.id}:{starts_at.isoformat()}", details)

    def _h_cancel_and_send(self, p: dict) -> None:
        """Takes the event off the calendar, tells our people, then sends the note offering new times."""
        if (ready := self._ready_to_change(p["message_id"])) is None:
            return
        _, _, mt = ready
        try:
            self.calendar.cancel(mt.event_id)
        except CalendarRefused as e:
            self._change_refused(p["message_id"], "cancel", str(e))
            return
        with self.sf.begin() as s:
            c, m = self._locked_message(s, p["message_id"])
            mt = s.get(Meeting, mt.id, with_for_update=True)
            still = m.status == "approved" and c.state is State.BOOKED
            self._lose(s, c, mt, "cancelled", "they cancelled the meeting", note=not still)
            self._alert(
                s,
                f"{self._bdr_mention(s, c)} {c.email} cancelled. {self._ae}'s meeting on "
                f"{format_slot(mt.starts_at)} is off the calendar. A note offering two new times is next.",
            )
            if still:
                m.status = "approved"  # losing the meeting cancels old drafts; this note still goes
                self._job(s, "send", dedupe=f"send:cancel:{m.id}", contact_id=c.id, message_id=m.id)

    def _h_calendar_remove(self, p: dict) -> None:
        """The event they declined, once a new one is booked."""
        try:
            self.calendar.cancel(p["event_id"])
        except CalendarRefused as e:
            with self.sf.begin() as s:
                email = s.get(Contact, p["contact_id"]).email
                self._alert(s, f"{email}'s old, declined meeting could not be taken off the calendar ({e}).")

    # ------------------------------------------------------------------ a lost meeting

    def _lose(self, s: Session, c: Contact, mt: Meeting, status: str, why: str, note: bool = True) -> None:
        """The meeting won't happen (or didn't): back to a conversation, with one note offering new times."""
        mt.status = status
        self._job(s, "crm_meeting", contact_id=c.id, sequence_no=mt.sequence_no)
        self._drop_reminder(s, c)
        self._cancel_timers(s, c.id, kinds=(*CHANGE_JOBS, "meeting_ask"))
        if c.state is not State.BOOKED:
            return  # they unsubscribed or were stopped: nothing more is written to them
        self._cancel_unsent(s, c)
        self._fire(s, c, Event.MEETING_LOST, reason=why)
        if c.open_decision == "owner_handling" or not note:
            return
        c.open_decision = None
        if anchor := self._thread_anchor(s, c.id):
            self._note_job(s, c, mt, "rebook", anchor)
        else:  # booked by phone before any email: there is no thread to answer in
            self._decision(
                s, c, "meeting_lost", f"{why}. There is no email thread, so a person calls {c.email}."
            )

    @staticmethod
    def _thread_anchor(s: Session, contact_id: int) -> int | None:
        """The email a rebooking note continues from: their last, or else our last."""
        mail = select(Message.id).where(Message.contact_id == contact_id)
        theirs = mail.where(Message.direction == "in").where(
            or_(Message.category.is_(None), Message.category != "auto_reply")
        )
        ours = mail.where(Message.direction == "out", Message.status == "sent")
        return s.scalar(theirs.order_by(Message.id.desc()).limit(1)) or s.scalar(
            ours.order_by(Message.id.desc()).limit(1)
        )

    def _unsubscribed(self, s: Session, c: Contact) -> None:
        """They never hear from ALF again; whether their meeting stands is a person's call."""
        mt = self._meeting(s, c)
        if mt is not None and mt.status == "booked" and mt.starts_at > self.now():
            self._alert(
                s,
                f"{self._bdr_mention(s, c)} {c.email} unsubscribed but has a meeting with {self._ae} on "
                f"{format_slot(mt.starts_at)}. ALF won't write to them again. Keep the meeting or cancel it?",
                dedupe=f"unsubscribed_meeting:{mt.id}",
            )

    # ------------------------------------------------------------------ the watch

    def schedule_watch(self, at: datetime) -> None:
        slot = at.replace(second=0, microsecond=0)
        with self.sf.begin() as s:
            self._job(s, "meeting_watch", run_at=slot, dedupe=f"meeting_watch:{slot.isoformat()}")

    def start_watch(self, now: datetime) -> None:
        with self.sf() as s:
            on = exists().where(Job.kind == "meeting_watch", Job.status.in_(("pending", "running")))
            if s.scalar(select(on)):
                return  # a restart never starts a second watch
        self.schedule_watch(now)

    def _h_meeting_watch(self, p: dict) -> None:
        """Every 15 minutes: did a guest decline, or did someone move or delete the event?"""
        if self.calendar is None:
            return
        now = self.now()
        self.schedule_watch(now + WATCH_EVERY)  # first, so a failing check never stops the watch
        with self.sf() as s:
            ids = list(
                s.scalars(
                    select(Meeting.id)
                    .join(Contact, Contact.id == Meeting.contact_id)
                    .where(Meeting.status == "booked", Meeting.event_id.is_not(None))
                    .where(Meeting.starts_at > now, Contact.state == State.BOOKED)
                    .order_by(Meeting.starts_at)
                )
            )
        for mid in ids:
            try:
                self._check_meeting(mid)
            except ServiceDown as e:
                log.warning("checking meeting %s failed: %s", mid, e)  # the next watch tries again

    def _check_meeting(self, meeting_id: int) -> None:
        with self.sf() as s:
            mt = s.get(Meeting, meeting_id)
        try:
            seen = self.calendar.status(mt.event_id)
        except CalendarRefused as e:
            with self.sf.begin() as s:
                c = s.get(Contact, mt.contact_id)
                self._alert(
                    s,
                    f"{c.email}'s meeting on {format_slot(mt.starts_at)} can't be checked on the calendar "
                    f"({e}). A person should look.",
                    dedupe=f"meeting_unreadable:{mt.id}:{self.now().astimezone(PT).date()}",
                )
            return
        with self.sf.begin() as s:
            c = self._lock(s, mt.contact_id)
            mt = s.get(Meeting, meeting_id, with_for_update=True)
            if mt.status != "booked" or c.state is not State.BOOKED:
                return
            self._heal_timers(s, c, mt)
            ping, when = self._bdr_mention(s, c), format_slot(mt.starts_at)
            if not seen.exists:
                self._alert(s, f"{ping} The meeting with {c.email} on {when} was deleted from the calendar.")
                self._lose(s, c, mt, "deleted", "the meeting was deleted from the calendar")
                return
            guest = seen.responses.get(c.email.lower())
            ae = seen.responses.get(self.company.account_executive.lower())
            declined = guest == "declined" and mt.guest_response != "declined"
            ae_declined = ae == "declined" and mt.ae_response != "declined"
            mt.guest_response, mt.ae_response = guest, ae
            if ae_declined:
                self._alert(
                    s, f"{ping} {self._ae} declined the meeting with {c.email} on {when}. Who takes it?"
                )
            if declined and not self._change_open(s, c.id):  # else their own words are being answered
                self._alert(s, f"{ping} {c.email} declined the meeting on {when}. A call now could save it.")
                self._lose(s, c, mt, "declined", "they declined the invite")
            elif seen.starts_at is not None and seen.starts_at != mt.starts_at:  # moved by hand
                self._moved(s, c, mt, seen.starts_at)

    def _heal_timers(self, s: Session, c: Contact, mt: Meeting) -> None:
        """A meeting booked before ALF looked after meetings gets its reminder and question now."""
        known = select(Job.id).where(
            Job.kind == "meeting_ask", Job.payload["meeting_id"].as_integer() == mt.id
        )
        if not s.scalar(select(exists(known))):
            self._time_meeting(s, c, mt)

    # ------------------------------------------------------------------ after the meeting

    def record_meeting(self, contact_id: int, outcome: str, by: str) -> str:
        """Was it held? "recorded", or why not: "no_meeting", "not_yet", "already_<what happened>"."""
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be held or no_show, not {outcome!r}")
        now = self.now()
        with self.sf.begin() as s:
            c = self._lock(s, contact_id)
            mt = self._meeting(s, c)
            if mt is None:
                return "no_meeting"
            if mt.status != "booked":
                return f"already_{mt.meeting_outcome or mt.status}"
            if mt.starts_at > now:
                return "not_yet"
            mt.meeting_outcome, mt.outcome_by, mt.outcome_at = outcome, by, now
            verb = "Meeting held with" if outcome == "held" else "No-show:"
            emoji = "✅" if outcome == "held" else "👻"
            self._log(s, c, emoji, verb, f"outcome:{mt.id}", details=f"Recorded by {self._person(by)}.")
            if outcome == "held":
                mt.status = "done"
                self._cancel_timers(s, c.id, kinds=("meeting_ask",))
                self._job(s, "crm_meeting", contact_id=c.id, sequence_no=mt.sequence_no)
                return "recorded"
            was_booked = c.state is State.BOOKED
            self._lose(s, c, mt, "done", "they missed the meeting")
            if was_booked:
                self._call_task(s, c, "no_show", now)
                can_call = c.phone and not c.do_not_call
                self._alert(
                    s,
                    f"{self._bdr_mention(s, c)} {c.email} missed the {format_slot(mt.starts_at)} meeting. "
                    + (f"Call {c.phone} now; " if can_call else "There is no number to call; ")
                    + "ALF is writing a note with two new times.",
                )
            return "recorded"

    def _person(self, by: str) -> str:
        return next((b.name for b in self.company.bdrs if b.slack_id == by), "a teammate")

    def _h_meeting_ask(self, p: dict) -> None:
        """The end of the day and nobody has said: one quiet line, no ping."""
        with self.sf.begin() as s:
            c = self._lock(s, p["contact_id"])
            mt = s.get(Meeting, p["meeting_id"])
            if mt.status != "booked" or mt.starts_at != datetime.fromisoformat(p["starts_at"]):
                return
            self._log(
                s,
                c,
                "❓",
                "Was today's meeting held?",
                f"ask:{mt.id}:{p['starts_at']}",
                details="Tell Claude it was held or a no-show. After a no-show ALF offers them new times.",
            )

    def _h_crm_meeting(self, p: dict) -> None:
        """Brings the deal's one HubSpot meeting up to date. Reads the row, so order never matters."""
        with self.sf() as s:
            mt = s.scalars(
                select(Meeting)
                .where(Meeting.contact_id == p["contact_id"], Meeting.sequence_no == p["sequence_no"])
                .order_by(Meeting.round.desc())
                .limit(1)
            ).one()
            key = f"crm_deal:{mt.contact_id}:{mt.sequence_no}"
            if not s.scalar(select(exists().where(ExternalRef.key == key))):
                making = exists().where(Job.dedupe_key == key, Job.status.in_(("pending", "running")))
                if s.scalar(select(making)):
                    raise Reschedule(self.now() + timedelta(minutes=5), "the HubSpot deal is not made yet")
                return  # there is no deal to update; a failed one has already been reported
        self.crm.update_meeting(
            key, mt.starts_at, CRM_OUTCOMES.get(mt.meeting_outcome or mt.status, "CANCELED")
        )
