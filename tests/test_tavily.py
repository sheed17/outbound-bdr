"""The Tavily search client against a respx fake. No test reaches the network."""

from datetime import date

import httpx
import pytest
import respx

from bdr.adapters.tavily import API, FakeSearch, SearchCapReached, SearchRefused, TavilySearch
from bdr.config import Settings
from bdr.jobs import ServiceDown

S = Settings(_env_file=None, tavily_api_key="tvly-test")


@pytest.fixture
def api():
    with respx.mock(assert_all_called=False) as mock:
        yield mock.post(API)


def test_a_search_sends_the_key_only_in_the_header_and_reads_the_results(api):
    api.respond(
        json={
            "results": [
                {
                    "url": "https://news.example/a",
                    "title": "Acme leases 40,000 sq ft",
                    "content": "Acme signed a lease at 100 Main St.",
                    "published_date": "Mon, 28 Dec 2026 15:00:00 GMT",
                },
                {"url": "https://news.example/b", "title": "Undated", "content": "x"},
            ]
        }
    )
    (a, b) = TavilySearch(S).search("acme office", topic="news", days=7, domains=["news.example"])
    sent = api.calls[0].request
    assert sent.headers["Authorization"] == "Bearer tvly-test"
    body = httpx.Request("POST", API, content=sent.content).read().decode()
    assert "tvly-test" not in body
    assert '"include_domains":["news.example"]' in body.replace(" ", "")
    assert (a.url, a.published_on) == ("https://news.example/a", date(2026, 12, 28))
    assert b.published_on is None


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_rate_limit_or_outage_is_retried_later(api, status):
    api.respond(status)
    with pytest.raises(ServiceDown):
        TavilySearch(S).search("x")


@pytest.mark.parametrize("status", [401, 432, 433])
def test_a_bad_key_or_spent_plan_is_refused_not_retried(api, status):
    api.respond(status, json={"detail": {"error": "nope"}})
    with pytest.raises(SearchRefused):
        TavilySearch(S).search("x")


def test_the_cap_holds_for_real_and_fake_search(api):
    api.respond(json={"results": []})
    real = TavilySearch(S, cap=2)
    real.search("a"), real.search("b")
    with pytest.raises(SearchCapReached):
        real.search("c")
    assert len(api.calls) == 2
    fake = FakeSearch(cap=1)
    fake.search("a")
    with pytest.raises(SearchCapReached):
        fake.search("b")


def test_no_key_means_no_search_client():
    from bdr.adapters.tavily import search_for

    assert search_for(Settings(_env_file=None)) is None
    assert isinstance(search_for(S), TavilySearch)


def test_a_start_date_is_sent_as_a_day(api):
    api.respond(json={"results": []})
    TavilySearch(S).search("x", topic="news", since=date(2026, 10, 1))
    body = api.calls[0].request.content.decode().replace(" ", "")
    assert '"start_date":"2026-10-01"' in body and '"topic":"news"' in body
