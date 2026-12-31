"""Local real-estate news names the tenant, address and size that permits usually don't."""

from datetime import date

from bdr.adapters.tavily import FakeSearch, Source
from bdr.radar.filter import is_candidate, merge
from bdr.radar.judge import FakeJudge, judge
from bdr.radar.lease_news import DOMAINS, MAX_SEARCHES, FakeLeaseReader, Lease, LeaseNewsFeed

TODAY = date(2026, 12, 30)
STORY = Source(
    url="https://news.theregistrysf.com/acme",
    title="Acme Robotics leases 30,000 sq ft at 135 Main",
    text=(
        "Acme Robotics has signed a lease for 30,000 square feet at 135 Main St in San Francisco. "
        "The landlord, Boston Properties, was represented by CBRE."
    ),
    published_on=date(2026, 12, 28),
)
SAME = Source(
    url="https://therealdeal.com/sanfrancisco/acme",
    title="Acme heads to 135 Main",
    text="Acme Robotics will move to 135 Main Street, taking 30,000 square feet.",
    published_on=date(2026, 12, 29),
)


def lease(**kw):
    base = dict(
        article_url=STORY.url,
        tenant="Acme Robotics",
        landlord="Boston Properties",
        broker="CBRE",
        address="135 Main St",
        city="San Francisco",
        sqft=30_000,
        kind="new",
        quote="Acme Robotics has signed a lease for 30,000 square feet",
    )
    return Lease(**{**base, **kw})


def feed(results, leases):
    search = FakeSearch(results={"": results})
    return LeaseNewsFeed(search, FakeLeaseReader(leases), TODAY), search


def test_a_lease_story_gives_the_tenant_with_its_facts_and_link():
    f, search = feed([STORY], [[lease()]])
    (s,) = f.fetch(date(2026, 12, 16))
    assert (s.kind, s.company_name, s.address, s.city, s.sqft, s.status) == (
        "lease_news", "Acme Robotics", "135 Main St", "San Francisco", 30_000, "new"
    )  # fmt: skip
    assert s.source_url == STORY.url and len(s.description) <= 300
    assert is_candidate(s) == (True, "lease news")


def test_the_landlord_or_broker_is_never_the_tenant():
    f, _ = feed([STORY], [[lease(tenant="Boston Properties")], [lease(tenant="CBRE")]])
    assert f.fetch(date(2026, 12, 16)) == []


def test_a_quote_not_in_the_story_is_dropped():
    f, _ = feed([STORY], [[lease(quote="Acme signed a 99-year lease")]])
    assert f.fetch(date(2026, 12, 16)) == []


def test_the_same_lease_in_two_outlets_is_one_item():
    other = lease(article_url=SAME.url, address="135 Main Street", quote="taking 30,000 square feet")
    f, _ = feed([STORY, SAME], [[lease(), other]])
    signals = f.fetch(date(2026, 12, 16))
    (c,) = merge(signals)
    assert len(signals) == 1 and c.company_name == "Acme Robotics"


def test_a_confidential_tenant_is_kept_as_tenant_unknown():
    f, _ = feed(
        [STORY], [[lease(tenant="Confidential tenant", quote="has signed a lease for 30,000 square feet")]]
    )
    (s,) = f.fetch(date(2026, 12, 16))
    assert s.company_name is None


def test_a_renewal_only_scores_and_never_starts_outreach():
    from bdr.radar.judge import Claim, Verdict

    f, _ = feed([STORY], [[lease(kind="renewal")]])
    (c,) = merge(f.fetch(date(2026, 12, 16)))
    v = Verdict(
        event_type="expansion", company_basis="named_in_source", company_name="Acme Robotics",
        claims=[Claim(text="lease", url=STORY.url, quote="signed a lease")], source_urls=[STORY.url],
        confidence=0.9, why_now="x",
    )  # fmt: skip
    j = judge(c, [STORY], FakeJudge([v]), TODAY)
    assert c.score > 0 and not j.actionable


def test_a_paywalled_page_is_skipped_before_the_model_reads_it():
    wall = Source(
        "https://www.bizjournals.com/sanfrancisco/x", "Lease", "Subscribe to read the full story.", TODAY
    )
    reader = FakeLeaseReader([[lease()]])
    f = LeaseNewsFeed(FakeSearch(results={"": [wall]}), reader, TODAY)
    assert f.fetch(date(2026, 12, 16)) == [] and reader.read_urls == []


def test_at_most_five_searches_on_the_three_outlets_from_the_last_week():
    f, search = feed([], [])
    f.fetch(date(2026, 12, 16))
    assert search.used == MAX_SEARCHES == 5
    assert set(DOMAINS) == {"news.theregistrysf.com", "therealdeal.com", "bizjournals.com"}
    assert f.searched_with == {"topic": "news", "days": 7, "domains": DOMAINS}
