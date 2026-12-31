"""The daily new-office digest: feeds, filter, evidence, judge, one Slack post. Every service is a fake."""

from datetime import date

from sqlalchemy import select
from test_filter import business

from bdr.adapters.tavily import FakeSearch, Source
from bdr.config import Settings
from bdr.jobs import ServiceDown
from bdr.models import ExternalRef, Job, RadarItem
from bdr.radar.digest import MAX_ITEMS, run_radar
from bdr.radar.judge import Claim, FakeJudge, Verdict

TODAY = date(2026, 12, 30)
S = Settings(_env_file=None)


class Given:
    def __init__(self, source, *signals, error=None, suspect=None):
        self.source, self.signals, self.error, self.suspect = source, list(signals), error, suspect

    def fetch(self, since):
        if self.error:
            raise self.error
        return self.signals


def acme(n=1, **kw):
    name = f"Acme {n} Robotics Inc"
    return business(external_id=f"b{n}", company_name=name, owner_name=name, address=f"{n} Main St", **kw)


def article(n=1, when=date(2026, 12, 20)):
    return Source(f"https://news.example/{n}", f"Acme {n}", f"Acme {n} Robotics signed a lease.", when)


def moved(n=1, confidence=0.9):
    url = f"https://news.example/{n}"
    return Verdict(
        event_type="move", company_basis="named_in_source", company_name=f"Acme {n} Robotics",
        claims=[Claim(text="lease", url=url, quote=f"Acme {n} Robotics signed a lease")],
        source_urls=[url], why_now=f"Acme {n} Robotics signed a lease.", confidence=confidence,
    )  # fmt: skip


def run(db, feeds, search=None, verdicts=(), today=TODAY):
    model = FakeJudge(list(verdicts))
    result = run_radar(db, S, [], feeds, search, model, today)
    db.flush()
    return result, model


def posts(db):
    return [j.payload["text"] for j in db.scalars(select(Job).where(Job.kind == "radar_post"))]


def test_a_checked_move_is_posted_with_its_source(db):
    search = FakeSearch(results={"Acme 1": [article(1)]})
    result, _ = run(db, [Given("sf_businesses", acme(1))], search, [moved(1)])
    (text,) = posts(db)
    assert "Acme 1 Robotics" in text and "https://news.example/1" in text
    assert result.shown == 1 and db.scalar(select(RadarItem)).actionable


def test_low_confidence_is_stored_but_not_posted(db):
    search = FakeSearch(results={"Acme 1": [article(1)]})
    run(db, [Given("sf_businesses", acme(1))], search, [moved(1, confidence=0.4)])
    item = db.scalar(select(RadarItem))
    assert item is not None and not item.shown
    assert "Acme 1" not in posts(db)[0]


def test_no_search_result_is_unknown_and_listed_as_not_checked(db):
    run(db, [Given("sf_businesses", acme(1))], FakeSearch())
    (text,) = posts(db)
    assert "Acme 1 Robotics Inc" in text and "not checked" in text
    assert db.scalar(select(RadarItem)).event_type == "unknown"


def test_without_a_tavily_key_the_digest_still_posts_and_says_search_is_off(db):
    result, model = run(db, [Given("sf_businesses", acme(1))], search=None)
    (text,) = posts(db)
    assert "Evidence search is off" in text and model.calls == 0


def test_the_30_search_cap_holds(db):
    feeds = [Given("sf_businesses", *[acme(n) for n in range(1, 41)])]
    search = FakeSearch(cap=30)
    result, _ = run(db, feeds, search)
    assert search.used == 30 and "30-search cap" in posts(db)[0]


def test_at_most_15_items_are_posted(db):
    feeds = [Given("sf_businesses", *[acme(n) for n in range(1, 25)])]
    result, _ = run(db, feeds, FakeSearch())
    assert result.shown == MAX_ITEMS == 15


def test_a_feed_error_still_posts_and_names_the_feed(db):
    feeds = [
        Given("sf_permits", error=ServiceDown("sf_permits answered 503")),
        Given("sf_businesses", acme(1)),
    ]
    run(db, feeds, FakeSearch())
    (text,) = posts(db)
    assert "sf_permits" in text and "down" in text.lower() and "Acme 1" in text


def test_an_empty_day_says_nothing_new(db):
    run(db, [Given("sf_businesses")], FakeSearch())
    assert posts(db) == ["🏢 New-office radar, Wednesday, December 30: Nothing new today."]


def test_a_suspect_feed_is_named_instead_of_nothing_new(db):
    run(db, [Given("sf_permits", suspect="last updated 2026-12-01")], FakeSearch())
    (text,) = posts(db)
    assert "Nothing new today" not in text and "sf_permits" in text and "2026-12-01" in text


