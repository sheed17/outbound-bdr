"""Chat: approvals, reply cards, call cards, decisions and alerts.

Text from outside (emails, replies, web pages) goes into Slack as rich_text `text` elements: shown
exactly as written, line breaks kept, never parsed for mentions, links or formatting. Only our own
labels use mrkdwn."""

import re
from datetime import datetime
from typing import Protocol

from bdr.clock import PT
from bdr.company import load_company
from bdr.rules import body_without_footer, new_text, strip_ours

MAX_TEXT = 2900  # Slack allows 3000 characters per text block


class Chat(Protocol):
    def post_approval(
        self, message, contact, trigger, thread=(), company_name: str = "", call=None
    ) -> None: ...  # a reply's card carries its call task in the Slack thread under it
    def post_in_thread(self, channel: str, ts: str, text: str) -> None: ...
    def post_call_card(self, contact, brief: str) -> None: ...
    def post_call_first(self, contact, company_name, kind, their_words, owner, answers_at) -> None: ...
    def post_booking_card(self, contact, starts_at, their_words: str) -> None: ...
    def post_decision_card(
        self, contact, reason: str, text: str
    ) -> None: ...  # Interested, Not now, Stop, ...
    def post_alert(self, text: str) -> None: ...
    def post_ping(self, text: str) -> None: ...  # our own words only; mentions work
    def post_log(self, line: str, details: str = "") -> None: ...
    def post_team(self, text: str, blocks: list[dict]) -> None: ...
    def post_radar(self, text: str, items: list[dict] = ()) -> None: ...  # outside text already escaped
    def finish_card(self, channel: str, ts: str, text: str, blocks: list | None = None) -> None: ...
    def tell(self, user: str, text: str) -> None: ...


class FakeChat:
    def __init__(self):
        self.approvals: list[int] = []
        self.call_cards: list[tuple[str, str]] = []
        self.call_first: list[tuple[str, str, object]] = []  # email, who was pinged, when ALF answers
        self.booking_cards: list[tuple[str, object, str]] = []
        self.decision_cards: list[tuple[str, str, str]] = []
        self.alerts: list[str] = []
        self.pings: list[str] = []
        self.finished: list[tuple[str, str, str]] = []
        self.told: list[tuple[str, str]] = []
        self.in_thread: list[tuple[str, str, str]] = []
        self.calls_in_thread: list[int] = []
        self.logs: list[tuple[str, str]] = []
        self.team: list[tuple[str, list[dict]]] = []
        self.radar: list[str] = []
        self.radar_items: list[list[int]] = []

    def post_approval(self, message, contact, trigger, thread=(), company_name="", call=None) -> None:
        self.approvals.append(message.id)
        if call is not None:
            self.calls_in_thread.append(call.id)

    def post_in_thread(self, channel, ts, text) -> None:
        self.in_thread.append((channel, ts, text))

    def post_call_card(self, contact, brief) -> None:
        self.call_cards.append((contact.email, brief))

    def post_call_first(self, contact, company_name, kind, their_words, owner, answers_at) -> None:
        self.call_first.append((contact.email, owner, answers_at))

    def post_booking_card(self, contact, starts_at, their_words) -> None:
        self.booking_cards.append((contact.email, starts_at, their_words))

    def post_decision_card(self, contact, reason, text) -> None:
        self.decision_cards.append((contact.email, reason, text))

    def post_alert(self, text) -> None:
        self.alerts.append(text)

    def post_ping(self, text) -> None:
        self.pings.append(text)

    def post_log(self, line, details="") -> None:
        self.logs.append((line, details))

    def post_team(self, text, blocks) -> None:
        self.team.append((text, blocks))

    def post_radar(self, text, items=()) -> None:
        self.radar.append(text)
        self.radar_items.append([i["id"] for i in items])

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
    """Outside text, literally: a rich_text block keeps every line break and parses nothing."""
    literal = {"type": "text", "text": _cut(text) or " "}
    return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [literal]}]}


def email_text(message) -> str:
    """The email as the prospect sees it: the subject on its own line, then the body."""
    return f"Subject: {message.subject or ''}\n\n{message.body or ''}"


def _what(message) -> str:
    return f"Email {message.step}" if message.step else "Meeting reminder"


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
        return [note("*Why we contacted them:* no trigger; the opener uses their role.")]
    out = [note("*Why we contacted them*"), plain(trigger.summary)]
    if url := _safe_url(trigger.source_url):
        out.append(note(f"<{url}|Source>"))
    return out


