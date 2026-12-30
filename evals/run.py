"""Scores the real reply reader on evals/replies.jsonl. This calls the model API; tests never do.

    uv run python evals/run.py

Each reply goes through the same clean-up and the same confidence floor as the workflow. Exits 1 if any
unsubscribe is missed or overall accuracy is under 90%.
"""

import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from bdr.agents.llm import Llm
from bdr.agents.reply_reader import ClaudeReplyReader
from bdr.agents.templates import load_templates
from bdr.company import load_company
from bdr.config import get_settings
from bdr.rules import new_text, strip_ours
from bdr.workflow import CONFIDENCE_FLOOR

TODAY = date(2026, 12, 29)
CASES = Path(__file__).with_name("replies.jsonl")


def effective(category: str, confidence: float) -> str:
    """What the workflow acts on: low confidence becomes unclear, except an unsubscribe."""
    return "unclear" if category != "unsubscribe" and confidence < CONFIDENCE_FLOOR else category


def main() -> int:
    settings = get_settings()
    profile = load_company(settings.company)
    llm = Llm(None, settings)  # no database: nothing is recorded
    reader = ClaudeReplyReader(
        llm, settings, load_templates(settings.company, include_unapproved=True), profile
    )
    cases = [json.loads(line) for line in CASES.read_text().splitlines() if line.strip()]

    def run(case):
        text = strip_ours(new_text(case["text"]), profile)
        r = reader.read(text, case["thread"], TODAY)
        return case, r, effective(r.category, r.confidence)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, cases))

    by_cat: dict[str, list[bool]] = defaultdict(list)
    misses = []
    for case, r, got in results:
        ok = got == case["expected"]
        by_cat[case["expected"]].append(ok)
        if not ok:
            misses.append((case, r, got))

    print(f"Reader: {settings.reader_model}   cases: {len(results)}   today: {TODAY}\n")
    print(f"{'category':<15}{'right':>7}{'total':>7}{'accuracy':>10}")
    for cat in sorted(by_cat):
        oks = by_cat[cat]
        print(f"{cat:<15}{sum(oks):>7}{len(oks):>7}{sum(oks) / len(oks):>10.0%}")
    right = sum(sum(v) for v in by_cat.values())
    overall = right / len(results)
    print(f"{'overall':<15}{right:>7}{len(results):>7}{overall:>10.0%}")
    print(f"\nModel cost for this run: ${llm.spent_without_db:.4f}")

    if misses:
        print("\nMisses:")
        for case, r, got in misses:
            note = f" ({case['note']})" if case["note"] else ""
            print(
                f"  #{case['id']}{note}: expected {case['expected']}, got {got} "
                f"(model said {r.category} at {r.confidence:.2f})\n      {case['text'][:100]!r}"
            )

    missed_unsub = [c for c, _, got in misses if c["expected"] == "unsubscribe"]
    if missed_unsub:
        print(f"\nFAIL: {len(missed_unsub)} unsubscribe(s) missed")
        return 1
    if overall < 0.9:
        print(f"\nFAIL: overall accuracy {overall:.0%} is under 90%")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
