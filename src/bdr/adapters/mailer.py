"""Sending email. The real provider arrives in Task 9; the fake records what it was asked to do."""

import itertools
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel


class InboundEmail(BaseModel):
    provider_id: str
    thread_ref: str | None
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
    email: str | None = None
    at: datetime | None = None
    inbound: InboundEmail | None = None


class MailRejected(Exception):
    """The provider clearly refused the email: nothing was sent, so it is safe to retry."""


class Mailer(Protocol):
    def send_first(self, contact, message) -> str: ...  # provider reference; NOT proof it was sent
    def send_in_thread(self, contact, message, thread_ref: str) -> str: ...
    def pause_contact(self, contact) -> None: ...  # recall anything still queued
    def fetch_events(self, since) -> list[MailEvent]: ...


class FakeMailer:
    def __init__(self):
        self.sends: list[dict] = []
        self.paused: list[str] = []
        self.events: list[MailEvent] = []
        self.fail_next: BaseException | None = None  # raised once, on the next send
        self.fail_after_accept: BaseException | None = None  # accepted, then raised (a crash)
        self._ids = itertools.count(1)

    def _send(self, contact, message, thread_ref):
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
            }
        )
        if self.fail_after_accept is not None:
            err, self.fail_after_accept = self.fail_after_accept, None
            raise err
        return ref

    def send_first(self, contact, message) -> str:
        return self._send(contact, message, None)

    def send_in_thread(self, contact, message, thread_ref: str) -> str:
        return self._send(contact, message, thread_ref)

    def pause_contact(self, contact) -> None:
        self.paused.append(contact.email)

    def fetch_events(self, since) -> list[MailEvent]:
        return [e for e in self.events if e.at is None or since is None or e.at >= since]
