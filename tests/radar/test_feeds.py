"""The city feeds, against real records saved on 2026-12-30. No network."""

import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from bdr.jobs import ServiceDown
from bdr.models import RawRecord
from bdr.radar.feeds import (
    CKAN,
    DBI,
    SOCRATA,
    FeedShapeChanged,
    OfficeSignal,
    SanJosePermits,
    SfBusinesses,
    SfPermits,
    default_since,
    ingest,
    tenant_from,
)

TODAY = date(2026, 12, 30)
SINCE = date(2026, 12, 1)
PERMITS, BUSINESSES = f"{SOCRATA}/i98e-djp9.json", f"{SOCRATA}/g8m3-pdis.json"


def rows(name):
    return json.loads((Path(__file__).parent / "fixtures" / f"{name}.json").read_text())


@pytest.fixture
def city():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


def san_jose(mock, records, modified="2026-12-29T13:01:28.666"):
    ok = lambda result: httpx.Response(200, json={"success": True, "result": result})  # noqa: E731
    mock.get(url__startswith=f"{CKAN}/datastore_search").mock(
        side_effect=lambda req: ok({"records": records if "offset=0" in str(req.url) else []})
    )
    mock.get(url__startswith=f"{CKAN}/resource_show").mock(return_value=ok({"last_modified": modified}))


def test_the_default_window_is_14_days():
    assert default_since(TODAY) == date(2026, 12, 16)


def test_an_sf_permit_keeps_its_facts_and_never_invents_a_tenant(city):
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=rows("sf_permits")))
    s = next(x for x in SfPermits(today=TODAY).fetch(SINCE) if x.external_id == "202611020217")
    assert (s.kind, s.address, s.cost, s.event_date) == (
        "permit_issued",
        "135 Main St",
        800_000,
        date(2026, 12, 17),
    )
    assert s.company_name is None and s.description.startswith("ste 1900: ti")
    # the city's own permit page, which a person can read (relay 036), not the data link
    assert s.source_url == f"{DBI}?page=Permit&PermitNumber=202611020217"


def test_a_filed_permit_is_an_early_signal(city):
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=rows("sf_permits")))
    s = next(x for x in SfPermits(today=TODAY).fetch(SINCE) if x.external_id == "202612172045")
    assert (s.kind, s.event_date) == ("permit_filed", date(2026, 12, 17))


def test_each_permit_is_asked_for_once_and_only_changes_since_the_date(city):
    route = city.get(PERMITS).mock(return_value=httpx.Response(200, json=[]))
    SfPermits(today=TODAY).fetch(SINCE)
    where = route.calls[0].request.url.params["$where"]
    assert "primary_address_flag='Y'" in where and "status_date >= '2026-12-01" in where


def test_results_are_paged_past_1000_rows(city):
    one = rows("sf_permits")[0]
    many = [{**one, "permit_number": str(n)} for n in range(1500)]

    def page(request):
        start = int(request.url.params["$offset"])
        return httpx.Response(200, json=many[start : start + 1000])

    city.get(PERMITS).mock(side_effect=page)
    assert len(SfPermits(today=TODAY).fetch(SINCE)) == 1500


def test_a_business_is_judged_on_where_it_is_not_where_its_mail_goes(city):
    data = rows("sf_businesses")
    assert data[0]["mail_city"] == "Reno"
    city.get(BUSINESSES).mock(return_value=httpx.Response(200, json=data))
    s = SfBusinesses(today=TODAY).fetch(SINCE)[0]
    assert s.city == "San Francisco" and s.kind == "registered" and s.naics.startswith("54")


def test_missing_fields_become_none(city):
    row = {k: v for k, v in rows("sf_permits")[0].items() if k not in ("estimated_cost", "revised_cost")}
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=[row, *rows("sf_permits")[1:]]))
    assert SfPermits(today=TODAY).fetch(SINCE)[0].cost is None


