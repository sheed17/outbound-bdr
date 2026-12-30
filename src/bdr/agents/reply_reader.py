"""The reply reader classifies inbound email as structured data. The Claude reader arrives in Task 6."""

from datetime import date, datetime
from typing import Literal, Protocol

from pydantic import BaseModel

from bdr.jobs import ServiceDown

Category = Literal[
    "meeting",
    "question",
    "objection",
    "referral",
    "out_of_office",
    "check_back",
    "soft_no",
    "firm_no",
    "wrong_person",
    "unsubscribe",
    "sensitive",
    "auto_reply",
    "unclear",
]


class ReplyRead(BaseModel):
    category: Category
    confidence: float
    open_questions: list[str] = []
    time_constraints: str | None = None
    timezone: str | None = None
    guests: list[str] = []
    resume_on: date | None = None
    chosen_time: datetime | None = None  # exact times only
    referred_name: str | None = None
    referred_email: str | None = None
    whole_company: bool = False  # "don't contact anyone here"


class Reader(Protocol):
    def read(self, body: str, thread: list[str], today: date) -> ReplyRead: ...


class FakeReader:
    """Answers from a queue of reads set up by the test. `down` simulates the model being unavailable."""

    def __init__(self):
        self.queue: list[ReplyRead] = []
        self.down = False
        self.calls: list[str] = []

    def read(self, body, thread, today) -> ReplyRead:
        if self.down:
            raise ServiceDown("reader unavailable")
        self.calls.append(body)
        if not self.queue:
            return ReplyRead(category="unclear", confidence=0.0)
        return self.queue.pop(0)