def _why_line(trigger) -> dict:
    """One line under the name: the reason we wrote, and its source."""
    if trigger is None:
        return note("*Why:* no trigger; the opener uses their role.")
    source = f"  <{url}|Source>" if (url := _safe_url(trigger.source_url)) else ""
    return note(f"*Why:* {esc(_cut(trigger.summary, 300))}{source}")


def approval_blocks(message, contact, trigger, company_name: str = "") -> list[dict]:
    sender = getattr(contact, "sender", None)
    inbox = f" · from {esc(sender)}" if sender else ""
    return [
        md(f"*{_what(message)}* to {_who(contact, company_name)} ({esc(contact.email)}){inbox}"),
        _why_line(trigger),
        plain(email_text(message)),
        actions(
            button("Approve", "approve", message.id, "primary"),
            button("Edit", "edit", message.id),
            button("Reject", "reject", message.id, "danger"),
        ),
    ]


def when_text(starts_at: datetime) -> str:
    """ "Wed Feb 17, 10:00 AM PT": meeting times on cards are always shown in Pacific time."""
    return starts_at.astimezone(PT).strftime("%a %b %d, %-I:%M %p PT")


def team_post_blocks(headline: str, bdr: str, ae: str, company: str, deal_url: str) -> list[dict]:
    """The team channel's short layout (relay 019): headline, BDR, AE, company, one button. No email text."""
    fields = [("BDR", bdr), ("AE", ae), ("Company", company)]
    return [
        md(f"*{headline}*"),
        {"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{k}:* {v}"} for k, v in fields]},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open the deal"},
                    "action_id": "open_deal",
                    "url": deal_url,
                }
            ],
        },
    ]


def booking_blocks(contact, starts_at: datetime | None, their_words: str) -> list[dict]:
    """With a time: Confirm or Change time. Without one: only Set the time. Nothing is ever guessed."""
    head = f"*Meeting with* {_who(contact)} ({esc(contact.email)})"
    blocks = [md(head)]
    if their_words:
        blocks += [note("*What they wrote*"), plain(their_words)]
    if starts_at:
        stamp = int(starts_at.timestamp())
        blocks += [
            md(f"*Proposed time:* {when_text(starts_at)}"),
            actions(
                button("Confirm", "booking_confirm", f"{contact.id}|{stamp}", "primary"),
                button("Change time", "booking_time", contact.id),
            ),
        ]
    else:
        blocks += [
            md("*No time yet.* Nothing is booked in HubSpot until someone sets the meeting time."),
            actions(button("Set the time", "booking_time", contact.id, "primary")),
        ]
    return blocks


def _from_inbox(contact) -> list[dict]:
    sender = getattr(contact, "sender", None)
    return [note(f"Sends from *{esc(sender)}*")] if sender else []


def _their_words(text: str, company=None) -> str:
    """Only what they just wrote: quoted history and our own sign-off removed."""
    words = new_text(text or "")
    return (strip_ours(words, company) if company is not None else words) or (text or "").strip()


def _thread_text(thread, company=None) -> str:
    lines = []
    for x in thread:
        if x.direction == "out":
            lines.append(
                f"Us{f', email {x.step}' if x.step else ''}: {body_without_footer(x.body or '', company)}"
            )
        else:
            lines.append(f"Them: {_their_words(x.body, company)}")
    return "\n\n".join(lines)


KIND = {
    "meeting": "🟢 Wants to meet",
    "question": "🟡 Has a question",
    "objection": "🟡 Has a concern",
    "referral": "🔵 Pointed us to someone else",
    "check_back": "🔵 Asked us to check back later",
    "soft_no": "🟠 Not now",
    "firm_no": "🔴 Not interested",
    "wrong_person": "⚪ Not the right person",
    "out_of_office": "⚪ Out of office",
    "sensitive": "🔴 Needs care",
    "auto_reply": "⚪ Automatic reply",
    "unsubscribe": "🔴 Asked to stop",
    "unclear": "⚪ Not clear",
}


def _read_of(theirs) -> dict:
    return (getattr(theirs, "read", None) or {}) if theirs is not None else {}