def test_a_rerun_on_the_same_day_posts_nothing_twice_and_searches_nothing(db):
    search = FakeSearch()
    run(db, [Given("sf_businesses", acme(1))], search)
    again, _ = run(db, [Given("sf_businesses", acme(2))], search)
    assert again is None and len(posts(db)) == 1 and search.used == 1
    assert db.scalar(select(ExternalRef).where(ExternalRef.key == f"radar_digest:{TODAY}"))


def test_a_move_already_posted_this_half_year_is_not_posted_again(db):
    run(db, [Given("sf_businesses", acme(1))], FakeSearch())
    later = date(2027, 1, 4)
    issued = business(
        source="sf_permits", kind="permit_issued", external_id="p1", company_name="Acme 1 Robotics Inc",
        owner_name=None, address="1 Main St", description="office ti", event_date=later,
    )  # fmt: skip
    run(db, [Given("sf_permits", issued)], FakeSearch(), today=later)
    assert "Acme 1" not in posts(db)[-1]


def test_outside_text_cannot_mention_the_channel_or_add_links(db):
    name = "<!channel> <https://evil.example|Click> Inc"
    sneaky = business(external_id="x", company_name=name, owner_name=name)
    run(db, [Given("sf_businesses", sneaky)], FakeSearch())
    (text,) = posts(db)
    assert "<!channel>" not in text and "<https://evil.example" not in text


# ------------------------------------------------------------------ schedule, handlers, Slack


def test_the_digest_is_scheduled_for_7am_pacific_on_the_next_business_day(session_factory):
    from datetime import UTC, datetime

    from bdr.radar.digest import ensure_radar_schedule

    on = Settings(_env_file=None, radar_digest="on")
    friday_night = datetime(2027, 1, 2, 6, tzinfo=UTC)  # Friday Jan 1 22:00 PT; Jan 1 is a holiday anyway
    ensure_radar_schedule(session_factory, Settings(_env_file=None), friday_night)  # off: nothing
    ensure_radar_schedule(session_factory, on, friday_night)
    ensure_radar_schedule(session_factory, on, friday_night)  # a restart never adds a second
    with session_factory() as s:
        (job,) = s.scalars(select(Job).where(Job.kind == "radar_digest"))
    assert job.payload == {"day": "2027-01-04"} and job.run_at == datetime(2027, 1, 4, 15, tzinfo=UTC)


def test_the_handler_runs_today_posts_once_and_skips_a_stale_day(session_factory):
    from datetime import UTC, datetime

    from bdr.adapters.chat import FakeChat
    from bdr.radar.digest import radar_handlers

    on = Settings(_env_file=None, radar_digest="on")
    assert radar_handlers(session_factory, FakeChat(), Settings(_env_file=None), None) == {}
    chat, made = FakeChat(), []

    def parts(today):
        made.append(today)
        return [Given("sf_businesses", acme(1))], None, FakeJudge(), []

    now = datetime(2026, 12, 30, 15, 5, tzinfo=UTC)  # Wednesday 7:05 PT
    h = radar_handlers(session_factory, chat, on, parts, clock=lambda: now)
    h["radar_digest"]({"day": "2026-12-29"})  # yesterday's job, run late
    h["radar_digest"]({"day": "2026-12-30"})
    h["radar_digest"]({"day": "2026-12-30"})  # a retry
    assert made == [date(2026, 12, 30), date(2026, 12, 30)]
    with session_factory() as s:
        (post,) = s.scalars(select(Job).where(Job.kind == "radar_post"))
        days = sorted(j.payload["day"] for j in s.scalars(select(Job).where(Job.kind == "radar_digest")))
    assert days == ["2027-01-04"]  # the next business day's is always queued first (Dec 31, Jan 1 quiet)
    h["radar_post"](post.payload)
    assert chat.radar == [post.payload["text"]] and "Acme 1" in chat.radar[0]


def test_slack_posts_the_digest_in_the_radar_channel_one_line_per_section():
    from unittest.mock import MagicMock

    from bdr.adapters.chat import SlackChat

    client = MagicMock()
    chat = SlackChat(client, Settings(_env_file=None, slack_channel_id="C1", radar_channel_id="CR"))
    chat.post_radar("🏢 New-office radar: 1 to look at.\n⚪ *Acme*, 1 Main St: not checked.")
    kw = client.chat_postMessage.call_args.kwargs
    assert kw["channel"] == "CR" and len(kw["blocks"]) == 2 and kw["text"].startswith("🏢")


