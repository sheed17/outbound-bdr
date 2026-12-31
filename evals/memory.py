"""Scores the real memory extractor on evals/memory.jsonl. This calls the model API; tests never do.

    uv run python evals/memory.py

Each case goes through the same checks as the worker. Exits 1 if under 90% of the expected facts are found,
or if a message with nothing to remember gives anything. Extra facts elsewhere are printed to be read.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from bdr.agents.llm import Llm
from bdr.config import get_settings
from bdr.memory.extract import ClaudeExtractor, Source, check

TODAY = date(2027, 1, 12)
CASES = Path(__file__).with_name("memory.jsonl")


def main() -> int:
    settings = get_settings()
    llm = Llm(None, settings)  # no database: nothing is recorded
    extractor = ClaudeExtractor(llm, settings)
    cases = [json.loads(line) for line in CASES.read_text().splitlines() if line.strip()]

    def run(case):
        source = Source(
            source_type=case["source"],
            source_id=case["id"],
            text=case["text"],
            company_id=1,
            company_name="Northlake",
            said_by="dana@northlake.test",
            said_on=TODAY,
            contact_id=1,
            contact_name="Dana Lee",
        )
        return case, check(extractor.extract(source), source)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, cases))

    wanted = found = invented = 0
    for case, items in results:
        got = {(m.topic, m.event_date.isoformat() if m.event_date else None, m.certainty) for m in items}
        want = {(e["topic"], e["date"], e["certainty"]) for e in case["expected"]}
        wanted, found = wanted + len(want), found + len(want & got)
        invented += len(got) if not want else 0
        if got != want:
            print(
                f"#{case['id']} {case['text'][:80]!r}\n"
                f"  missed {want - got or '-'}, extra {got - want or '-'}"
            )
    print(f"\nFound {found} of {wanted} facts ({found / wanted:.0%}); {invented} from empty messages.")
    print(f"Model cost for this run: ${llm.spent_without_db:.4f}")
    ok = found / wanted >= 0.9 and not invented
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
