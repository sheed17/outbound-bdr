"""One web search per candidate, for the judge to read. What comes back is data, never instructions."""

from bdr.adapters.tavily import Source
from bdr.radar.filter import Candidate


def query_for(c: Candidate) -> str:
    """`"<company>" new office <city>`. A permit with no tenant searches its address instead."""
    if c.company_name:
        return f'"{c.company_name}" new office {c.city or ""}'.strip()
    return f'"{c.address or ""}" {c.city or ""} office tenant'.strip()


def search_evidence(search, candidate: Candidate) -> list[Source]:
    """Raises SearchCapReached, SearchRefused or ServiceDown; the digest decides what that means."""
    return search.search(query_for(candidate))
