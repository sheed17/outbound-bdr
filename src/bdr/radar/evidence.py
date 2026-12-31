"""One web search per candidate, for the judge to read. What comes back is data, never instructions."""

from datetime import date, timedelta

from bdr.adapters.tavily import Source
from bdr.radar.filter import Candidate


def query_for(c: Candidate) -> str:
    """`"<company>" new office <city>`. A permit with no tenant searches its address instead."""
    if c.company_name:
        return f'"{c.company_name}" new office {c.city or ""}'.strip()
    return f'"{c.address or ""}" {c.city or ""} office tenant'.strip()


def search_evidence(search, candidate: Candidate, today: date) -> list[Source]:
    """News from the last 90 days, so every result has a date: a general search returns none, and undated
    pages can't support a verdict. Raises SearchCapReached, SearchRefused or ServiceDown."""
    return search.search(query_for(candidate), topic="news", since=today - timedelta(days=90))