def test_real_parts_add_lease_news_and_search_only_with_a_key():
    from bdr.adapters.tavily import TavilySearch
    from bdr.company import load_company
    from bdr.radar.digest import real_parts
    from bdr.radar.lease_news import LeaseNewsFeed

    company = load_company("demo")
    feeds, search, _, _ = real_parts(None, Settings(_env_file=None), company)(TODAY)
    assert search is None and not any(isinstance(f, LeaseNewsFeed) for f in feeds)
    keyed = Settings(_env_file=None, tavily_api_key="tvly-x")
    feeds, search, _, _ = real_parts(None, keyed, company)(TODAY)
    assert isinstance(search, TavilySearch) and isinstance(feeds[-1], LeaseNewsFeed)


def test_the_dry_run_prints_the_digest_and_keeps_nothing(session_factory):
    from bdr import cli

    def parts(today):
        return [Given("sf_businesses", acme(1))], None, FakeJudge(), []

    out = cli.radar_digest(TODAY, parts, session_factory)
    assert "Acme 1 Robotics" in out and "Evidence search is off" in out
    with session_factory() as s:
        assert s.scalars(select(RadarItem)).all() == [] and s.scalars(select(Job)).all() == []


def test_each_posted_item_carries_its_stored_id_for_the_rating_buttons(db):
    run(db, [Given("sf_businesses", acme(1), acme(2))], FakeSearch())
    (job,) = db.scalars(select(Job).where(Job.kind == "radar_post"))
    stored = {i.id: i for i in db.scalars(select(RadarItem))}
    assert sorted(x["id"] for x in job.payload["items"]) == sorted(stored)
    assert all(x["line"] in job.payload["text"] for x in job.payload["items"])
    assert {tuple(i.sources) for i in stored.values()} == {("sf_businesses",)}


# ------------------------------------------------------------------ unchecked items come back (relay 036)


def test_an_unchecked_item_is_judged_again_on_a_later_day_and_posted_once_checked(db):
    run(db, [Given("sf_businesses", acme(1))], search=None)  # no key: listed as not checked
    later = date(2027, 1, 4)
    search = FakeSearch(results={"Acme 1": [article(1, when=date(2026, 12, 28))]})
    run(db, [Given("sf_businesses")], search, [moved(1)], today=later)  # the city sends nothing new
    assert search.queries and "Acme 1 Robotics" in posts(db)[-1]
    item = db.scalar(select(RadarItem).where(RadarItem.day == later))
    assert item.checked and item.actionable


def test_a_still_unchecked_item_is_never_posted_twice(db):
    run(db, [Given("sf_businesses", acme(1))], search=None)
    run(db, [Given("sf_businesses")], FakeSearch(), today=date(2027, 1, 4))  # searched, nothing found
    assert "Acme 1" not in posts(db)[-1]
    assert db.scalars(select(RadarItem).where(RadarItem.day == date(2027, 1, 4))).all() == []


def test_a_checked_item_is_not_judged_again(db):
    search = FakeSearch(results={"Acme 1": [article(1)]})
    run(db, [Given("sf_businesses", acme(1))], search, [moved(1)])
    run(db, [Given("sf_businesses")], search, today=date(2027, 1, 4))
    assert search.used == 1


def test_unchecked_items_wait_while_search_is_off_and_lapse_after_30_days(db):
    run(db, [Given("sf_businesses", acme(1))], search=None)
    run(db, [Given("sf_businesses")], search=None, today=date(2027, 1, 4))
    assert "Acme 1" not in posts(db)[-1]  # nothing to check it with: not posted again
    search = FakeSearch()
    run(db, [Given("sf_businesses")], search, today=date(2027, 2, 2))  # 34 days later
    assert search.used == 0


def test_two_permits_the_judge_finds_are_one_company_are_posted_once(db):
    from test_filter import permit

    one = permit(external_id="p1", address="300 California St", description="office ti, floor 5")
    two = permit(external_id="p2", address="300 California St", description="office ti, floor 6")
    url = "https://news.example/1"
    v = Verdict(
        event_type="move", company_basis="named_in_source", company_name="Acme 1 Robotics",
        claims=[Claim(text="lease", url=url, quote="Acme 1 Robotics signed a lease at 300 California St")],
        source_urls=[url], why_now="x", confidence=0.9,
    )  # fmt: skip
    page = Source(url, "Acme", "Acme 1 Robotics signed a lease at 300 California St.", date(2026, 12, 20))
    result, _ = run(
        db, [Given("sf_permits", one, two)], FakeSearch(results={"300 California": [page]}), [v, v]
    )
    assert posts(db)[0].count("Acme 1 Robotics") == 1 and result.shown == 1
    items = db.scalars(select(RadarItem)).all()
    assert len(items) == 2 and all("name:acme 1 robotics|san francisco" in i.keys for i in items)