def test_san_jose_keeps_commercial_permits_and_reads_the_tenant_from_the_record(city):
    home = {**rows("sj_permits")[0], "FOLDERDESC": "1 & 2 Family Detached Dwellings", "FOLDERRSN": "9"}
    san_jose(city, [*rows("sj_permits"), home])
    found = SanJosePermits(today=TODAY).fetch(date(2026, 11, 25))
    assert "9" not in {s.external_id for s in found}  # homes carry owners' names: never kept
    adobe = next(s for s in found if s.company_name == "ADOBE")
    assert (adobe.cost, adobe.city, adobe.existing_use) == (13_000_000, "San Jose", "Office")


@pytest.mark.parametrize(
    ("folder", "tenant"),
    [
        ("(STAR) KONICA (BEM100%) STE 470 OFFICE TI", "KONICA"),
        ("ADOBE (BEPM 100%) TENANT IMPROVEMENT ", "ADOBE"),
        ("BERLINER COHEN LLP (BE 100%) ILLUMINATED SIGN", "BERLINER COHEN LLP"),
        ("(STAR) MARKET READY (BEMP100%) SUITE 180 COMBINE SUITES", None),
        ("(STAR) (BEMP100%) MARKET-READY TI", None),
        ("(BEPM 100%) TENANT IMPROVEMENT ", None),
        ("SRP (BEMP100%) MENDOCINO FARMS TI #10", None),
        ("(E) R/SW-R", None),
        (None, None),
    ],
)
def test_the_tenant_is_only_what_the_record_names(folder, tenant):
    assert tenant_from(folder) == tenant


# ------------------------------------------------------------------ a feed that has gone wrong


def test_a_renamed_field_stops_the_feed(city):
    broken = [{("street" if k == "street_name" else k): v for k, v in r.items()} for r in rows("sf_permits")]
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=broken))
    with pytest.raises(FeedShapeChanged, match="street_name is missing from 5 of 5"):
        SfPermits(today=TODAY).fetch(SINCE)


def test_a_rejected_query_is_a_changed_feed_and_a_500_is_an_outage(city):
    city.get(PERMITS).mock(return_value=httpx.Response(400, text="No such column"))
    with pytest.raises(FeedShapeChanged, match="No such column"):
        SfPermits(today=TODAY).fetch(SINCE)
    city.get(PERMITS).mock(return_value=httpx.Response(503))
    with pytest.raises(ServiceDown):
        SfPermits(today=TODAY).fetch(SINCE)


def test_an_empty_or_stale_feed_is_suspect(city):
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=[]))
    empty = SfPermits(today=TODAY)
    assert empty.fetch(SINCE) == [] and empty.suspect == "no records at all"
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=rows("sf_permits")))
    old = SfPermits(today=date(2027, 1, 20))
    old.fetch(SINCE)
    assert old.suspect.startswith("last updated 2026-12-")
    san_jose(city, rows("sj_permits"), modified="2026-12-01T00:00:00")
    sj = SanJosePermits(today=TODAY)
    sj.fetch(SINCE)
    assert sj.suspect == "last updated 2026-12-01"


# ------------------------------------------------------------------ what is new


class Given:
    source, suspect = "sf_permits", None

    def __init__(self, *signals):
        self.signals = list(signals)

    def fetch(self, since):
        return self.signals


@pytest.fixture
def permit(city):
    city.get(PERMITS).mock(return_value=httpx.Response(200, json=rows("sf_permits")))
    return next(x for x in SfPermits(today=TODAY).fetch(SINCE) if x.external_id == "202612172045")


def test_the_same_records_again_return_nothing(db, permit):
    assert ingest(db, Given(permit), SINCE) == [permit]
    assert ingest(db, Given(permit), SINCE) == []


def test_a_permit_that_is_issued_is_news_again(db, permit):
    ingest(db, Given(permit), SINCE)
    issued = replace(permit, status="issued", kind="permit_issued", event_date=date(2026, 12, 29))
    assert ingest(db, Given(issued), SINCE) == [issued]
    assert db.scalar(select(RawRecord)).status == "issued"


