"""The judge's verdict is only believed when code can check it against the sources we gave it."""

from datetime import date, timedelta

from test_filter import business, permit

from bdr.adapters.tavily import Source
from bdr.radar.filter import merge
from bdr.radar.judge import Claim, FakeJudge, Verdict, judge, record_sources

TODAY = date(2026, 12, 30)
ARTICLE = Source(
    url="https://news.example/acme",
    title="Acme takes 30,000 sq ft on Howard St",
    text="Acme Robotics signed a lease for 30,000 square feet at 135 Main St, moving in March.",
    published_on=date(2026, 12, 20),
)


def candidate(**kw):
    (c,) = merge([business(company_name="Acme Robotics Inc", owner_name="Acme Robotics Inc", **kw)])
    return c


def verdict(**kw):
    base = dict(
        event_type="move",
        company_basis="named_in_source",
        event_date=date(2026, 12, 20),
        move_in_date=date(2027, 3, 1),
        claims=[Claim(text="signed a lease", url=ARTICLE.url, quote="signed a lease for 30,000 square feet")],
        company_name="Acme Robotics",
        website="https://acme.example",
        why_now="Acme Robotics signed a lease for 30,000 square feet at 135 Main St.",
        size_hint="25_plus",
        work_style="unknown",
        source_urls=[ARTICLE.url],
        confidence=0.85,
    )
    return Verdict(**{**base, **kw})


def run(c, v, sources=(ARTICLE,), today=TODAY):
    model = FakeJudge([v])
    return judge(c, list(sources), model, today), model


def test_a_checked_move_is_worth_contacting():
    j, _ = run(candidate(), verdict())
    assert j.actionable and j.shown and j.company_name == "Acme Robotics"
    assert j.expires_on == date(2027, 3, 1) + timedelta(days=60)


def test_a_link_we_did_not_supply_is_rejected():
    bad = verdict(source_urls=["https://made-up.example"])
    j, _ = run(candidate(), bad)
    assert not j.actionable and "cited a link we did not supply" in j.problems


def test_a_quote_that_is_not_in_the_page_is_rejected():
    bad = verdict(claims=[Claim(text="x", url=ARTICLE.url, quote="signed a 99-year lease")])
    j, _ = run(candidate(), bad)
    assert not j.actionable and "quoted words that are not in the source" in j.problems


def test_an_address_only_permit_whose_search_turns_up_another_tenant_is_tenant_unknown():
    (c,) = merge([permit(address="135 Main St", description="ste 1900: tenant improvement for office")])
    other = Source(
        url="https://news.example/z", title="Zeta", text="Zeta Labs is hiring.", published_on=TODAY
    )
    v = verdict(
        company_name="Zeta Labs",
        claims=[Claim(text="hiring", url=other.url, quote="Zeta Labs is hiring")],
        source_urls=[other.url],
    )
    j, _ = run(c, v, sources=(other,))
    assert j.company_name is None and not j.actionable  # shown as "tenant unknown"


def test_a_closing_or_downsizing_never_leads_to_outreach():
    for kind in ("closing", "downsizing", "renovation", "registration_only"):
        j, _ = run(candidate(), verdict(event_type=kind))
        assert not j.actionable


def test_old_or_undated_news_cannot_be_the_only_support():
    for when in (TODAY - timedelta(days=91), None):
        old = Source(ARTICLE.url, ARTICLE.title, ARTICLE.text, when)
        j, _ = run(candidate(), verdict(), sources=(old,))
        assert not j.actionable and "only old or undated news" in j.problems


def test_a_move_in_over_90_days_away_is_held_with_a_wake_up_date():
    j, _ = run(candidate(), verdict(move_in_date=date(2027, 6, 30)))
    assert not j.actionable and j.wake_on == date(2027, 6, 30) - timedelta(days=90)


def test_low_confidence_is_stored_but_hidden():
    j, _ = run(candidate(), verdict(confidence=0.5))
    assert not j.shown and not j.actionable


def test_no_search_result_is_unknown_and_the_model_is_never_asked():
    j, model = run(candidate(), verdict(), sources=())
    assert j.verdict.event_type == "unknown" and model.calls == 0 and not j.actionable
    assert j.shown  # listed from the city record, marked as not checked


def test_the_city_record_is_a_source_the_judge_may_quote():
    c = candidate()
    (rec,) = record_sources(c)
    assert rec.url == c.signals[0].source_url and "Acme Robotics" in rec.text
    v = verdict(
        claims=[Claim(text="registered", url=rec.url, quote="Acme Robotics Inc")],
        source_urls=[rec.url, ARTICLE.url],
    )
    j, _ = run(c, v)
    assert j.actionable


def test_evidence_is_dated_news_from_the_last_90_days():
    from bdr.radar.evidence import search_evidence

    class Spy:
        def search(self, query, **kw):
            self.query, self.kw = query, kw
            return []

    spy = Spy()
    search_evidence(spy, candidate(), TODAY)
    assert spy.query == '"Acme Robotics Inc" new office San Francisco'
    assert spy.kw == {"topic": "news", "since": TODAY - timedelta(days=90)}
