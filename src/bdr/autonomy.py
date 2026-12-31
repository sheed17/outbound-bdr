"""Autonomy levels, rule 1. Each action is `approve` (a person clicks first) or `auto` (ALF does it itself).

Auto runs only in the proof. In live mode every action starts on `approve` until John agrees in writing.
On either level, every send check still runs: ALLOWED_RECIPIENTS, the daily cap, opt-outs and the pause.
"""

import re
from datetime import datetime, timedelta

ACTIONS = ("first_email", "follow_up", "reply", "booking")
LEVELS = ("approve", "auto")

# Replies ALF may send by itself. Meetings wait for calendar booking (`booking`); objections, pricing,
# contracts, unhappy people and anything unclear always go to a BDR.
AUTO_REPLY_KINDS = {"question", "soft_no", "referral", "check_back"}
SURE = 0.9
ASKS_IF_AUTOMATED = re.compile(
    r"\b(?:bot|robot|automated|automation|chat ?gpt|a\.?i\.?|real (?:person|human)|a human|spam)\b", re.I
)
NEAR = timedelta(days=7)  # "Tuesday at 10am" means one day only this close
MONEY_OR_TERMS = re.compile(
    r"\$|\b(?:price|prices|pricing|cost|costs|costing|how much|fee|fees|budget|discount|contract|contracts"
    r"|terms|invoice|quote|lease|rent|pay|payment|billing)\b",
    re.I,
)


def parse_levels(text: str) -> dict[str, str]:
    """ "first_email=auto,follow_up=auto" -> {"first_email": "auto", ...}. Unlisted actions are `approve`."""
    levels = dict.fromkeys(ACTIONS, "approve")
    for part in (p.strip() for p in (text or "").split(",")):
        if not part:
            continue
        action, _, level = (x.strip().lower() for x in part.partition("="))
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r} in AUTONOMY; use {', '.join(ACTIONS)}")
        if level not in LEVELS:
            raise ValueError(f"AUTONOMY level for {action} must be approve or auto, not {level!r}")
        levels[action] = level
    return levels


def level_for(settings, action: str) -> str:
    if settings.mode != "proof":
        return "approve"  # belt and braces: settings already refuse auto in live mode
    return parse_levels(settings.autonomy)[action]


def action_for(message) -> str:
    if message.step is None and message.answers_message_id is None:
        return "follow_up"  # the meeting reminder: approved fixed wording, nobody asked for it
    if getattr(message, "book_at", None) is not None:
        return "booking"
    if message.answers_message_id is not None:
        return "reply"
    return "first_email" if (message.step or 1) == 1 else "follow_up"


def sure_enough_to_send(read, their_text: str) -> bool:
    """A reply goes by itself only for a safe kind, read with high confidence, with no money or terms, and
    never when they ask if they are talking to a machine: a person decides how that is answered."""
    if read is None or read.category not in AUTO_REPLY_KINDS or read.confidence < SURE:
        return False
    asked = " ".join([their_text or "", *read.open_questions])
    return not MONEY_OR_TERMS.search(asked) and not ASKS_IF_AUTOMATED.search(asked)


def sure_enough_to_cancel(read, their_text: str) -> bool:
    """A meeting comes off the calendar by itself only when the reader itself is sure they asked for that."""
    if read is None or read.meeting_change != "cancel" or read.confidence < SURE:
        return False
    return not MONEY_OR_TERMS.search(" ".join([their_text or "", *read.open_questions]))


def sure_enough_to_book(read, their_text: str, book_at: datetime, now: datetime) -> bool:
    """A meeting books itself only when they clearly asked to meet, at a time they made clear, with no money
    or terms in it. Clear means an exact date and time, or a weekday and time within the next 7 days."""
    if read is None or read.category != "meeting" or read.confidence < SURE:
        return False
    if read.chosen_time != book_at and not (read.suggested_time == book_at and book_at <= now + NEAR):
        return False
    return not MONEY_OR_TERMS.search(" ".join([their_text or "", *read.open_questions]))
