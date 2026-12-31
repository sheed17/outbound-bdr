"""Which city records are worth a look, and which are the same move. Real wording from the feeds."""

from datetime import date

import pytest

from bdr.radar.feeds import OfficeSignal
from bdr.radar.filter import is_candidate, merge, normal_name, normal_street, score, suite_of


def permit(**kw):
    base = dict(
        source="sf_permits",
        external_id="1",
        kind="permit_issued",
        company_name=None,
        address="135 Main St",
        city="San Francisco",
        zip="94105",
        event_date=date(2026, 12, 17),
        description="ste 1900: ti - removal of non-structural partitions",
        source_url="https://x",
        cost=800_000,
        existing_use="office",
        proposed_use="office",
        status="issued",
    )
    return OfficeSignal(**{**base, **kw})


def business(**kw):
    base = dict(
        source="sf_businesses",
        external_id="b1",
        kind="registered",
        company_name="Calgary Street Technology Inc.",
        owner_name="Calgary Street Technology Inc.",
        address="135 Main St Ste 1900",
        description="",
        cost=None,
        existing_use=None,
        proposed_use=None,
        naics="541511",
        status="open",
    )
    return permit(**{**base, **kw})


@pytest.mark.parametrize(
    ("signal", "why"),
    [
        (permit(proposed_use="apartments"), "becoming apartments"),
        (permit(status="withdrawn"), "withdrawn"),
        (permit(status="expired"), "expired"),
        (permit(cost=49_999), "under $50,000"),
        (permit(city="Sacramento"), "outside the Bay Area"),
        (permit(description="re-roof in kind"), "building upkeep"),
        (permit(description="22/fl- ref 202604229900- mep work"), "building upkeep"),
        (permit(description="(E 100%) ILLUMINATED SIGNS"), "building upkeep"),
        (
            permit(
                existing_use=None, proposed_use=None, description="unit 307: new kitchen. new home office."
            ),
            "a home",
        ),
        (permit(existing_use="Restaurant", proposed_use=None), "not an office: restaurant"),
        (
            permit(existing_use="warehouse", proposed_use=None, description="new loading dock"),
            "nothing says office",
        ),
        (business(naics="722511"), "restaurant"),
        (business(naics="448140"), "retail"),
        (business(naics="812112"), "salon or personal care"),
        (business(naics="721199"), "short-term lodging"),
        (business(owner_name="Jordan Example"), "registered under a personal name"),
        (business(naics="611691"), "person: school"),
        (business(naics="622110"), "person: health care"),
        (business(naics="311811"), "person: food company"),
    ],
)
def test_each_drop_says_why(signal, why):
    assert is_candidate(signal) == (False, why)


@pytest.mark.parametrize(
    "signal",
    [
        permit(),
        permit(cost=None),  # unknown is not small
        permit(description="t.i. with new hvac and sprinklers"),  # upkeep words inside a real build-out
        permit(existing_use="R & D Lab", proposed_use=None, description="ALTERA TENANT IMPROVEMENT"),
        business(),
    ],
)
def test_real_office_work_is_kept(signal):
    assert is_candidate(signal)[0]


def test_coffee_companies_and_partners_are_never_pitched():
    s = business(company_name="Example Roasters, LLC")
    assert is_candidate(s, ["Example Roasters"]) == (False, "on the do-not-pitch list")


def test_company_names_match_whatever_the_legal_form():
    assert normal_name("Acme, Inc.") == normal_name("ACME INC") == "acme"
    assert normal_name("Co") == "co"  # never stripped to nothing


@pytest.mark.parametrize(
    ("text", "suite"),
    [
        ("ste 1900: ti", "1900"),
        ("Suite 300", "300"),
        ("1 Main St # B", "b"),
        ("ste: 905", "905"),
        ("22/fl- ref", "fl22"),
        ("34th flr: interior", "fl34"),
        ("6/f: full floor", "fl6"),
        ("level 40: tenant", "fl40"),
        ("l15: interior", "fl15"),
        ("interior ti", None),
    ],
)
def test_suites_and_floors_are_read_from_how_the_city_writes_them(text, suite):
    assert suite_of(permit(address="1 Main St", description=text)) == suite


def test_streets_match_across_the_two_cities_spelling():
    assert normal_street("101 02nd Street") == normal_street("101 2nd St")
    assert normal_street("321 PARK AV") == normal_street("321 Park Avenue")


