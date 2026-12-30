"""Drafts 10 sample first emails, in order, with the real writer and the approved templates.

    uv run python evals/samples.py

Each draft sees the openings of the 4 drafted before it, as the workflow does. Nothing is saved, sent
or recorded. The prospects are made up.
"""

from types import SimpleNamespace

from bdr.agents.llm import DraftFailed, Llm
from bdr.agents.templates import load_templates
from bdr.agents.writer import ClaudeWriter, uses_saw
from bdr.company import load_company
from bdr.config import get_settings
from bdr.rules import MAX_COLD_WORDS, _body_before_footer, copy_problems, with_footer
from bdr.workflow import RECENT_OPENINGS, Workflow


def p(id, first, title, company, city, kind=None, trigger=None, colleague_of=None):
    return dict(id=id, first=first, title=title, company=company, city=city, kind=kind, trigger=trigger,
                colleague_of=colleague_of)  # fmt: skip


SAMPLES = [
    p(101, "Dana", "Office Manager", "Northlake Analytics", "San Francisco", "lease_news",
      "Northlake Analytics signed a lease for 18,000 square feet at 340 Howard St. and moves in this March."),
    p(102, "Marcus", "Head of Operations", "Pinegrove Robotics", "Oakland", "hiring_surge",
      "Pinegrove Robotics raised a $40M Series B and plans to double its Oakland team next year."),
    p(103, "Aisha", "Workplace Experience Lead", "Harborline Health", "San Jose", "new_city",
      "Harborline Health is opening a second Bay Area office on North First Street in San Jose."),
    p(104, "Kevin", "Head of People", "Tessellate Labs", "Palo Alto"),
    p(105, "Sam", "Workplace Coordinator", "Northlake Analytics", "San Francisco", "lease_news",
      "Northlake Analytics signed a lease for 18,000 square feet at 340 Howard St. and moves in this March.",
      colleague_of=101),
    # five new ones
    p(106, "Priya", "Office and Facilities Manager", "Cobalt Ridge Software", "San Francisco",
      "return_to_office",
      "Cobalt Ridge Software now asks San Francisco staff to come in three days a week starting February 2."),
    p(107, "Lena", "VP of People", "Saltmarsh Bio", "South San Francisco", "new_leader",
      "Lena Brooks joined Saltmarsh Bio as VP of People in November."),
    p(108, "Tom", "Facilities Manager", "Ironleaf Logistics", "San Francisco", "lease_news",
      "Ironleaf Logistics expanded into a second floor at 1200 Harrison St., adding 22,000 square feet."),
    p(109, "Grace", "Director of Workplace", "Fogline Studios", "Emeryville"),
    p(110, "Omar", "Operations Manager", "Kestrel Payments", "Mountain View", "hiring_surge",
      "Kestrel Payments has 14 open on-site roles at its Mountain View office."),
]  # fmt: skip


def main() -> None:
    settings = get_settings()
    profile = load_company(settings.company)
    writer = ClaudeWriter(Llm(None, settings), settings, load_templates(settings.company))

    done: dict[int, object] = {}
    openings: list[str] = []  # oldest first
    full_example = None
    print(f"Writer: {settings.writer_model}   company: {profile.name}\n")
    for s in SAMPLES:
        contact = SimpleNamespace(id=s["id"], first_name=s["first"], last_name="", title=s["title"])
        company = SimpleNamespace(name=s["company"], city=s["city"])
        trigger = SimpleNamespace(summary=s["trigger"], kind=s["kind"]) if s["trigger"] else None
        colleague = done.get(s["colleague_of"])
        avoid_open = [Workflow.opening(colleague.body)] if colleague else []
        avoid_tpl = [colleague.template] if colleague else []
        recent = list(reversed(openings))[:RECENT_OPENINGS]  # newest first, as the workflow sends it
        try:
            d = writer.write_first(contact, company, trigger, profile, avoid_open, avoid_tpl, recent)
        except DraftFailed as e:
            print(f"#{s['id'] - 100:<2} {s['company']}: DRAFT FAILED, would go to a person: {e.problems}")
            continue
        done[s["id"]] = d
        line = Workflow.opening(d.body)
        openings.append(line)
        full = with_footer(d.body, profile)
        words = len(_body_before_footer(full).split())
        problems = copy_problems(full)
        print(f"#{s['id'] - 100:<2} {s['company']} ({s['kind'] or 'no trigger'}), {d.template}, "
              f"{len(line.split())} words in line, {words}/{MAX_COLD_WORDS} in email"
              f"{', COPY PROBLEMS ' + str(problems) if problems else ''}")  # fmt: skip
        print(f"    {line}")
        if full_example is None and trigger is not None and s["kind"] == "new_city":
            full_example = (d.subject, full)

    window = [sum(uses_saw(o) for o in openings[i : i + 5]) for i in range(max(1, len(openings) - 4))]
    print(f"\n'Saw' or 'Noticed' in each run of five: {window}")
    if full_example:
        print(f"\nOne full email:\n\nSubject: {full_example[0]}\n\n{full_example[1]}")


if __name__ == "__main__":
    main()
