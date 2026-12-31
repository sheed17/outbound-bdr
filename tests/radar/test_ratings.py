"""People rate each radar item; the Friday summary gives the go or no-go number (plan 2 Task 4)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from bdr.config import Settings
from bdr.models import Job, RadarItem, RadarRating
from bdr.radar.ratings import REASONS, ensure_ratings_schedule, item_blocks, rate, week_summary

FRIDAY = date(2027, 1, 8)
NOW = datetime(2027, 1, 8, 20, tzinfo=UTC)
ON = Settings(_env_file=None, radar_digest="on")


def item(db, day=FRIDAY, sources=("sf_permits",), n=None):
    n = n if n is not None else db.scalar(select(RadarItem.id).order_by(RadarItem.id.desc()).limit(1)) or 0
    row = RadarItem(
        day=day, key=f"k{n + 1}", keys=[f"k{n + 1}"], sources=list(sources), score=5, event_type="move",
        checked=True, shown=True, actionable=True, confidence=0.9, source_urls=[], verdict={}, problems=[],
    )  # fmt: skip
    db.add(row)
    db.flush()
    return row.id


def test_each_item_has_worth_contacting_and_not_worth_it_buttons():
    section, actions = item_blocks(7, "🟢 *Acme*, 1 Main St: moving.")
    assert section["text"]["text"].startswith("🟢 *Acme*")
    buttons = [(e["action_id"], e["value"], e["text"]["text"]) for e in actions["elements"]]
    assert buttons == [("radar_good", "7", "Worth contacting"), ("radar_bad", "7", "Not worth it")]


def test_one_rating_per_person_per_item_and_the_latest_wins(db):
    i = item(db)
    rate(db, i, "U1", True, None, NOW)
    rate(db, i, "U1", False, "too_small", NOW + timedelta(minutes=1))
    rate(db, i, "U2", True, None, NOW)
    got = {(r.rater, r.good, r.reason) for r in db.scalars(select(RadarRating))}
    assert got == {("U1", False, "too_small"), ("U2", True, None)}


def test_a_reason_is_only_one_of_the_five(db):
    assert set(REASONS) == {"too_small", "not_office", "already_known", "wrong_area", "old_news"}
    with pytest.raises(ValueError):
        rate(db, item(db), "U1", False, "<!channel>", NOW)


def test_the_friday_summary_shows_the_share_worth_contacting_by_source_and_reason(db):
    permits = [item(db, sources=("sf_permits",)) for _ in range(3)]
    lease = item(db, sources=("lease_news",))
    old = item(db, day=FRIDAY - timedelta(days=9))  # last week: not in this week's numbers
    for i in permits[:2]:
        rate(db, i, "U1", True, None, NOW)
    rate(db, permits[2], "U1", False, "not_office", NOW)
    rate(db, lease, "U1", False, "old_news", NOW)
    rate(db, old, "U1", False, "too_small", NOW)
    text = week_summary(db, FRIDAY)
    assert "50% worth contacting (2 of 4)" in text
    assert "sf_permits 67% (2 of 3)" in text and "lease_news 0% (0 of 1)" in text
    assert "Not an office: 1" in text and "Old news: 1" in text and "Too small" not in text


def test_the_go_number_needs_30_rated_items_over_5_working_days_at_70_percent(db):
    days = [FRIDAY - timedelta(days=d) for d in (0, 1, 2, 3, 4)]  # Mon Jan 4 to Fri Jan 8
    for k in range(30):
        rate(db, item(db, day=days[k % 5]), "U1", k % 10 < 7, None if k % 10 < 7 else "too_small", NOW)
    assert "Go: 70% of 30 rated items over 5 working days" in week_summary(db, FRIDAY)


def test_below_the_bar_says_no_go_and_too_few_says_not_yet(db):
    for k in range(30):
        rate(db, item(db, day=FRIDAY - timedelta(days=k % 5)), "U1", k < 20, None, NOW)
    assert "No-go: 67% (needs 70%)" in week_summary(db, FRIDAY)


def test_too_few_ratings_is_not_yet(db):
    rate(db, item(db), "U1", True, None, NOW)
    assert "Not yet: 1 rated item over 1 working day (needs 30 over 5)" in week_summary(db, FRIDAY)


def test_the_summary_is_scheduled_friday_afternoon_or_the_next_business_day(session_factory):
    ensure_ratings_schedule(session_factory, Settings(_env_file=None), NOW)  # off: nothing
    ensure_ratings_schedule(session_factory, ON, datetime(2027, 1, 5, 17, tzinfo=UTC))
    ensure_ratings_schedule(session_factory, ON, datetime(2027, 1, 5, 17, tzinfo=UTC))  # a restart
    with session_factory() as s:
        (job,) = s.scalars(select(Job).where(Job.kind == "radar_week"))
    assert job.payload == {"friday": "2027-01-08"} and job.run_at == datetime(2027, 1, 8, 23, tzinfo=UTC)


def test_a_quiet_friday_moves_the_summary_to_the_next_business_day(session_factory):
    ensure_ratings_schedule(session_factory, ON, datetime(2026, 12, 29, 17, tzinfo=UTC))  # Jan 1 is quiet
    with session_factory() as s:
        (job,) = s.scalars(select(Job).where(Job.kind == "radar_week"))
    assert job.payload == {"friday": "2027-01-01"} and job.run_at == datetime(2027, 1, 4, 23, tzinfo=UTC)


def test_the_weekly_job_queues_next_week_first_and_posts_once(session_factory):
    from bdr.adapters.chat import FakeChat
    from bdr.radar.digest import radar_handlers

    chat = FakeChat()
    h = radar_handlers(session_factory, chat, ON, None, clock=lambda: NOW)
    h["radar_week"]({"friday": "2027-01-08"})
    h["radar_week"]({"friday": "2027-01-08"})  # a retry
    with session_factory() as s:
        posts = s.scalars(select(Job).where(Job.kind == "radar_post")).all()
        weeks = [j.payload["friday"] for j in s.scalars(select(Job).where(Job.kind == "radar_week"))]
    assert len(posts) == 1 and "Radar ratings, week of" in posts[0].payload["text"]
    assert weeks == ["2027-01-15"]
