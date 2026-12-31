"""The radar's rating buttons, clicked through the real Bolt app (plan 2 Task 4)."""

from datetime import date

from sqlalchemy import select
from test_slack import STRANGER, SlackHarness

from bdr.models import RadarItem, RadarRating


def stored_item(session_factory) -> int:
    with session_factory.begin() as s:
        row = RadarItem(
            day=date(2027, 1, 4), key="k1", keys=["k1"], sources=["sf_permits"], score=5,
            event_type="move", checked=True, shown=True, actionable=True, confidence=0.9,
            source_urls=[], verdict={}, problems=[],
        )  # fmt: skip
        s.add(row)
        s.flush()
        return row.id


def ratings(session_factory):
    with session_factory() as s:
        return [(r.rater, r.good, r.reason) for r in s.scalars(select(RadarRating))]


def test_worth_contacting_is_stored_for_anyone_who_clicks(session_factory):
    h = SlackHarness(session_factory)
    i = stored_item(session_factory)
    assert h.click("radar_good", i, user=STRANGER).status_code == 200
    assert ratings(session_factory) == [(STRANGER, True, None)]
    (answer,) = h.slack.of("chat.postEphemeral")
    assert answer["user"] == STRANGER and "worth contacting" in answer["text"]


def test_not_worth_it_asks_why_and_the_reason_replaces_the_rating(session_factory):
    h = SlackHarness(session_factory)
    i = stored_item(session_factory)
    h.click("radar_good", i)
    h.click("radar_bad", i)
    ask = h.slack.of("chat.postEphemeral")[-1]
    values = [e["value"] for b in ask["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert values == [
        f"{i}:{r}" for r in ("too_small", "not_office", "already_known", "wrong_area", "old_news")
    ]
    h.click("radar_why", f"{i}:not_office")
    assert [(g, r) for _, g, r in ratings(session_factory)] == [(False, "not_office")]


def test_a_made_up_value_changes_nothing(session_factory):
    h = SlackHarness(session_factory)
    i = stored_item(session_factory)
    h.click("radar_why", f"{i}:<!channel>")
    h.click("radar_good", "drop table")
    h.click("radar_good", i + 99)
    assert ratings(session_factory) == []
    assert [a["text"] for a in h.slack.of("chat.postEphemeral")] == ["That item is no longer stored."]


def test_the_digest_post_puts_two_buttons_under_each_item(session_factory):
    h = SlackHarness(session_factory)
    h.wf.chat.post_radar(
        "🏢 New-office radar: 1 to look at.\n🟢 *Acme*, 1 Main St: moving.\nEvidence search is off.",
        [{"id": 7, "line": "🟢 *Acme*, 1 Main St: moving."}],
    )
    (post,) = h.slack.of("chat.postMessage")
    kinds = [b["type"] for b in post["blocks"]]
    assert kinds == ["section", "section", "actions", "section"]
    assert [e["action_id"] for e in post["blocks"][2]["elements"]] == ["radar_good", "radar_bad"]
