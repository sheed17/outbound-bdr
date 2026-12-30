"""Drafts answers to people who want to meet, with the real writer. This calls the model API; tests never do.

    uv run python evals/meeting_replies.py

The writer's code rules already reject a draft that asks for a phone number, treats the time as settled,
names a time without a time zone, or leaves out how the meeting happens. This prints each draft for a
person to read and exits 1 if any case could not be drafted within the rules.
"""

import sys
from types import SimpleNamespace

from bdr.agents.llm import DraftFailed, Llm
from bdr.agents.reply_reader import ReplyRead
from bdr.agents.templates import load_templates
from bdr.agents.writer import ClaudeWriter
from bdr.company import load_company
from bdr.config import get_settings

CASES = [
    (
        "Sounds interesting. Can we talk Tuesday at 10am?",
        ReplyRead(category="meeting", confidence=0.95, time_constraints="Tuesday at 10am"),
    ),
    (
        "Happy to chat. Could we do Monday at 3pm Eastern?",
        ReplyRead(
            category="meeting", confidence=0.95, time_constraints="Monday at 3pm", timezone="America/New_York"
        ),
    ),
    (
        "Sure, let's find a time next week.",
        ReplyRead(category="meeting", confidence=0.9, time_constraints="next week"),
    ),
    ("Yes. Call me on my cell whenever works.", ReplyRead(category="meeting", confidence=0.9)),
]


def main() -> int:
    settings = get_settings()
    profile = load_company(settings.company)
    llm = Llm(None, settings)  # no database: nothing is recorded
    writer = ClaudeWriter(llm, settings, load_templates(settings.company, include_unapproved=True))
    dana = SimpleNamespace(id=None, first_name="Dana", last_name="Reyes", title="Office Manager")
    failed = 0
    for text, read in CASES:
        print(f"--- They wrote: {text}")
        try:
            print(writer.write_reply(dana, [text], read, profile, "answer", None).body, "\n")
        except DraftFailed as e:
            failed += 1
            print(f"FAILED: {e.problems}\n")
    print(f"Model cost for this run: ${llm.spent_without_db:.4f}")
    print("FAIL" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
