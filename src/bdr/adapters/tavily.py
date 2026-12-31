"""Web search for the radar, through Tavily's REST API (POST /search, the key in a Bearer header).

A basic search costs 1 credit. Every client counts its searches and refuses past its cap (30 a run), so
a bug can never spend more. The text that comes back is outside data, never instructions."""

from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime

import httpx

from bdr.config import Settings
from bdr.jobs import ServiceDown

API = "https://api.tavily.com/search"
RUN_CAP = 30
MAX_TEXT = 2000


@dataclass(frozen=True)
class Source:
    url: str
    title: str
    text: str
    published_on: date | None = None


class SearchCapReached(Exception):
    """This run has used all its searches."""


class SearchRefused(Exception):
    """Tavily said no: a wrong key or a spent plan. Never retried; a person fixes it."""


def _day(value) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError):
        return None


class _Capped:
    cap: int
    used: int

    def _spend(self) -> None:
        if self.used >= self.cap:
            raise SearchCapReached(f"{self.cap} searches used this run")
        self.used += 1


class TavilySearch(_Capped):
    def __init__(self, settings: Settings, client: httpx.Client | None = None, cap: int = RUN_CAP):
        self.http = client or httpx.Client(timeout=30)
        self.key = settings.tavily_api_key.get_secret_value()
        self.cap, self.used = cap, 0

    def search(
        self,
        query: str,
        *,
        topic: str = "general",
        days: int | None = None,
        domains: list[str] | tuple[str, ...] = (),
        max_results: int = 5,
        since: date | None = None,
    ) -> list[Source]:
        self._spend()
        body: dict = {"query": query, "topic": topic, "search_depth": "basic", "max_results": max_results}
        if days:
            body["time_range"] = "week" if days <= 7 else "month" if days <= 31 else "year"
        if domains:
            body["include_domains"] = list(domains)
        if since:
            body["start_date"] = since.isoformat()
        try:
            r = self.http.post(API, json=body, headers={"Authorization": f"Bearer {self.key}"})
        except httpx.TransportError as e:
            raise ServiceDown(f"Tavily unreachable: {type(e).__name__}") from e
        if r.status_code == 429 or r.status_code >= 500:
            raise ServiceDown(f"Tavily answered {r.status_code}")
        if r.status_code >= 400:
            raise SearchRefused(f"Tavily answered {r.status_code}")
        return [
            Source(
                url=x.get("url") or "",
                title=(x.get("title") or "")[:300],
                text=(x.get("content") or "")[:MAX_TEXT],
                published_on=_day(x.get("published_date")),
            )
            for x in r.json().get("results") or []
            if x.get("url")
        ]


@dataclass
class FakeSearch(_Capped):
    """Answers by query: the first `results` key found inside the query wins."""

    results: dict[str, list[Source]] = field(default_factory=dict)
    cap: int = RUN_CAP
    used: int = 0
    queries: list[str] = field(default_factory=list)

    def search(self, query: str, **kw) -> list[Source]:
        self._spend()
        self.queries.append(query)
        return next((v for k, v in self.results.items() if k.lower() in query.lower()), [])


def search_for(settings: Settings) -> TavilySearch | None:
    """No key, no search: the digest still posts and says evidence search is off."""
    return TavilySearch(settings) if settings.tavily_api_key.get_secret_value() else None
