"""What people change in ALF's drafts. Plain code finds repeated edits and shows the evidence. These are
suggestions for a person: nothing here changes a prompt, a template or a rule."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from bdr.models import Approval, Message

REPEATS = 3  # the same edit this many times is worth suggesting
LENGTH_WORDS = 5  # an average change smaller than this is noise
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_GREETING = re.compile(r"^\s*(hey|hi|hello|dear|good morning|good afternoon)\b[^\n]{0,40}?,", re.I)


@dataclass(frozen=True)
class Change:
    """One draft a person edited or rejected."""

    approval_id: int
    message_id: int
    contact_id: int | None
    decision: str  # "edited" | "rejected"
    what: str  # "first email" | "follow-up" | "reply"
    template: str | None
    by: str
    at: datetime
    before: str
    after: str | None  # None when rejected


@dataclass(frozen=True)
class Lesson:
    """A repeated pattern: `count` of `of` drafts, with the messages that show it."""

    kind: str
    text: str
    count: int
    of: int
    example: str = ""
    message_ids: list[int] = field(default_factory=list)


def edits_and_rejections(session: Session, since: datetime) -> list[Change]:
    """Every draft a person edited before approving, or rejected, since then. Oldest first."""
    rows = session.execute(
        select(Approval, Message)
        .join(Message, Message.id == Approval.message_id)
        .where(
            Approval.created_at >= since,
            or_(Approval.decision == "rejected", Approval.original_body.is_not(None)),
        )
        .order_by(Approval.id)
    ).all()
    out = []
    for a, m in rows:
        rejected = a.decision == "rejected"
        before, after = (m.body or "", None) if rejected else (a.original_body, m.body or "")
        if not rejected and _words(before) == _words(after):
            continue
        what = "reply" if m.answers_message_id else "first email" if m.step == 1 else "follow-up"
        decision = "rejected" if rejected else "edited"
        out.append(
            Change(
                a.id,
                m.id,
                m.contact_id,
                decision,
                what,
                m.template,
                a.decided_by,
                a.created_at,
                before,
                after,
            )
        )
    return out


def suggest_lessons(changes: list[Change], at_least: int = REPEATS) -> list[Lesson]:
    """Edits made `at_least` times, most repeated first. Each draft counts once per pattern."""
    edits = {c.message_id: c for c in changes if c.decision == "edited"}
    rejected = {c.message_id: c for c in changes if c.decision == "rejected"}
    found: dict[tuple[str, str], set[int]] = defaultdict(set)
    shown: dict[str, str] = {}
    for mid, c in edits.items():
        before, after = _sentences(c.before), _sentences(c.after)
        shown |= before | after
        for key in before.keys() - after.keys():
            found["sentence_removed", key].add(mid)
        for key in after.keys() - before.keys():
            found["sentence_added", key].add(mid)
        old, new = _greeting(c.before), _greeting(c.after)
        if old != new:
            found["greeting", f'from "{old}" to "{new}"'].add(mid)
    for mid, c in rejected.items():
        if c.template:
            found["template_rejected", c.template].add(mid)

    lessons = []
    for (kind, key), ids in found.items():
        if len(ids) < at_least:
            continue
        of = len(rejected if kind == "template_rejected" else edits)
        example, n = shown.get(key, key), f"{len(ids)} of {of}"
        text = {
            "sentence_removed": f'People keep removing "{example}" ({n} edits).',
            "sentence_added": f'People keep adding "{example}" ({n} edits).',
            "greeting": f"People keep changing the greeting {example} ({n} edits).",
            "template_rejected": f"Template {example} keeps being rejected ({n} rejections).",
        }[kind]
        lessons.append(Lesson(kind, text, len(ids), of, example, sorted(ids)))
    if length := _length_lesson(edits, at_least):
        lessons.append(length)
    return sorted(lessons, key=lambda x: (-x.count, x.kind, x.example))


def _length_lesson(edits: dict[int, Change], at_least: int) -> Lesson | None:
    if len(edits) < at_least:
        return None
    deltas = {mid: len(_words(c.after)) - len(_words(c.before)) for mid, c in edits.items()}
    average = sum(deltas.values()) / len(deltas)
    same_way = sorted(mid for mid, d in deltas.items() if d * average > 0)
    if abs(average) < LENGTH_WORDS or len(same_way) < at_least:
        return None
    way = "longer" if average > 0 else "shorter"
    text = (
        f"Edits make emails {abs(average):.0f} words {way} on average "
        f"({len(same_way)} of {len(edits)} edits went that way)."
    )
    return Lesson("length", text, len(same_way), len(edits), f"{average:+.0f} words", same_way)


def _words(text: str | None) -> list[str]:
    return (text or "").split()


def _greeting(text: str | None) -> str:
    m = _GREETING.match(text or "")
    return m.group(1).lower() if m else "none"


def _sentences(text: str | None) -> dict[str, str]:
    """The sentences after the greeting: compared without case or spacing, shown as written."""
    body = _GREETING.sub("", text or "", count=1)
    parts = (" ".join(p.split()) for p in _SENTENCE_END.split(body))
    return {p.lower(): p for p in parts if p}