def _kind_line(read: dict) -> str:
    kind = KIND.get(read.get("category") or "", "⚪ Replied")
    extra = read.get("time_constraints") if read.get("category") == "meeting" else None
    if read.get("category") == "check_back" and read.get("resume_on"):
        extra = f"from {read['resume_on']}"
    return f"{kind} · {esc(extra)}" if extra else kind


def _picker_value(contact, read: dict) -> str:
    """The contact, plus the time to prefill when we could work one out from what they said."""
    when = read.get("chosen_time") or read.get("suggested_time")
    if not when:
        return str(contact.id)
    try:
        stamp = int(datetime.fromisoformat(str(when)).timestamp())
    except ValueError:
        return str(contact.id)
    return f"{contact.id}|{stamp}"


def reply_blocks(message, contact, thread, company_name: str = "", company=None) -> list[dict]:
    """One card: who, what kind of reply, their new words, our suggested answer, buttons."""
    theirs = next((x for x in thread if x.id == message.answers_message_id), None)
    read = _read_of(theirs)
    name = esc(" ".join(x for x in (contact.first_name, contact.last_name) if x))
    role = ", ".join(esc(x) for x in (contact.title, company_name) if x)
    head = f"*{name}* · {role} ({esc(contact.email)})" if role else f"*{name}* ({esc(contact.email)})"
    book_at = getattr(message, "book_at", None)
    buttons = [
        button("Send and book" if book_at else "Send", "approve", message.id, "primary"),
        button("Edit", "edit", message.id),
    ]
    if book_at:  # free on the calendar: one click makes the invite, sends this, then makes the deal
        buttons.append(button("Change time", "booking_time", f"{contact.id}|{int(book_at.timestamp())}"))
    elif read.get("category") == "meeting":
        buttons.append(button("Set the time", "booking_time", _picker_value(contact, read)))
    buttons += [
        button("I'll handle it", "handle_myself", message.id),
        button("Stop", "stop_contact", contact.id, "danger"),
    ]
    free = (
        [md(f"📅 *Free on the calendar:* {when_text(book_at)}. Send and book makes the invite first.")]
        if book_at
        else []
    )
    return [
        md(head),
        md(_kind_line(read)),
        plain(f"\u201c{_their_words(theirs.body if theirs else '', company)}\u201d"),
        *free,
        note("*Suggested answer*"),
        plain(message.body or ""),
        actions(*buttons),
    ]


def reply_ping_blocks(message, contact, thread, owner: str, company_name: str = "", company=None) -> list:
    """The short version: who, what they said, and the one or two things worth a click here. The draft is
    in the thread, and everything else happens in Claude."""
    theirs = next((x for x in thread if x.id == message.answers_message_id), None)
    book_at = getattr(message, "book_at", None)
    ping = f"<@{owner}> " if owner else ""
    phone = f" · {esc(contact.phone)}" if contact.phone else ""
    return [
        md(f"{ping}{_kind_line(_read_of(theirs))}: {_who(contact, company_name)}{phone}"),
        plain(f"\u201c{_cut(_their_words(theirs.body if theirs else '', company), 400)}\u201d"),
        *([note(f"📅 {when_text(book_at)} is free. Sending books it.")] if book_at else []),
        actions(
            button("Send and book" if book_at else "Send my answer", "approve", message.id, "primary"),
            button("I'll take it", "handle_myself", message.id),
        ),
        note("My answer is in the thread. To change it, tell me in Claude."),
    ]