def test_a_permit_and_a_registration_for_one_suite_are_one_move_with_both_sources():
    (c,) = merge([permit(), business()])
    assert c.company_name == "Calgary Street Technology Inc."  # the permit had no tenant
    assert c.sources == {"sf_permits", "sf_businesses"} and len(c.signals) == 2


def test_two_suites_in_one_tower_are_two_moves():
    assert len(merge([permit(), permit(external_id="2", description="ste 2700: ti")])) == 2


def test_a_permit_with_no_suite_never_merges_by_address():
    assert len(merge([permit(description="office ti"), business(address="135 Main St")])) == 2


def test_the_same_company_in_two_cities_is_two_moves():
    a = business(address="1 A St")
    assert len(merge([a, business(external_id="b2", address="2 B St", city="San Jose")])) == 2


def test_a_later_record_joins_a_move_we_already_have():
    known = merge([permit()])
    (c,) = merge([business()], recent=known)
    assert len(c.signals) == 2
    assert len(merge([permit()], recent=known)[0].signals) == 1  # the same record is not counted twice


def test_a_record_that_links_two_moves_joins_all_three():
    named = permit(
        external_id="9", company_name="Calgary Street Technology", description="ste 5: ti", address="9 X St"
    )
    (c,) = merge([permit(), named, business()])
    assert len(c.signals) == 3


def test_a_mail_drop_is_only_a_registration_and_only_in_its_own_suite():
    drop = ["1 Sansome St Ste 1400"]
    (c,) = merge([business(address="1 Sansome Street Suite 1400")], shared_addresses=drop)
    assert c.registration_only
    (c,) = merge([business(address="1 Sansome St Ste 3800")], shared_addresses=drop)
    assert not c.registration_only


@pytest.mark.parametrize(
    ("signals", "points"),
    [
        ([permit()], 5),  # issued 3, over $250,000 2
        ([permit(cost=13_000_000)], 6),  # issued 3, over $1,000,000 3
        ([permit(), business()], 8),  # issued 3, cost 2, two sources 2, office industry 1
        ([permit(kind="permit_filed", cost=None)], 2),
        ([business(naics="238000")], 1),
        ([permit(kind="lease_news", source="news", cost=None)], 5),
    ],
)
def test_scores(signals, points):
    assert score(signals) == points


def test_the_best_comes_first():
    small = permit(external_id="2", cost=60_000, description="ste 2: ti")
    assert [c.score for c in merge([small, permit()])] == [5, 3]


# ------------------------------------------------------------------ radar-dedupe (relay 029)


def test_a_permit_filed_then_issued_is_one_move_even_with_no_name_or_suite():
    filed = permit(
        external_id="P9", kind="permit_filed", status="filed", address="100 Market St",
        description="tenant improvement for office",
    )  # fmt: skip
    first = merge([filed])
    issued = permit(
        external_id="P9", kind="permit_issued", status="issued", address="100 Market St",
        description="tenant improvement for office",
    )  # fmt: skip
    (one,) = merge([issued], recent=first)
    assert [s.kind for s in one.signals] == ["permit_issued"]


@pytest.mark.parametrize(
    "city",
    ["St. Helena", "ST HELENA", "Mt View", "Mt. View", "So San Francisco", "S. San Francisco", "Alamo",
     "Kentfield", "El Sobrante", "Moffett Field"],
)  # fmt: skip
def test_bay_area_cities_written_short_or_unincorporated_are_kept(city):
    assert is_candidate(business(city=city))[1] != "outside the Bay Area"


def test_a_city_outside_the_bay_area_is_still_dropped():
    assert is_candidate(business(city="Sacramento")) == (False, "outside the Bay Area")


def test_an_explicit_new_office_beats_a_retail_use():
    s = permit(
        existing_use="retail sales", proposed_use=None, description="tenant improvement for new office"
    )
    assert is_candidate(s) == (True, "office permit")
    plain = permit(existing_use="retail sales", proposed_use=None, description="replace storefront glazing")
    assert is_candidate(plain)[0] is False


def test_do_not_pitch_domains_are_left_for_when_the_domain_is_known():
    from bdr.radar.filter import on_do_not_pitch

    assert on_do_not_pitch("Calgary Street Technology", None, ["calgary street technology inc"])
    assert on_do_not_pitch(None, "www.calgary.io", ["calgary.io"])
    assert not on_do_not_pitch("Calgary", "calgary.com", ["calgary.io"])
