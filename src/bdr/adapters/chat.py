"""Chat: approvals, reply cards, call cards, decisions and alerts.

Text from outside (emails, replies, web pages) goes into Slack as plain_text, so it can never ping
anyone, format itself or hide a link. Only our own labels use mrkdwn."""

import re
from typing import Protocol

from bdr.rules import body_without_footer

MAX_TEXT = 2900  # Slack allows 3000 characters per text block


class Chat(Protocol):
    def post_approval(self, message, contact, trigger, thread=(), company_name: str = "") -> None: ...
    def post_call_card(self, contact, brief: str) -> None: ...
    def post_booking_card(self, contact, starts_at, their_words: str) -> None: ...
    def post_decision_card(
        self, contact, reason: str, text: str
    ) -> None: ...  # Interested, Not now, Stop, ...
    def post_alert(self, text: str) -> None: ...
    def finish_card(self, channel: str, ts: str, text: str, blocks: list | None = None) -> None: ...
    def tell(self, user: str, text: str) -> None: ...


class FakeChat:
    def __init__(self):
        self.approvals: list[int] = []
        self.call_cards: list[tuple[str, str]] = []
        self.booking_cards: list[tuple[str, object, str]] = []
        self.decision_cards: list[tuple[str, str, str]] = []
        self.alerts: list[str] = []
        self.finished: list[tuple[str, str, str]] = []
        self.told: list[tuple[str, str]] = []

    def post_approval(self, message, contact, trigger, thread=(), company_name="") -> None:
        self.approvals.append(message.id)

    def post_call_card(self, contact, brief) -> None:
        self.call_cards.append((contact.email, brief))

    def post_booking_card(self, contact, starts_at, their_words) -> None:
        self.booking_cards.append((contact.email, starts_at, their_words))

    def post_decision_card(self, contact, reason, text) -> None:
        self.decision_cards.append((contact.email, reason, text))

    def post_alert(self, text) -> None:
        self.alerts.append(text)

    def finish_card(self, channel, ts, text, blocks=None) -> None:
        self.finished.append((channel, ts, text))

    def tell(self, user, text) -> None:
        self.told.append((user, text))


# ------------------------------------------------------------------ blocks


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def esc(text: str) -> str:
    """For the few outside values inside mrkdwn (names, titles): no mentions, links or formatting."""
    return re.sub(r"[*_~`]", "", _entities(text))


def _entities(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def plain(text: str) -> dict:
    """Outside text: plain_text with Slack's control characters escaped, so it shows exactly as written."""
    body = _cut(_entities(text)) or " "
    return {"type": "section", "text": {"type": "plain_text", "text": body, "emoji": False}}


def md(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _cut(text)}}


