"""Writes one reply for each kind of message a prospect sends, with the real writer, for a person to read.

    uv run python evals/reply_quality.py

Uses the model API (about $0.40). Nothing is saved or sent. Exits 1 if any reply can't be written in the rules.
"""

import sys
from datetime import UTC, date, datetime
from types import SimpleNamespace

from bdr.agents.llm import DraftFailed, Llm
from bdr.agents.reply_reader import ClaudeReplyReader, ReplyRead
from bdr.agents.templates import load_templates
from bdr.agents.writer import ClaudeWriter, ReplyContext
from bdr.company import load_company
from bdr.config import get_settings

FIRST = (
    "Hey Dana,\n\nHeard Northlake is moving to Howard St.\n\nWe bring cafe-quality coffee from local roasters into "
    "the office, ground fresh in 60 seconds. Would love to chat for 10 to 15 minutes to learn more about your "
    "current coffee offering.\n\nOpen to a quick chat?"
)
OFFER = (datetime(2027, 1, 6, 18, tzinfo=UTC), datetime(2027, 1, 7, 22, tzinfo=UTC))
BOOKED = datetime(2027, 1, 5, 18, tzinfo=UTC)
CASES = [  # (what they wrote, booked time, kind)
    ("Sounds interesting. Can we talk Tuesday at 10am?", BOOKED, "answer"),
    ("Could we do Friday at 6pm?", None, "answer"),
    ("Sure, happy to learn more.", None, "answer"),
    ("Tell me more?", None, "answer"),
    ("Does it need a water line? We're on the 14th floor and plumbing is a nightmare.", None, "answer"),
    ("How much is it per month?", None, "answer"),
    ("We already have a Jura and people love it. What makes this different?", None, "answer"),
    ("We're happy with our setup right now, thanks though.", None, "answer"),
    ("We're locked in with Aramark for now.", None, "answer"),
    ("Slammed with the move. Try me again in March.", None, "answer"),
    ("Marco runs the office, he's who you want. marco@northlake.test", None, "answer"),
    ("Can we just do this over email? No time for calls.", None, "answer"),
    ("Is this a bot?", None, "answer"),
    ("Do you do espresso and oat milk?", None, "answer"),
    ("Sure, happy to learn more.", None, "nudge"),
]


def main() -> int:
    settings = get_settings()
    profile = load_company(settings.company)
    llm, templates = Llm(None, settings), load_templates(settings.company)
    writer = ClaudeWriter(llm, settings, templates)
    reader = ClaudeReplyReader(llm, settings, templates, profile)
    dana = SimpleNamespace(id=None, first_name="Dana", last_name="Reyes", title="Office Manager")
    failed = 0
    for text, booked, kind in CASES:
        r: ReplyRead = reader.read(text, [FIRST], date(2026, 12, 30))
        ctx = ReplyContext(
            company="Northlake",
            title="Office Manager",
            why_we_wrote="Northlake is moving its San Francisco team into a new office on Howard St.",
            history=[f"Us: {FIRST}", f"Them: {text}"],
        )
        offer = OFFER if booked is None and r.category in ("meeting", "question", "objection") else None
        print(f"--- They wrote: {text}   [{kind}, read as {r.category}]")
        try:
            d = writer.write_reply(dana, [text], r, profile, kind, offer, booked=booked, context=ctx)
            print(f"{d.body}\n({len(d.body.split())} words)\n")
        except DraftFailed as e:
            failed += 1
            print(f"FAILED: {e.problems}\n")
    print(f"Model cost for this run: ${llm.spent_without_db:.4f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
