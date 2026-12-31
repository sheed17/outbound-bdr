from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from bdr.company import load_company
from bdr.config import Settings
from bdr.models import Company, Suppression
from bdr.outbound.intake import LeadIn, add_lead, import_list
from bdr.outbound.tables import Lead

S = Settings(_env_file=None, allowed_recipients="dana@test.com,sam@test.com,lee@test.com")
CO = load_company("demo")


def lead_in(**kw):
    facts = {
        "company_name": "Northlake",
        "domain": "northlake.test",
        "first_name": "Dana",
        "title": "Office Manager",
        "decision": "qualified",
        "source": "radar",
    }
    return LeadIn(**{**facts, **kw})


def count(db):
    return db.scalar(select(func.count()).select_from(Lead))


def test_adding_the_same_lead_twice_makes_one_row(db):
    first = add_lead(db, lead_in())
    again = add_lead(db, lead_in(email="Dana@Test.com ", email_status="ok"))
    assert first.id == again.id and count(db) == 1
    assert again.email == "dana@test.com" and again.title == "Office Manager"


def test_the_same_email_under_another_company_spelling_is_one_lead(db):
    first = add_lead(db, lead_in(email="dana@test.com"))
    again = lead_in(company_name="Northlake Inc", domain=None, email="dana@test.com")
    assert add_lead(db, again).id == first.id


def test_one_name_with_two_websites_is_two_companies(db):
    add_lead(db, lead_in())
    add_lead(db, lead_in(domain="northlake.example"))
    assert count(db) == 2


def test_a_started_lead_never_changes(db):
    lead = add_lead(db, lead_in())
    lead.status = "started"
    assert add_lead(db, lead_in(title="CEO")).title == "Office Manager"


def test_a_dropped_lead_returns_only_with_something_new(db):
    lead = add_lead(db, lead_in(decision="potential_dq"))
    lead.status, lead.why = "dropped", "not_a_fit"
    assert add_lead(db, lead_in(decision="potential_dq")).status == "dropped"
    newer = lead_in(decision="potential_dq", trigger_kind="new_office", trigger_date=date(2027, 2, 1))
    assert add_lead(db, newer).status == "new"


def test_a_stop_by_phone_is_never_undone_by_a_new_trigger(db):
    lead = add_lead(db, lead_in())
    lead.status, lead.why = "dropped", "stop by phone"
    assert add_lead(db, lead_in(trigger_kind="new_office", trigger_date=date(2027, 2, 1))).status == "dropped"


def test_research_never_turns_someone_who_came_to_us_into_a_cold_lead(db):
    add_lead(db, lead_in(source="hand", decision="verify_on_call"))
    assert add_lead(db, lead_in(source="radar")).source == "hand"


def test_a_bad_email_is_refused():
    with pytest.raises(ValidationError):
        lead_in(email="not an email")


def test_an_import_reports_where_every_row_went(db):
    db.add(Company(name="Owned Co", domain="owned.test", bdr="Rasheed Samady"))
    db.add(Suppression(value="sam@test.com", scope="email"))
    db.flush()
    good = {
        "title": "Office Manager",
        "bay_area_employees": "60",
        "work_style": "in_office",
        "email_status": "ok",
    }
    rows = [
        {"company_name": "Ready", "first_name": "Dana", "email": "dana@test.com", **good},
        {"company_name": "Tiny", "bay_area_employees": 10},
        {"company_name": "Huge", "bay_area_employees": 251},
        {"company_name": "Owned Co", "domain": "owned.test"},
        {"company_name": "Stopped", "first_name": "Sam", "email": "sam@test.com", **good},
        {"company_name": "Unknown"},
        {"company_name": ""},
        {"company_name": "Odd", "bay_area_employees": "many"},
    ]
    r = import_list(db, rows, "event-list", "U1", S, CO)
    assert (r.ready, r.too_small, r.too_large, r.owned, r.blocked, r.needs_research) == (1, 1, 1, 1, 1, 1)
    assert len(r.unmatched) == 2
    assert db.scalar(select(func.count()).where(Lead.status == "started")) == 0  # nothing starts here


def test_an_imported_list_cannot_claim_the_people_came_to_us(db):
    with pytest.raises(ValueError):
        import_list(db, [], "hand", "U1", S, CO)
