"""Sending email: the interface and a fake that records what it was asked to do.
The real one is `bdr.adapters.gmail.GmailMailer`; another company's sender plugs in the same way."""

import itertools
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel


class InboundEmail(BaseModel):
    provider_id: str
    thread_ref: str | None
    rfc822_id: str | None = None  # its Message-ID header, so our answer can say what it replies to
    from_email: str
    to: list[str]
    cc: list[str]
    new_text: str
    raw: str
    has_attachments: bool = False
    is_auto: bool = False


class MailEvent(BaseModel):
    kind: Literal["sent", "reply", "bounce", "unsubscribe"]
    provider_id: str | None = None  # the reference our send call returned
    thread_ref: str | None = None
    rfc822_id: str | None = None  # the sent email's real Message-ID header
    email: str | None = None
    at: datetime | None = None
    inbound: InboundEmail | None = None


class MailRejected(Exception):
    """The provider clearly refused the email: nothing was sent, so it is safe to retry."""


class Mailer(Protocol):
    def send_first(self, contact, message) -> str: ...  # provider reference; NOT proof it was sent
    def send_in_thread(self, contact, message, thread_ref: str, references: list[str] = ()) -> str: ...
    def pause_contact(self, contact) -> None: ...  # recall anything still queued
    def fetch_events(self, since) -> list[MailEvent]: ...
    def check_sent(self, contact, message) -> MailEvent | None: ...  # did this queued email go out?
    # After an unclear send: look in the Sent folder. A "sent" event if it is there, None if not or unsure.
    def find_sent(self, contact, message) -> MailEvent | None: ...
    def trial_ends_on(self): ...  # a date, or None when there is no trial


class FakeMailer:
    def __init__(self):
        self.sends: list[dict] = []
        self.paused: list[str] = []
        self.events: list[MailEvent] = []
        self.fail_next: BaseException | None = None  # raised once, on the next send
        self.fail_after_accept: BaseException | None = None  # accepted, then raised (a crash)
        self._ids = itertools.count(1)
        self.polls = False  # the real provider is polled; the fake is driven by tests
        self.trial_end = None
        self.sent_on_check: dict[str, MailEvent] = {}  # provider_id -> what check_sent reports
        self.in_sent_folder: dict[int, MailEvent] = {}  # message id -> what find_sent reports
        self.inbox_problems: dict[str, str] = {}  # inbox -> why it can't send or be read right now

    def _send(self, contact, message, thread_ref, references=()):
        if self.fail_next is not None:
            err, self.fail_next = self.fail_next, None
            raise err
        ref = f"fake-{next(self._ids)}"
        self.sends.append(
            {
                "ref": ref,
                "to": contact.email,
                "cc": list(message.cc or []),
                "message_id": message.id,
                "subject": message.subject,
                "body": message.body,
                "thread_ref": thread_ref,
                "references": list(references),
                "sender": message.sender,
                "rfc822_id": message.rfc822_id,
            }
        )
        if self.fail_after_accept is not None:
            err, self.fail_after_accept = self.fail_after_accept, None
            raise err
        return ref

    def send_first(self, contact, message) -> str:
        return self._send(contact, message, None)

    def send_in_thread(self, contact, message, thread_ref: str, references=()) -> str:
        return self._send(contact, message, thread_ref, references)

    def pause_contact(self, contact) -> None:
        self.paused.append(contact.email)

    def fetch_events(self, since) -> list[MailEvent]:
        return [e for e in self.events if e.at is None or since is None or e.at >= since]

    def check_sent(self, contact, message) -> MailEvent | None:
        return self.sent_on_check.get(message.provider_id)

    def find_sent(self, contact, message) -> MailEvent | None:
        return self.in_sent_folder.get(message.id)

    def trial_ends_on(self):
        return self.trial_end
