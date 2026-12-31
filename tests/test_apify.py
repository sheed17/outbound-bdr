"""The Apify client against a respx fake: every run is capped, cached and counted. No network."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from bdr.adapters.apify import (
    API,
    ApifyClient,
    ApifyFailed,
    ApifyUnsure,
    BudgetExceeded,
    FakeApify,
    spend_month,
    spend_today,
)
from bdr.config import Settings
from bdr.jobs import ServiceDown
from bdr.models import ApiCall, Job

TOKEN = "apify_api_test_token"
S = Settings(_env_file=None, apify_token=TOKEN)
NOW = datetime(2027, 1, 5, 18, tzinfo=UTC)  # Tuesday 10:00 PT
ACTOR = "account56~email-verifier"


def run_obj(status="SUCCEEDED", cost=0.004, run_id="run1"):
    return {"data": {"id": run_id, "status": status, "usageTotalUsd": cost, "defaultDatasetId": "ds1"}}


@pytest.fixture
def api():
    with respx.mock(assert_all_called=False) as mock:
        mock.start_run = mock.post(f"{API}/actors/{ACTOR}/runs").respond(201, json=run_obj())
        mock.poll = mock.get(f"{API}/actor-runs/run1").respond(json=run_obj())
        mock.items = mock.get(f"{API}/datasets/ds1/items").respond(
            json=[{"email": "a@x.test", "result": "ok"}]
        )
        yield mock


def client(session_factory, now=NOW, **settings):
    return ApifyClient(
        Settings(_env_file=None, apify_token=TOKEN, **settings), session_factory, clock=lambda: now
    )


def calls(session_factory):
    with session_factory() as s:
        return s.scalars(select(ApiCall).order_by(ApiCall.id)).all()


def test_every_run_sends_the_charge_cap_and_the_token_only_in_the_header(api, session_factory, caplog):
    got = client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    assert got == [{"email": "a@x.test", "result": "ok"}]
    start = api.start_run.calls[0].request
    assert start.url.params["maxTotalChargeUsd"] == "0.5"
    assert start.url.params["forcePermissionLevel"] == "LIMITED_PERMISSIONS"  # never full account access
    assert start.headers["Authorization"] == f"Bearer {TOKEN}"
    for c in api.calls:
        assert TOKEN not in str(c.request.url)
    assert TOKEN not in caplog.text
    (row,) = calls(session_factory)
    assert (row.actor, row.status, row.items, row.cost_usd) == (ACTOR, "succeeded", 1, 0.004)


def test_a_run_is_never_allowed_more_than_the_per_run_cap(api, session_factory):
    client(session_factory).run(ACTOR, {"emails": []}, max_usd=25)
    assert api.start_run.calls[0].request.url.params["maxTotalChargeUsd"] == "1.0"


def test_the_same_input_inside_the_cache_window_makes_no_second_call(api, session_factory):
    c = client(session_factory)
    first = c.run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5, cache_days=30)
    again = client(session_factory, now=NOW + timedelta(days=29)).run(
        ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5, cache_days=30
    )
    assert first == again and api.start_run.call_count == 1
    client(session_factory, now=NOW + timedelta(days=31)).run(
        ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5, cache_days=30
    )
    assert api.start_run.call_count == 2


def test_empty_results_are_never_cached(api, session_factory):
    api.items.respond(json=[])
    client(session_factory).run(ACTOR, {"emails": ["b@x.test"]}, max_usd=0.5, cache_days=30)
    client(session_factory).run(ACTOR, {"emails": ["b@x.test"]}, max_usd=0.5, cache_days=30)
    assert api.start_run.call_count == 2


def test_the_call_that_would_pass_the_daily_cap_raises_and_alerts_once(api, session_factory):
    api.poll.respond(json=run_obj(cost=0.9))
    api.start_run.respond(201, json=run_obj(cost=0.9))
    c = client(session_factory)
    for n in range(3):  # 3 x 0.9 = 2.7 spent; the next one, reserving 1.0, would pass $3
        c.run(ACTOR, {"emails": [f"{n}@x.test"]}, max_usd=1)
    for n in range(2):
        with pytest.raises(BudgetExceeded):
            c.run(ACTOR, {"emails": [f"more{n}@x.test"]}, max_usd=1)
    assert api.start_run.call_count == 3
    with session_factory() as s:
        assert round(spend_today(s, NOW), 2) == 2.7
        alerts = s.scalars(select(Job).where(Job.kind == "alert")).all()
    assert len(alerts) == 1 and "daily" in alerts[0].payload["text"]


def test_the_monthly_cap_holds_across_days(api, session_factory):
    api.poll.respond(json=run_obj(cost=0.8))
    api.start_run.respond(201, json=run_obj(cost=0.8))
    for day in range(3):  # $2.40 a day for 3 days = $7.20 against a $7 month
        c = client(session_factory, now=NOW + timedelta(days=day), apify_max_usd_per_month=7)
        for n in range(3):
            try:
                c.run(ACTOR, {"emails": [f"{day}-{n}@x.test"]}, max_usd=0.8)
            except BudgetExceeded:
                pass
    with session_factory() as s:
        assert spend_month(s, NOW + timedelta(days=2)) <= 7
        (alert,) = s.scalars(select(Job).where(Job.kind == "alert"))
    assert "monthly" in alert.payload["text"]


def test_a_timeout_polls_the_same_run_and_never_starts_a_second(api, session_factory):
    api.start_run.respond(201, json=run_obj(status="RUNNING"))
    api.poll.side_effect = [httpx.ReadTimeout("slow"), httpx.Response(200, json=run_obj(status="RUNNING")),
                            httpx.Response(200, json=run_obj())]  # fmt: skip
    got = client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    assert got and api.start_run.call_count == 1 and api.poll.call_count == 3


def test_a_start_that_times_out_is_never_started_again(api, session_factory):
    api.start_run.side_effect = httpx.ReadTimeout("slow")
    c = client(session_factory)
    with pytest.raises(ApifyUnsure):
        c.run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    with pytest.raises(ApifyUnsure):  # a retry: we can't tell if the first started, so a person checks
        c.run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    assert api.start_run.call_count == 1
    (row,) = calls(session_factory)
    assert row.status == "unsure" and row.cost_usd == 0.5  # counted at its cap until a person checks


def test_a_retry_after_a_crash_resumes_the_run_already_started(api, session_factory):
    api.start_run.respond(201, json=run_obj(status="RUNNING"))
    api.poll.side_effect = [httpx.ConnectError("worker died")] * 10
    with pytest.raises(ServiceDown):
        client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    api.poll.side_effect = None
    api.poll.respond(json=run_obj())
    assert client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    assert api.start_run.call_count == 1


def test_a_failed_run_is_counted_and_raised(api, session_factory):
    api.start_run.respond(201, json=run_obj(status="FAILED", cost=0.02))
    with pytest.raises(ApifyFailed):
        client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    (row,) = calls(session_factory)
    assert row.status == "failed" and row.cost_usd == 0.02


def test_apify_saying_the_account_is_over_its_limit_is_a_budget_stop(api, session_factory):
    api.start_run.respond(402, json={"error": {"type": "not-enough-usage-to-run-paid-actor"}})
    with pytest.raises(BudgetExceeded):
        client(session_factory).run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.5)
    with session_factory() as s:
        (alert,) = s.scalars(select(Job).where(Job.kind == "alert"))
    assert "out of credit" in alert.payload["text"] and calls(session_factory)[0].cost_usd == 0


def test_no_token_means_no_client():
    from bdr.adapters.apify import apify_for

    assert apify_for(Settings(_env_file=None), None) is None


def test_the_fake_answers_by_actor_and_records_each_call():
    fake = FakeApify({ACTOR: [{"email": "a@x.test", "result": "ok"}]})
    assert fake.run(ACTOR, {"emails": ["a@x.test"]}, max_usd=0.1) == [{"email": "a@x.test", "result": "ok"}]
    assert fake.run("other~actor", {}, max_usd=0.1) == []
    assert [c[0] for c in fake.calls] == [ACTOR, "other~actor"]
    assert json.dumps(fake.calls[0][1]) == '{"emails": ["a@x.test"]}'
