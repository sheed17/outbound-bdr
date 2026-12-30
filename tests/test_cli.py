from datetime import date

import pytest
from sqlalchemy import select

from bdr import cli
from bdr.config import Settings
from bdr.models import Contact, Job, Trigger

S = Settings(_env_file=None, allowed_recipients="me@test.com")


def test_demo_refuses_an_address_outside_allowed_recipients(session_factory, db):
    with pytest.raises(SystemExit, match="ALLOWED_RECIPIENTS"):
        cli.demo("stranger@example.com", S, session_factory)
    assert db.scalars(select(Contact)).all() == []


def test_demo_creates_dana_at_northlake_with_a_new_office_trigger(session_factory, db):
    cli.demo("Me@Test.com", S, session_factory, today=date(2027, 2, 9))
    (c,) = db.scalars(select(Contact)).all()
    (t,) = db.scalars(select(Trigger)).all()
    assert (c.first_name, c.email, t.kind) == ("Dana", "me@test.com", "new_office")
    assert t.expires_on > date(2027, 2, 9)
    assert [j.kind for j in db.scalars(select(Job).order_by(Job.id))] == ["crm_upsert", "draft"]


def test_demo_twice_with_one_inbox_is_refused(session_factory):
    cli.demo("me@test.com", S, session_factory)
    with pytest.raises(SystemExit, match="already a contact"):
        cli.demo("me@test.com", S, session_factory)


def test_hubspot_setup_refuses_without_a_token():
    from bdr.adapters.hubspot import HubSpotRefused

    with pytest.raises(HubSpotRefused, match="HUBSPOT_TOKEN"):
        cli.hubspot_setup(Settings(_env_file=None, hubspot_token=""))