def test_a_cancelled_permit_comes_back_as_dead_only_if_we_had_seen_it(db, permit):
    cancelled = replace(permit, status="cancelled")
    assert ingest(db, Given(cancelled), SINCE) == []  # never told anyone about it
    other = replace(permit, external_id="2")
    ingest(db, Given(other), SINCE)
    (gone,) = ingest(db, Given(replace(other, status="withdrawn")), SINCE)
    assert gone.dead


def test_an_old_start_date_new_to_the_feed_is_stored_but_not_returned(db, permit):
    old = replace(permit, event_date=date(2019, 5, 1))
    assert ingest(db, Given(old), SINCE) == []
    assert db.scalar(select(RawRecord)).event_date == date(2019, 5, 1)


def test_a_start_date_months_ahead_is_kept(db, permit):
    ahead = replace(permit, event_date=date(2027, 6, 1))
    assert ingest(db, Given(ahead), SINCE) == [ahead]


def test_the_command_prints_a_count_per_feed_and_survives_one_down(city):
    from bdr.cli import radar_fetch

    city.get(PERMITS).mock(return_value=httpx.Response(503))
    san_jose(city, rows("sj_permits"))
    out = radar_fetch(35, feeds=[SfPermits(today=TODAY), SanJosePermits(today=TODAY)], today=TODAY)
    assert "DOWN  sf_permits" in out and re.search(r"sj_permits: \d+ records", out)
    assert "ADOBE, 321 PARK AV, San Jose, $13,000,000" in out


# ------------------------------------------------------------------ radar-dedupe (relay 029)


def test_only_a_move_into_issued_or_dead_is_news(db, permit):
    filed = replace(permit, status="filed", kind="permit_filed")
    ingest(db, Given(filed), SINCE)
    assert ingest(db, Given(replace(filed, status="plancheck")), SINCE) == []  # a step, not news
    assert db.scalar(select(RawRecord)).status == "plancheck"  # still remembered
    issued = replace(filed, status="issued", kind="permit_issued")
    assert ingest(db, Given(issued), SINCE) == [issued]
    assert ingest(db, Given(replace(issued, status="complete")), SINCE) == []  # issued already
    (gone,) = ingest(db, Given(replace(issued, status="expired")), SINCE)
    assert gone.dead


def test_two_runs_at_once_never_fail_on_the_same_record(db, permit, monkeypatch):
    from bdr.radar import feeds

    ingest(db, Given(permit), SINCE)
    monkeypatch.setattr(feeds, "_known", lambda *a: {})  # the other run stored it after we looked
    assert ingest(db, Given(permit), SINCE) == []
    assert len(db.scalars(select(RawRecord)).all()) == 1


def test_the_command_uses_do_not_pitch_and_shows_hand_offs(city, monkeypatch):
    from bdr import cli

    class Feed:
        source, suspect = "given", None

        def __init__(self, *s):
            self.s = list(s)

        def fetch(self, since):
            return self.s

    base = dict(
        source="sf_businesses", kind="registered", address="1 Main St", city="San Francisco", zip=None,
        event_date=TODAY, description="", source_url="https://x", status="open",
    )  # fmt: skip
    keep = OfficeSignal(
        external_id="a", company_name="Ridgeline Labs Inc", owner_name="Ridgeline Labs Inc", **base
    )
    banned = OfficeSignal(external_id="b", company_name="Northlake Inc", owner_name="Northlake Inc", **base)
    school = OfficeSignal(
        external_id="c", company_name="Bay Prep Inc", owner_name="Bay Prep Inc", naics="6111", **base
    )
    monkeypatch.setattr(cli, "_do_not_pitch", lambda: ["Northlake"])
    out = cli.radar_fetch(14, feeds=[Feed(keep, banned, school)], today=TODAY)
    assert "Ridgeline Labs Inc" in out and "Northlake" not in out
    assert "For a person (1):" in out and "Bay Prep Inc: school" in out
