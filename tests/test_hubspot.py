"""HubSpot adapter against a respx fake of the 2026-09 API. No test reaches the network."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
import respx

from bdr.adapters.hubspot import API, FORBIDDEN_PROPERTIES, HubSpotCrm, HubSpotRefused, setup
from bdr.company import load_company
from bdr.config import Settings
from bdr.jobs import ServiceDown

PORTAL = "123456"
S = Settings(_env_file=None, hubspot_token="test-token", hubspot_portal_id=PORTAL)
ACCOUNT = f"{API}/account-info/2026-09/details"


def profile():
    co = load_company("demo")
    return co.model_copy(
        update={
            "hubspot": co.hubspot.model_copy(
                update={
                    "pipeline_id": "pipe-1",
                    "discovery_stage_id": "stage-disc",
                    "bdr_owner_id": "own-bdr",
                    "ae_owner_id": "own-ae",
                    "contact_lead_source": "Outbound BDR",
                }
            )
        }
    )


def contact(**kw):
    base = dict(
        id=7,
        first_name="Dana",
        last_name="Reyes",
        title="Office Manager",
        email="dana@test.com",
        phone="+14155550100",
        hubspot_id="hs-7",
        company_id=1,
    )
    return SimpleNamespace(**{**base, **kw})


COMPANY = SimpleNamespace(id=1, name="Northlake", city="San Francisco", domain="northlake.test")


@pytest.fixture
def hs():
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get("/account-info/2026-09/details").respond(
            json={"portalId": int(PORTAL), "accountType": "DEVELOPER_TEST", "timeZone": "US/Eastern"}
        )
        mock.get(url__regex=r".*/contacts/[^/?]+%40[^/?]+(\?.*)?$", name="contact_owner").respond(404)
        yield mock


def crm(**kw):
    return HubSpotCrm(S, profile(), sleep=lambda s: None, **kw)


def bodies(mock) -> list[dict]:
    return [json.loads(c.request.content) for c in mock.calls if c.request.content]


# ------------------------------------------------------------------ the startup check


@pytest.mark.parametrize(
    "info,why",
    [
        ({"portalId": 40006815, "accountType": "DEVELOPER_TEST"}, "protected"),
        ({"portalId": 40006815, "accountType": "STANDARD"}, "protected"),
        ({"portalId": int(PORTAL), "accountType": "STANDARD"}, "developer test account"),
        ({"portalId": 999, "accountType": "DEVELOPER_TEST"}, "HUBSPOT_PORTAL_ID"),
    ],
)
def test_proof_mode_refuses_any_account_but_our_test_account(info, why):
    with respx.mock(base_url=API) as mock:
        mock.get("/account-info/2026-09/details").respond(json=info)
        with pytest.raises(HubSpotRefused, match=why):
            crm()


def test_brewbirds_portal_is_refused_even_when_the_config_names_it():
    s = Settings(_env_file=None, hubspot_token="t", hubspot_portal_id="40006815")
    with respx.mock(base_url=API) as mock:
        mock.get("/account-info/2026-09/details").respond(
            json={"portalId": 40006815, "accountType": "DEVELOPER_TEST"}
        )
        with pytest.raises(HubSpotRefused, match="protected"):
            HubSpotCrm(s, profile())


def test_missing_protected_list_refuses(hs, monkeypatch):
    import bdr.adapters.hubspot as mod

    monkeypatch.setattr(mod, "PROTECTED_FILE", mod.PROTECTED_FILE.with_name("nope.yaml"))
    with pytest.raises(HubSpotRefused, match="protected"):
        crm()


def test_no_token_refuses():
    with pytest.raises(HubSpotRefused, match="HUBSPOT_TOKEN"):
        HubSpotCrm(Settings(_env_file=None, hubspot_token=""), profile())


def test_the_token_is_sent_as_a_bearer_header_and_never_in_the_url(hs):
    crm()
    req = hs.calls[0].request
    assert req.headers["authorization"] == "Bearer test-token"
    assert "test-token" not in str(req.url)


# ------------------------------------------------------------------ contacts


def test_contact_upsert_matches_on_email(hs):
    route = hs.post("/crm/objects/2026-09/contacts/batch/upsert").respond(
        json={"status": "COMPLETE", "results": [{"id": "hs-55", "new": True}]}
    )
    assert crm().upsert_contact(contact(email="Dana@Test.com"), COMPANY) == "hs-55"
    (inp,) = json.loads(route.calls[0].request.content)["inputs"]
    assert inp["idProperty"] == "email" and inp["id"] == "dana@test.com"
    p = inp["properties"]
    assert (p["firstname"], p["lastname"], p["jobtitle"], p["company"]) == (
        "Dana",
        "Reyes",
        "Office Manager",
        "Northlake",
    )
    assert p["lead_source"] == "Outbound BDR"


# ------------------------------------------------------------------ call tasks


def test_call_task_subject_type_owner_and_contact(hs):
    route = hs.post("/crm/objects/2026-09/tasks").respond(json={"id": "task-1"})
    due = datetime(2027, 2, 10, 17, tzinfo=UTC)
    tid = crm().create_call_task(
        contact(),
        "Asked about the tasting.",
        due,
        key="call_task:3",
        reason="interested_reply",
        company=COMPANY,
    )
    assert tid == "task-1"
    body = json.loads(route.calls[0].request.content)
    p = body["properties"]
    assert p["hs_task_subject"] == "Call - Interested reply - Northlake"
    assert (p["hs_task_type"], p["hs_task_status"]) == ("CALL", "NOT_STARTED")
    assert p["hs_timestamp"] == "2027-02-10T17:00:00.000Z"
    assert p["hubspot_owner_id"] == "own-bdr" and p["bdr_ref"] == "call_task:3"
    assert p["hs_task_body"] == "Asked about the tasting."
    (assoc,) = body["associations"]
    assert assoc["to"]["id"] == "hs-7"
    assert assoc["types"] == [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 204}]


def test_find_call_task_searches_by_our_key(hs):
    route = hs.post("/crm/objects/2026-09/tasks/search").respond(
        json={"total": 1, "results": [{"id": "task-9"}]}
    )
    assert crm().find_call_task("call_task:3") == "task-9"
    (f,) = json.loads(route.calls[0].request.content)["filterGroups"][0]["filters"]
    assert f == {"propertyName": "bdr_ref", "operator": "EQ", "value": "call_task:3"}


def test_find_call_task_returns_none_when_absent(hs):
    hs.post("/crm/objects/2026-09/tasks/search").respond(json={"total": 0, "results": []})
    assert crm().find_call_task("call_task:3") is None


def test_contact_without_hubspot_id_is_upserted_first(hs):
    hs.post("/crm/objects/2026-09/contacts/batch/upsert").respond(json={"results": [{"id": "hs-88"}]})
    route = hs.post("/crm/objects/2026-09/tasks").respond(json={"id": "task-2"})
    crm().create_call_task(contact(hubspot_id=None), "", datetime(2027, 2, 10, tzinfo=UTC), company=COMPANY)
    assert json.loads(route.calls[0].request.content)["associations"][0]["to"]["id"] == "hs-88"


# ------------------------------------------------------------------ email log


def test_sent_email_is_logged_on_the_contact(hs):
    route = hs.post("/crm/objects/2026-09/emails").respond(json={"id": "em-1"})
    m = SimpleNamespace(
        id=4,
        subject="Northlake, Deskpour",
        body="Hey Dana,\n\nCongrats on the new space.",
        direction="out",
        sent_at=datetime(2027, 2, 9, 18, tzinfo=UTC),
        created_at=datetime(2027, 2, 9, 17, tzinfo=UTC),
    )
    crm().log_email(contact(), m)
    body = json.loads(route.calls[0].request.content)
    p = body["properties"]
    assert (p["hs_email_direction"], p["hs_email_status"]) == ("EMAIL", "SENT")
    assert p["hs_email_subject"] == "Northlake, Deskpour" and "Congrats" in p["hs_email_text"]
    assert p["hs_timestamp"] == "2027-02-09T18:00:00.000Z"
    assert body["associations"][0]["types"][0]["associationTypeId"] == 198


def test_a_reply_is_logged_as_incoming(hs):
    route = hs.post("/crm/objects/2026-09/emails").respond(json={"id": "em-2"})
    m = SimpleNamespace(
        id=5,
        subject=None,
        body="Sounds good",
        direction="in",
        sent_at=None,
        created_at=datetime(2027, 2, 9, tzinfo=UTC),
    )
    crm().log_email(contact(), m)
    assert json.loads(route.calls[0].request.content)["properties"]["hs_email_direction"] == "INCOMING_EMAIL"


# ------------------------------------------------------------------ deal and meeting


def test_deal_name_stage_source_brewers_close_date_and_meeting(hs):
    hs.post("/crm/objects/2026-09/deals/search").respond(json={"total": 0, "results": []})
    hs.post("/crm/objects/2026-09/meetings/search").respond(json={"total": 0, "results": []})
    deals = hs.post("/crm/objects/2026-09/deals").respond(json={"id": "deal-1"})
    meetings = hs.post("/crm/objects/2026-09/meetings").respond(json={"id": "meet-1"})
    starts = datetime(2027, 2, 17, 18, tzinfo=UTC)  # Wednesday 10:00 Pacific
    now = datetime(2027, 2, 9, 19, tzinfo=UTC)
    did = crm(clock=lambda: now).create_deal_and_meeting(
        contact(), COMPANY, starts, "notes here", key="crm_deal:7:1"
    )
    assert did == "deal-1"
    deal = json.loads(deals.calls[0].request.content)
    p = deal["properties"]
    assert p["dealname"] == "Northlake - San Francisco, Feb 2027"
    assert (p["pipeline"], p["dealstage"]) == ("pipe-1", "stage-disc")
    assert (p["deal_source"], p["number_of_brewers"]) == ("BDR", "1")
    assert p["closedate"] == "2027-02-28T17:00:00.000Z"  # noon on Feb 28 in the account's Eastern time
    assert p["hubspot_owner_id"] == "own-ae" and p["demo_notes"] == "notes here"
    assert p["bdr_ref"] == "crm_deal:7:1"
    assert deal["associations"][0]["types"][0]["associationTypeId"] == 3
    meet = json.loads(meetings.calls[0].request.content)
    mp = meet["properties"]
    assert mp["hs_timestamp"] == mp["hs_meeting_start_time"] == "2027-02-17T18:00:00.000Z"
    assert mp["hs_meeting_end_time"] == "2027-02-17T18:30:00.000Z"
    assert mp["hubspot_owner_id"] == "own-bdr" and mp["hs_meeting_outcome"] == "SCHEDULED"
    assert meet["associations"][0]["types"][0]["associationTypeId"] == 200


def test_close_date_is_the_last_day_of_the_booking_month_in_pacific(hs):
    hs.post("/crm/objects/2026-09/deals/search").respond(json={"total": 0, "results": []})
    hs.post("/crm/objects/2026-09/meetings/search").respond(json={"total": 0, "results": []})
    deals = hs.post("/crm/objects/2026-09/deals").respond(json={"id": "deal-1"})
    hs.post("/crm/objects/2026-09/meetings").respond(json={"id": "meet-1"})
    now = datetime(2027, 3, 1, 5, tzinfo=UTC)  # still Feb 28 in Pacific
    crm(clock=lambda: now).create_deal_and_meeting(contact(), COMPANY, now, "", key="k")
    p = json.loads(deals.calls[0].request.content)["properties"]
    assert p["closedate"].startswith("2027-02-28") and p["dealname"].endswith("Feb 2027")


@pytest.mark.parametrize(
    "tz", ["US/Eastern", "US/Pacific", "America/Chicago", "Pacific/Honolulu", None, "Not/AZone"]
)
def test_close_date_reads_as_the_intended_day_in_the_account_time_zone(tz):
    from zoneinfo import ZoneInfo

    with respx.mock(base_url=API) as mock:
        info = {"portalId": int(PORTAL), "accountType": "DEVELOPER_TEST"}
        if tz:
            info["timeZone"] = tz
        mock.get("/account-info/2026-09/details").respond(json=info)
        mock.post(url__regex=r".*/search$").respond(json={"total": 0, "results": []})
        deals = mock.post("/crm/objects/2026-09/deals").respond(json={"id": "d"})
        mock.post("/crm/objects/2026-09/meetings").respond(json={"id": "m"})
        now = datetime(2026, 12, 30, 6, tzinfo=UTC)  # Dec 29 in Pacific
        crm(clock=lambda: now).create_deal_and_meeting(contact(), COMPANY, now, "", key="k")
    stored = json.loads(deals.calls[0].request.content)["properties"]["closedate"]
    shown = datetime.fromisoformat(stored.replace("Z", "+00:00"))
    for viewer in ("US/Eastern", "US/Pacific", "Pacific/Honolulu", tz if tz and tz != "Not/AZone" else "UTC"):
        assert shown.astimezone(ZoneInfo(viewer)).date().isoformat() == "2026-12-31", viewer


def test_task_and_meeting_times_are_the_exact_moment(hs):
    tasks = hs.post("/crm/objects/2026-09/tasks").respond(json={"id": "t"})
    hs.post(url__regex=r".*/search$").respond(json={"total": 0, "results": []})
    hs.post("/crm/objects/2026-09/deals").respond(json={"id": "d"})
    meetings = hs.post("/crm/objects/2026-09/meetings").respond(json={"id": "m"})
    ten_pacific = datetime(2027, 2, 10, 18, tzinfo=UTC)
    c = crm()
    c.create_call_task(contact(), "", ten_pacific, key="k", reason="follow_up", company=COMPANY)
    c.create_deal_and_meeting(contact(), COMPANY, ten_pacific, "", key="k2")
    assert (
        json.loads(tasks.calls[0].request.content)["properties"]["hs_timestamp"] == "2027-02-10T18:00:00.000Z"
    )
    mp = json.loads(meetings.calls[0].request.content)["properties"]
    assert mp["hs_meeting_start_time"] == "2027-02-10T18:00:00.000Z"


def test_a_retry_after_a_timeout_makes_one_deal_and_one_meeting(hs):
    hs.post("/crm/objects/2026-09/deals/search").respond(json={"total": 1, "results": [{"id": "deal-1"}]})
    hs.post("/crm/objects/2026-09/meetings/search").respond(json={"total": 1, "results": [{"id": "meet-1"}]})
    deals = hs.post("/crm/objects/2026-09/deals").respond(json={"id": "deal-2"})
    meetings = hs.post("/crm/objects/2026-09/meetings").respond(json={"id": "meet-2"})
    did = crm().create_deal_and_meeting(contact(), COMPANY, datetime(2027, 2, 17, tzinfo=UTC), "", key="k")
    assert did == "deal-1" and not deals.called and not meetings.called


# ------------------------------------------------------------------ forbidden fields, retries


def test_no_request_ever_carries_a_forbidden_field(hs):
    hs.post("/crm/objects/2026-09/contacts/batch/upsert").respond(json={"results": [{"id": "hs-1"}]})
    hs.post(url__regex=r".*/search$").respond(json={"total": 0, "results": []})
    hs.post(url__regex=r".*/crm/objects/2026-09/(tasks|emails|deals|meetings)$").respond(json={"id": "x"})
    c = crm()
    when = datetime(2027, 2, 10, tzinfo=UTC)
    c.upsert_contact(contact(), COMPANY)
    c.create_call_task(contact(), "b", when, key="k", reason="follow_up", company=COMPANY)
    msg = SimpleNamespace(id=1, subject="s", body="b", direction="out", sent_at=when, created_at=when)
    c.log_email(contact(), msg)
    c.create_deal_and_meeting(contact(), COMPANY, when, "n", key="k2")
    sent = json.dumps(bodies(hs))
    assert not [f for f in FORBIDDEN_PROPERTIES if f'"{f}"' in sent]


def test_a_forbidden_field_is_refused_before_sending(hs):
    c = crm()
    with pytest.raises(ValueError, match="hs_lead_status"):
        c._call("POST", "/crm/objects/2026-09/contacts", json={"properties": {"hs_lead_status": "NEW"}})
    assert len(hs.calls) == 1  # only the startup check


def test_429_is_retried(hs):
    route = hs.post("/crm/objects/2026-09/tasks/search").mock(
        side_effect=[
            httpx.Response(429, json={"errorType": "RATE_LIMIT"}),
            httpx.Response(429, json={"errorType": "RATE_LIMIT"}),
            httpx.Response(200, json={"total": 0, "results": []}),
        ]
    )
    waits = []
    c = HubSpotCrm(S, profile(), sleep=waits.append)
    assert c.find_call_task("k") is None
    assert route.call_count == 3 and len(waits) == 2


def test_endless_429_or_5xx_is_a_service_outage(hs):
    hs.post("/crm/objects/2026-09/tasks/search").respond(503)
    with pytest.raises(ServiceDown):
        crm().find_call_task("k")


def test_a_clear_4xx_error_is_raised_with_hubspots_message(hs):
    hs.post("/crm/objects/2026-09/tasks/search").respond(
        400, json={"message": "Property bdr_ref does not exist"}
    )
    with pytest.raises(RuntimeError, match="bdr_ref does not exist"):
        crm().find_call_task("k")


# ------------------------------------------------------------------ hubspot-setup


def test_setup_creates_missing_fields_and_the_pipeline_once(hs):
    hs.get(url__regex=r".*/crm/properties/2026-09/\w+/\w+$").respond(404)
    props = hs.post(url__regex=r".*/crm/properties/2026-09/\w+$").respond(json={"name": "x"})
    hs.get("/crm/pipelines/2026-09/deals").respond(json={"results": []})
    pipe = hs.post("/crm/pipelines/2026-09/deals").respond(
        json={
            "id": "pipe-9",
            "stages": [{"id": "st-1", "label": "Discovery"}, {"id": "st-2", "label": "Demo"}],
        }
    )
    hs.get("/crm/owners/2026-09").respond(
        json={"results": [{"id": "own-1", "email": "me@test.com", "firstName": "Rasheed", "lastName": "S"}]}
    )
    out = setup(crm())
    made = {
        (c.request.url.path.rsplit("/", 1)[1], json.loads(c.request.content)["name"]) for c in props.calls
    }
    assert {
        ("contacts", "lead_source"),
        ("deals", "deal_source"),
        ("deals", "number_of_brewers"),
        ("deals", "demo_notes"),
        ("deals", "bdr_ref"),
        ("tasks", "bdr_ref"),
        ("meetings", "bdr_ref"),
    } <= made
    groups = {
        c.request.url.path.rsplit("/", 1)[1]: json.loads(c.request.content)["groupName"] for c in props.calls
    }
    assert groups == {
        "contacts": "contactinformation",
        "deals": "dealinformation",
        "tasks": "taskinformation",
        "meetings": "meeting",
    }
    stages = [s["label"] for s in json.loads(pipe.calls[0].request.content)["stages"]]
    assert stages[0] == "Discovery" and "Closed Won" in stages and "Closed Lost" in stages
    assert 'pipeline_id: "pipe-9"' in out and 'discovery_stage_id: "st-1"' in out
    assert "own-1" in out and 'portal_id: "123456"' in out


def test_setup_keeps_existing_fields_and_pipeline(hs):
    hs.get(url__regex=r".*/crm/properties/2026-09/\w+/\w+$").respond(json={"name": "exists"})
    props = hs.post(url__regex=r".*/crm/properties/2026-09/\w+$").respond(json={})
    hs.get("/crm/pipelines/2026-09/deals").respond(
        json={
            "results": [
                {"id": "pipe-9", "label": "BDR Proof", "stages": [{"id": "st-1", "label": "Discovery"}]}
            ]
        }
    )
    pipe = hs.post("/crm/pipelines/2026-09/deals").respond(json={})
    hs.get("/crm/owners/2026-09").respond(json={"results": []})
    out = setup(crm())
    assert not props.called and not pipe.called and 'pipeline_id: "pipe-9"' in out


# ------------------------------------------------------------------ credit, owner, company, tasks (016, 017)


def test_the_deal_is_created_with_the_bdr_and_alfs_part_in_the_same_call(hs):
    from bdr.adapters.crm import Credit

    hs.post(url__regex=r".*/search$").respond(json={"total": 0, "results": []})
    deals = hs.post("/crm/objects/2026-09/deals").respond(json={"id": "deal-1"})
    hs.post("/crm/objects/2026-09/meetings").respond(json={"id": "meet-1"})
    co = SimpleNamespace(**{**vars(COMPANY), "hubspot_id": "co-9"})
    credit = Credit(bdr="Rasheed Samady", bdr_owner_id="own-bdr", trigger="new_office: opening on Howard St.")
    crm().create_deal_and_meeting(
        contact(), co, datetime(2027, 2, 17, 18, tzinfo=UTC), "n", key="k", credit=credit
    )
    body = json.loads(deals.calls[0].request.content)
    p = body["properties"]
    assert (p["bdr"], p["alf_sourced"], p["alf_trigger"]) == (
        "Rasheed Samady",
        "true",
        "new_office: opening on Howard St.",
    )
    assert p["deal_source"] == "BDR" and "amount" not in p  # HubSpot works out the amount itself
    kinds = {(a["to"]["id"], a["types"][0]["associationTypeId"]) for a in body["associations"]}
    assert kinds == {("hs-7", 3), ("co-9", 5)}  # the contact, and the company as primary


def test_a_new_contact_gets_the_bdr_as_owner(hs):
    route = hs.post("/crm/objects/2026-09/contacts/batch/upsert").respond(json={"results": [{"id": "hs-55"}]})
    crm().upsert_contact(contact(), COMPANY)
    (inp,) = json.loads(route.calls[0].request.content)["inputs"]
    assert inp["properties"]["hubspot_owner_id"] == "own-bdr"


def test_a_contact_someone_already_owns_keeps_its_owner(hs):
    hs.routes["contact_owner"].respond(json={"id": "hs-55", "properties": {"hubspot_owner_id": "own-henry"}})
    route = hs.post("/crm/objects/2026-09/contacts/batch/upsert").respond(json={"results": [{"id": "hs-55"}]})
    crm().upsert_contact(contact(), COMPANY)
    (inp,) = json.loads(route.calls[0].request.content)["inputs"]
    assert "hubspot_owner_id" not in inp["properties"]


def test_the_contact_is_linked_to_its_company_as_primary(hs):
    hs.post("/crm/objects/2026-09/companies/search").respond(json={"total": 0, "results": []})
    made = hs.post("/crm/objects/2026-09/companies").respond(json={"id": "co-9"})
    link = hs.put("/crm/objects/2026-09/contacts/hs-7/associations/companies/co-9").respond(json={})
    assert crm().link_company("hs-7", COMPANY) == "co-9"
    p = json.loads(made.calls[0].request.content)["properties"]
    assert (p["name"], p["domain"], p["city"], p["hubspot_owner_id"]) == (
        "Northlake",
        "northlake.test",
        "San Francisco",
        "own-bdr",
    )
    assert json.loads(link.calls[0].request.content) == [
        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 1}
    ]


def test_an_existing_company_is_found_by_domain_not_made_again(hs):
    hs.post("/crm/objects/2026-09/companies/search").respond(json={"total": 1, "results": [{"id": "co-1"}]})
    made = hs.post("/crm/objects/2026-09/companies")
    hs.put("/crm/objects/2026-09/contacts/hs-7/associations/companies/co-1").respond(json={})
    assert crm().link_company("hs-7", COMPANY) == "co-1" and not made.called


def test_a_booked_call_task_is_marked_completed(hs):
    route = hs.patch("/crm/objects/2026-09/tasks/task-1").respond(json={"id": "task-1"})
    crm().complete_call_task("task-1")
    assert json.loads(route.calls[0].request.content) == {"properties": {"hs_task_status": "COMPLETED"}}


def test_setup_makes_the_credit_fields_with_the_bdrs_as_choices(hs):
    hs.get(url__regex=r".*/crm/properties/2026-09/\w+/\w+$").respond(404)
    props = hs.post(url__regex=r".*/crm/properties/2026-09/\w+$").respond(json={"name": "x"})
    hs.get("/crm/pipelines/2026-09/deals").respond(
        json={"results": [{"id": "p", "label": "BDR Proof", "stages": [{"id": "s", "label": "Discovery"}]}]}
    )
    hs.get("/crm/owners/2026-09").respond(json={"results": []})
    setup(crm())
    made = {json.loads(c.request.content)["name"]: json.loads(c.request.content) for c in props.calls}
    assert [o["value"] for o in made["bdr"]["options"]] == ["Rasheed Samady"]
    assert made["alf_sourced"]["type"] == "bool" and made["alf_trigger"]["type"] == "string"


def test_a_moved_or_finished_meeting_updates_the_one_already_made(hs):
    search = hs.post("/crm/objects/2026-09/meetings/search").respond(
        json={"total": 1, "results": [{"id": "meet-1"}]}
    )
    patch = hs.patch("/crm/objects/2026-09/meetings/meet-1").respond(json={"id": "meet-1"})
    crm().update_meeting("crm_deal:1:1", datetime(2027, 2, 11, 18, tzinfo=UTC), "NO_SHOW")
    assert "crm_deal:1:1:meeting" in search.calls[0].request.content.decode()
    assert json.loads(patch.calls[0].request.content)["properties"] == {
        "hs_timestamp": "2027-02-11T18:00:00.000Z",
        "hs_meeting_start_time": "2027-02-11T18:00:00.000Z",
        "hs_meeting_end_time": "2027-02-11T18:30:00.000Z",
        "hs_meeting_outcome": "NO_SHOW",
    }


def test_a_meeting_hubspot_cannot_find_is_never_made_again(hs):
    hs.post("/crm/objects/2026-09/meetings/search").respond(json={"total": 0, "results": []})
    with pytest.raises(RuntimeError, match="no meeting"):
        crm().update_meeting("crm_deal:1:1", datetime(2027, 2, 11, 18, tzinfo=UTC), "COMPLETED")


# ------------------------------------------------------------------ permissions (relay 031)


def test_every_permission_present_means_no_problems(hs):
    from bdr.adapters.hubspot import permission_problems

    hs.post(url__regex=r".*/crm/objects/2026-09/\w+/search$").respond(json={"results": []})
    hs.patch(url__regex=r".*/crm/objects/2026-09/\w+/0$").respond(404)
    assert permission_problems(crm()) == []
    patched = [c.request for c in hs.calls if c.request.method == "PATCH"]
    assert patched and all(r.url.path.endswith("/0") for r in patched)  # a record that can't exist


def test_a_missing_permission_is_named_in_plain_words(hs):
    from bdr.adapters.hubspot import permission_problems

    emails = hs.post(url__regex=r".*/emails/search$").respond(403)
    hs.post(url__regex=r".*/companies/search$").respond(403, json={"message": "missing scopes"})
    hs.post(url__regex=r".*/crm/objects/2026-09/\w+/search$").respond(json={"results": []})
    hs.patch(url__regex=r".*/companies/0$").respond(403)
    hs.patch(url__regex=r".*/crm/objects/2026-09/\w+/0$").respond(404)
    assert permission_problems(crm()) == [
        "can't read companies (add crm.objects.companies.read)",
        "can't write companies (add crm.objects.companies.write)",
    ]
    assert not emails.called  # emails are only logged, never searched


def test_setup_says_which_permission_is_missing(hs):
    hs.post(url__regex=r".*/companies/search$").respond(403)
    hs.post(url__regex=r".*/crm/objects/2026-09/\w+/search$").respond(json={"results": []})
    hs.patch(url__regex=r".*/crm/objects/2026-09/\w+/0$").respond(404)
    hs.get(url__regex=r".*/crm/properties/.*").respond(json={"name": "x"})
    pipe = {"id": "pipe-1", "label": "BDR Proof", "stages": [{"id": "s", "label": "Discovery"}]}
    hs.get(url__regex=r".*/crm/pipelines/.*").respond(json={"results": [pipe]})
    hs.get(url__regex=r".*/crm/owners/.*").respond(json={"results": []})
    out = setup(crm())
    assert out.startswith("# MISSING PERMISSION: can't read companies (add crm.objects.companies.read)")


def test_a_deal_made_before_the_company_link_gets_its_primary_company(hs):
    put = hs.put("/crm/objects/2026-09/deals/d-1/associations/companies/co-9").respond(json={})
    crm().link_deal_company("d-1", "co-9")
    assert json.loads(put.calls[0].request.content) == [
        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 5}
    ]


# ------------------------------------------------------------------ opt-outs show in HubSpot (relay 038)


def _opted(**kw):
    from types import SimpleNamespace

    contact = SimpleNamespace(email="dana@test.com", hubspot_id="501", first_name="Dana", last_name="", **kw)
    reply = SimpleNamespace(
        id=9, direction="in", subject="Re: coffee", body="Please stop emailing me.",
        sent_at=None, created_at=datetime(2027, 1, 5, 18, tzinfo=UTC),
    )  # fmt: skip
    return contact, reply


def test_an_opt_out_logs_their_reply_adds_a_note_and_sets_alfs_field(hs):
    hs.get("/crm/objects/2026-09/contacts/501").respond(json={"id": "501", "properties": {}})
    email = hs.post("/crm/objects/2026-09/emails").respond(json={"id": "e1"})
    note = hs.post("/crm/objects/2026-09/notes").respond(json={"id": "n1"})
    patch = hs.patch("/crm/objects/2026-09/contacts/501").respond(json={"id": "501"})
    contact, reply = _opted()
    crm().mark_opted_out(contact, reply, datetime(2027, 1, 5, 18, tzinfo=UTC))
    logged = json.loads(email.calls[0].request.content)
    assert logged["properties"]["hs_email_direction"] == "INCOMING_EMAIL"
    assert logged["properties"]["hs_email_text"] == "Please stop emailing me."
    made = json.loads(note.calls[0].request.content)
    assert made["properties"]["hs_note_body"] == "Opted out of email on Jan 5, 2027. Do not email."
    assert made["associations"][0]["types"][0]["associationTypeId"] == 202
    assert json.loads(patch.calls[0].request.content) == {"properties": {"alf_email_opt_out": "true"}}


def test_an_opt_out_already_marked_is_not_noted_twice(hs):
    hs.get("/crm/objects/2026-09/contacts/501").respond(
        json={"id": "501", "properties": {"alf_email_opt_out": "true"}}
    )
    note = hs.post("/crm/objects/2026-09/notes").respond(json={"id": "n1"})
    contact, reply = _opted()
    crm().mark_opted_out(contact, reply, datetime(2027, 1, 5, 18, tzinfo=UTC))
    assert not note.called


def test_setup_creates_the_opt_out_field_and_checks_note_permission():
    from bdr.adapters.hubspot import FIELDS, PERMISSIONS

    assert ("contacts", "alf_email_opt_out") in {(f[0], f[1]) for f in FIELDS}
    assert PERMISSIONS["notes"] == ("write",)
