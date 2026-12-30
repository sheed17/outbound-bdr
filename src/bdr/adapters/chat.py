"""Chat: approvals, call cards, decisions and alerts. Slack arrives in Task 7."""

from typing import Protocol


class Chat(Protocol):
    def post_approval(self, message, contact, trigger) -> None: ...
    def post_call_card(self, contact, brief: str) -> None: ...
    def post_booking_card(self, contact, starts_at, their_words: str) -> None: ...
    def post_decision_card(
        self, contact, reason: str, text: str
    ) -> None: ...  # Interested, Not now, Stop, ...
    def post_alert(self, text: str) -> None: ...


class FakeChat:
    def __init__(self):
        self.approvals: list[int] = []
        self.call_cards: list[tuple[str, str]] = []
        self.booking_cards: list[tuple[str, object, str]] = []
        self.decision_cards: list[tuple[str, str, str]] = []
        self.alerts: list[str] = []

    def post_approval(self, message, contact, trigger) -> None:
        self.approvals.append(message.id)

    def post_call_card(self, contact, brief) -> None:
        self.call_cards.append((contact.email, brief))

    def post_booking_card(self, contact, starts_at, their_words) -> None:
        self.booking_cards.append((contact.email, starts_at, their_words))

    def post_decision_card(self, contact, reason, text) -> None:
        self.decision_cards.append((contact.email, reason, text))

    def post_alert(self, text) -> None:
        self.alerts.append(text)
