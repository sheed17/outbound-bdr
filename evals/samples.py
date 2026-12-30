"""Prints every template for review, then drafts 5 sample first emails with the real writer.

    uv run python evals/samples.py

PREVIEW ONLY. To show unapproved wording, this marks every template approved in memory. Nothing is
saved, sent or recorded. The workflow only ever loads templates a person approved.
"""

from types import SimpleNamespace

from bdr.agents.llm import DraftFailed, Llm
from bdr.agents.templates import TemplateSet, load_templates
from bdr.agents.writer import ClaudeWriter
from bdr.company import load_company
from bdr.config import get_settings
from bdr.rules import MAX_COLD_WORDS, _body_before_footer, copy_problems, with_footer

SAMPLES = [  # made-up prospects
    dict(
        id=101,
        first="Dana",
        title="Office Manager",
        company="Northlake Analytics",
        city="San Francisco",
        trigger="Northlake Analytics signed a lease for 18,000 square feet at 340 Howard St. and moves in "
        "this March.",
    ),
    dict(
        id=102,
        first="Marcus",
        title="Head of Operations",
        company="Pinegrove Robotics",
        city="Oakland",
        trigger="Pinegrove Robotics raised a $40M Series B and plans to double its Oakland team next year.",
    ),
    dict(
        id=103,
        first="Aisha",
        title="Workplace Experience Lead",
        company="Harborline Health",
        city="San Jose",
        trigger="Harborline Health is opening a second Bay Area office on North First Street in San Jose.",
    ),
    dict(
        id=104,
        first="Kevin",
        title="Head of People",
        company="Tessellate Labs",
        city="Palo Alto",
        trigger=None,
    ),
    dict(
        id=105,
        first="Sam",
        title="Workplace Coordinator",
        company="Northlake Analytics",
        city="San Francisco",
        trigger="Northlake Analytics signed a lease for 18,000 square feet at 340 Howard St. and moves in "
        "this March.",
        colleague_of=101,
    ),
]


def main() -> None:
    settings = get_settings()
    profile = load_company(settings.company)
    all_templates = load_templates(settings.company, include_unapproved=True).templates

    print("=" * 78 + "\nTEMPLATES (none approved yet)\n" + "=" * 78)
    for t in sorted(all_templates, key=lambda t: (t.style != "john", t.phase, t.id)):
        status = "APPROVED" if t.approved else "not approved"
        print(f"\n--- {t.ref}  phase {t.phase}  {t.style}  hash {t.content_hash}  [{status}]")
        print(f"Subject: {t.subject}\n\n{t.body}")

    preview = TemplateSet(
        t.model_copy(update={"approved_by": "PREVIEW", "approved_hash": t.content_hash})
        for t in all_templates
    )
    writer = ClaudeWriter(Llm(None, settings), settings, preview)

    print("\n" + "=" * 78 + f"\nSAMPLE FIRST EMAILS (writer: {settings.writer_model})\n" + "=" * 78)
    done: dict[int, SimpleNamespace] = {}
    for s in SAMPLES:
        contact = SimpleNamespace(id=s["id"], first_name=s["first"], last_name="", title=s["title"])
        company = SimpleNamespace(name=s["company"], city=s["city"])
        trigger = SimpleNamespace(summary=s["trigger"]) if s["trigger"] else None
        colleague = done.get(s.get("colleague_of"))
        avoid_open = [colleague.body.split("\n\n")[1]] if colleague else []
        avoid_tpl = [colleague.template] if colleague else []
        print(
            f"\n--- {s['first']}, {s['title']} at {s['company']}"
            + (f" (colleague of #{s['colleague_of']})" if colleague else "")
        )
        print(f"Trigger fact: {s['trigger'] or '(none; role only)'}")
        try:
            d = writer.write_first(contact, company, trigger, profile, avoid_open, avoid_tpl)
        except DraftFailed as e:
            print(f"DRAFT FAILED, would go to a person: {e.problems}")
            continue
        done[s["id"]] = d
        full = with_footer(d.body, profile)
        words = len(_body_before_footer(full).split())
        print(
            f"Template: {d.template}   words: {words}/{MAX_COLD_WORDS}   copy problems: "
            f"{copy_problems(full) or 'none'}"
        )
        print(f"Facts used: {d.facts_used}")
        print(f"\nSubject: {d.subject}\n\n{full}")


if __name__ == "__main__":
    main()