def note(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": _cut(text)}]}


def button(label: str, action_id: str, value, style: str | None = None) -> dict:
    b = {
        "type": "button",
        "text": {"type": "plain_text", "text": label},
        "action_id": action_id,
        "value": str(value),
    }
    if style:
        b["style"] = style
    return b


def actions(*buttons: dict) -> dict:
    return {"type": "actions", "block_id": "actions", "elements": list(buttons)}


def _safe_url(url: str | None) -> str | None:
    if not url or not re.match(r"^https?://[^\s<>|]+$", url):
        return None
    return url


def _who(contact, company_name: str = "") -> str:
    name = " ".join(x for x in (contact.first_name, contact.last_name) if x)
    out = f"*{esc(name)}*"
    if contact.title:
        out += f", {esc(contact.title)}"
    if company_name:
        out += f" at {esc(company_name)}"
    return out


def _trigger_blocks(trigger) -> list[dict]:
    if trigger is None:
        return [note("*Why now:* no trigger; the opener uses their role.")]
    out = [note("*Why we contacted them*"), plain(trigger.summary)]
    if url := _safe_url(trigger.source_url):
        out.append(note(f"<{url}|Source>"))
    return out


def approval_blocks(message, contact, trigger, company_name: str = "") -> list[dict]:
    return [
        md(f"*Email {message.step} for* {_who(contact, company_name)} ({esc(contact.email)})"),
        *_trigger_blocks(trigger),
        note("*The full email*"),
        plain(f"Subject: {message.subject}\n\n{message.body}"),
        actions(
            button("Approve", "approve", message.id, "primary"),
            button("Edit", "edit", message.id),
            button("Reject", "reject", message.id, "danger"),
        ),
    ]


def _thread_text(thread) -> str:
    lines = []
    for x in thread:
        if x.direction == "out":
            lines.append(f"Us{f', email {x.step}' if x.step else ''}: {body_without_footer(x.body or '')}")
        else:
            lines.append(f"Them: {x.body or ''}")
    return "\n\n".join(lines)


def reply_blocks(message, contact, trigger, thread, owner: str, company_name: str = "") -> list[dict]:
    theirs = [x for x in thread if x.id == message.answers_message_id]
    earlier = [x for x in thread if x.id != message.answers_message_id]
    their_text = theirs[0].body if theirs else ""
    return [
        md(f"<@{owner}> {_who(contact, company_name)} ({esc(contact.email)}) replied. You own this reply."),
        note("*Their message*"),
        plain(their_text),
        note("*The thread so far*"),
        plain(_cut(_thread_text(earlier), 1500) or "Nothing earlier."),
        *_trigger_blocks(trigger),
        note("*Suggested answer*"),
        plain(f"Subject: {message.subject}\n\n{message.body}"),
        actions(
            button("Send", "approve", message.id, "primary"),
            button("Edit", "edit", message.id),
            button("I'll handle it", "handle_myself", message.id),
            button("Stop", "stop_contact", contact.id, "danger"),
        ),
    ]


def call_blocks(contact, brief: str) -> list[dict]:
    return [
        md(f"*Call* {_who(contact)} at {esc(contact.phone or 'no number')} ({esc(contact.email)})"),
        plain(brief or "No brief."),
        actions(
            button("No answer", "call_no_answer", contact.id),
            button("Booked", "call_booked", contact.id, "primary"),
            button("Stop", "call_stop", contact.id, "danger"),
        ),
    ]


def decision_blocks(contact, reason: str, text: str) -> list[dict]:
    blocks = [md(f"*Needs a person* ({esc(reason)}): {_who(contact)} ({esc(contact.email)})"), plain(text)]
    if reason == "owner_handling":
        blocks.append(
            actions(
                button("Hand back", "hand_back", contact.id, "primary"),
                button("Close", "close", contact.id),
            )
        )
    return blocks


class SlackChat:
    """Posts cards to one channel. A Slack error raises, so the job retries and the card is posted again."""

    def __init__(self, client, settings):
        self.client, self.settings = client, settings
        self.channel = settings.slack_channel_id

    def _post(self, text: str, blocks: list[dict] | None = None) -> None:
        self.client.chat_postMessage(channel=self.channel, text=_cut(text, 300), blocks=blocks)

    def post_approval(self, message, contact, trigger, thread=(), company_name="") -> None:
        if message.answers_message_id is not None:
            owner = self.settings.reply_owner_slack_id
            blocks = reply_blocks(message, contact, trigger, thread, owner, company_name)
            self._post(f"{contact.email} replied", blocks)
        else:
            self._post(
                f"Email {message.step} for {contact.email} needs approval",
                approval_blocks(message, contact, trigger, company_name),
            )

    def post_call_card(self, contact, brief) -> None:
        self._post(f"Call {contact.email}", call_blocks(contact, brief))

    def post_booking_card(self, contact, starts_at, their_words) -> None:
        when = starts_at.isoformat() if starts_at else "no time yet"
        self._post(
            f"Booking for {contact.email}",
            [md(f"*Booking* for {_who(contact)} ({esc(contact.email)}): {esc(when)}"), plain(their_words)],
        )

    def post_decision_card(self, contact, reason, text) -> None:
        self._post(f"{contact.email} needs a person", decision_blocks(contact, reason, text))

    def post_alert(self, text) -> None:
        self._post(text, [plain(text)])

    def finish_card(self, channel, ts, text, blocks=None) -> None:
        """Replaces the buttons with what happened, keeping the rest of the card when we have it."""
        kept = [b for b in (blocks or []) if b.get("type") != "actions"]
        self.client.chat_update(channel=channel, ts=ts, text=_cut(text, 300), blocks=[*kept, md(text)])

    def tell(self, user, text) -> None:
        self.client.chat_postEphemeral(channel=self.channel, user=user, text=text)