def reply_thread_blocks(message, contact, trigger, thread, owner: str, company=None) -> list[dict]:
    """Under the reply card: who owns it, the inbox, why we wrote, and every email so far."""
    earlier = [x for x in thread if x.id != message.answers_message_id]
    return [
        md(f"<@{owner}> you own this reply."),
        *_from_inbox(contact),
        *_trigger_blocks(trigger),
        note("*The emails so far*"),
        plain(_cut(_thread_text(earlier, company), 2500) or "Nothing earlier."),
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


def call_first_blocks(
    contact, company_name, kind, their_words, owner, answers_at, company=None
) -> list[dict]:
    """A reply worth a call before ALF writes back: who, the number, their words, and ALF's own deadline."""
    ping = f"<@{owner}> " if owner else ""
    return [
        md(f"📞 {ping}*Call now:* {_who(contact, company_name)} at *{esc(contact.phone or 'no number')}*"),
        md(KIND.get(kind, "⚪ Replied")),
        plain(f"\u201c{_their_words(their_words, company)}\u201d"),
        note(f"If nobody takes it, ALF answers by email at {when_text(answers_at)}."),
        actions(
            button("I've got it", "take_call", contact.id, "primary"),
            button("No answer", "call_no_answer", contact.id),
            button("Booked", "call_booked", contact.id),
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
        self.company = load_company(settings.company)

    def _post(self, text: str, blocks: list[dict] | None = None, thread_ts: str | None = None):
        extra = {"thread_ts": thread_ts} if thread_ts else {}
        return self.client.chat_postMessage(
            channel=self.channel, text=_cut(text, 300), blocks=blocks, **extra
        )

    def post_approval(self, message, contact, trigger, thread=(), company_name="", call=None) -> None:
        if message.answers_message_id is None:
            self._post(
                f"{_what(message)} for {contact.email} needs approval",
                approval_blocks(message, contact, trigger, company_name),
            )
            return
        owner = self.settings.reply_owner_slack_id
        if self.settings.slack_style == "pings":
            blocks = reply_ping_blocks(message, contact, thread, owner, company_name, self.company)
            sent = self._post(f"{contact.first_name} at {company_name} replied", blocks)
            self._post("My answer", [plain(message.body or "")], thread_ts=sent["ts"])
            return
        card = self._post(
            f"{contact.email} replied", reply_blocks(message, contact, thread, company_name, self.company)
        )
        ts = card["ts"]
        more = reply_thread_blocks(message, contact, trigger, thread, owner, self.company)
        self._post("The thread so far", more, thread_ts=ts)
        if call is not None:
            self._post(f"Call {contact.email}", call_blocks(contact, call.brief), thread_ts=ts)

    def post_in_thread(self, channel, ts, text) -> None:
        self.client.chat_postMessage(channel=channel, thread_ts=ts, text=_cut(text, 300), blocks=[md(text)])

    def post_call_card(self, contact, brief) -> None:
        self._post(f"Call {contact.email}", call_blocks(contact, brief))

    def post_call_first(self, contact, company_name, kind, their_words, owner, answers_at) -> None:
        blocks = call_first_blocks(contact, company_name, kind, their_words, owner, answers_at, self.company)
        self._post(f"Call {contact.email} now", blocks)

    def post_booking_card(self, contact, starts_at, their_words) -> None:
        self._post(f"Meeting with {contact.email}", booking_blocks(contact, starts_at, their_words))

    def post_decision_card(self, contact, reason, text) -> None:
        self._post(f"{contact.email} needs a person", decision_blocks(contact, reason, text))

    def post_alert(self, text) -> None:
        self._post(text, [plain(text)])

    def post_ping(self, text) -> None:
        self._post(text, [md(text)])

    def post_log(self, line, details="") -> None:
        """One line per event in ALF's channel; the details go in its thread."""
        sent = self._post(line, [plain(line)])
        if details:
            self._post(details, [plain(details)], thread_ts=sent["ts"])

    def post_team(self, text, blocks) -> None:
        self.client.chat_postMessage(
            channel=self.settings.team_slack_channel_id, text=_cut(text, 300), blocks=blocks
        )

    def post_radar(self, text, items=()) -> None:
        """One section per line, each item with its rating buttons (a Slack post holds 50 blocks), in
        RADAR_CHANNEL_ID or else ALF's channel."""
        from bdr.radar.ratings import item_blocks

        rated = {i["line"]: i["id"] for i in items}
        blocks = []
        for line in (x for x in text.splitlines() if x.strip()):
            blocks += item_blocks(rated[line], line) if line in rated else [md(line)]
        blocks = blocks[:50]
        channel = self.settings.radar_channel_id or self.channel
        self.client.chat_postMessage(channel=channel, text=_cut(text.splitlines()[0], 300), blocks=blocks)

    def finish_card(self, channel, ts, text, blocks=None) -> None:
        """Replaces the buttons with what happened, keeping the rest of the card when we have it."""
        kept = [b for b in (blocks or []) if b.get("type") != "actions"]
        self.client.chat_update(channel=channel, ts=ts, text=_cut(text, 300), blocks=[*kept, md(text)])

    def tell(self, user, text) -> None:
        self.client.chat_postEphemeral(channel=self.channel, user=user, text=text)
