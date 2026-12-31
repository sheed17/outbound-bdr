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


# ------------------------------------------------------------------ demo-reset

S2 = Settings(_env_file=None, allowed_recipients="me@test.com,me+stop@test.com")


def _demo_with_history(db, session_factory, email):
    from bdr.models import AgentRun, Approval, CallTask, ExternalRef, Message

    cli.demo(email, S2, session_factory)
    c = db.scalar(select(Contact).where(Contact.email == email))
    m = Message(contact_id=c.id, direction="out", step=1, status="sent", subject="s", body="b")
    db.add(m)
    db.flush()
    t = CallTask(contact_id=c.id, reason="email_1", due_at=m.created_at)
    db.add_all([Approval(message_id=m.id, decision="approved", decided_by="U1"), t])
    db.add(AgentRun(agent="writer", model="m", input={}, output={}, contact_id=c.id))
    db.flush()
    db.add_all(
        [
            ExternalRef(key=f"crm_deal:{c.id}:1", external_id="d1"),
            ExternalRef(key=f"call_task:{t.id}", external_id="t1"),
            Job(kind="crm_call_task", payload={"contact_id": c.id, "task_id": t.id}),
            Job(kind="send", payload={"message_id": m.id}),
        ]
    )
    db.commit()
    return c.id


def _counts(db):
    from bdr.models import AgentRun, Approval, CallTask, Company, ExternalRef, Message, Suppression

    tables = (Company, Contact, Trigger, Message, Approval, CallTask, AgentRun, ExternalRef, Job, Suppression)
    return {t.__tablename__: len(db.scalars(select(t)).all()) for t in tables}


def test_demo_reset_dry_run_lists_what_it_would_delete_and_deletes_nothing(session_factory, db):
    _demo_with_history(db, session_factory, "me@test.com")
    before = _counts(db)
    out = cli.demo_reset(S2, session_factory)
    assert "Would delete" in out and "1 contact" in out and "me@test.com" in out
    db.expire_all()
    assert _counts(db) == before


def test_demo_reset_clears_only_demo_records_and_keeps_suppressions(session_factory, db):
    from datetime import UTC, datetime

    from bdr.models import Company, Meeting, Suppression

    _demo_with_history(db, session_factory, "me@test.com")
    cid = db.scalar(select(Contact.id))
    db.add(Meeting(contact_id=cid, sequence_no=1, starts_at=datetime(2027, 2, 11, 18, tzinfo=UTC)))
    other = Company(name="Real Co", domain="real.example")
    db.add(other)
    db.flush()
    db.add(Contact(company_id=other.id, first_name="Pat", email="pat@real.example"))
    db.add(Suppression(value="me+stop@test.com", scope="email", reason="unsubscribe"))
    db.add(Job(kind="alert", payload={"text": "keep me"}))
    db.commit()
    out = cli.demo_reset(S2, session_factory, yes=True)
    assert "Deleted" in out and "Suppressions kept: 1" in out
    db.expire_all()
    left = _counts(db)
    assert left["contacts"] == 1 and left["companies"] == 1 and left["suppressions"] == 1
    assert all(left[t] == 0 for t in ("triggers", "messages", "approvals", "call_tasks", "agent_runs"))
    assert left["external_refs"] == 0
    assert [j.kind for j in db.scalars(select(Job))] == ["alert"]


def test_demo_reset_can_clear_one_address_only(session_factory, db):
    _demo_with_history(db, session_factory, "me@test.com")
    cli.demo("me+stop@test.com", S2, session_factory)
    cli.demo_reset(S2, session_factory, emails=["me@test.com"], yes=True)
    db.expire_all()
    assert [c.email for c in db.scalars(select(Contact))] == ["me+stop@test.com"]


def test_demo_reset_waits_while_an_email_may_be_going_out(session_factory, db):
    from bdr.models import Message

    cid = _demo_with_history(db, session_factory, "me@test.com")
    db.add(Message(contact_id=cid, direction="out", step=2, status="sending", subject="s", body="b"))
    db.commit()
    with pytest.raises(SystemExit, match="being sent"):
        cli.demo_reset(S2, session_factory, yes=True)


def test_demo_reset_refuses_in_live_mode(session_factory):
    live = Settings.model_construct(**{**S2.model_dump(), "mode": "live", "company": "brewbird"})
    with pytest.raises(SystemExit, match="proof mode"):
        cli.demo_reset(live, session_factory, yes=True)


def test_the_unsubscribe_step_uses_its_own_throwaway_contact(session_factory, db):
    cli.demo("me@test.com", S2, session_factory)
    cli.demo("me+stop@test.com", S2, session_factory)
    a, b = db.scalars(select(Contact).order_by(Contact.id)).all()
    assert a.email != b.email and a.company_id != b.company_id


# ------------------------------------------------------------------ demo-preflight

OK = {
    "Slack": lambda: "bot ok",
    "HubSpot": lambda: "portal 1",
    "Gmail": lambda: "2 inboxes",
    "Claude": lambda: "ok",
}
TRIAL = Settings(
    _env_file=None, allowed_recipients="me@test.com,me+stop@test.com", gmail_trial_ends="2027-01-12"
)


def test_preflight_passes_when_everything_answers(session_factory):
    ok, out = cli.demo_preflight(["me@test.com"], TRIAL, session_factory, OK, today=date(2027, 1, 5))
    assert ok and "FAIL" not in out and "7 trial days left" in out


def test_preflight_fails_when_a_service_does_not_answer(session_factory):
    def down():
        raise RuntimeError("HubSpot unreachable")

    ok, out = cli.demo_preflight(
        ["me@test.com"], TRIAL, session_factory, {**OK, "HubSpot": down}, today=date(2027, 1, 5)
    )
    assert not ok and "FAIL  HubSpot: HubSpot unreachable" in out


def test_preflight_names_a_suppressed_inbox(session_factory, db):
    from bdr.models import Suppression

    db.add(Suppression(value="me+stop@test.com", scope="email", reason="unsubscribe"))
    db.commit()
    ok, out = cli.demo_preflight(
        ["me@test.com", "me+stop@test.com"], TRIAL, session_factory, OK, today=date(2027, 1, 5)
    )
    assert not ok and "FAIL  me+stop@test.com is suppressed" in out and "ok  me@test.com" in out


def test_preflight_refuses_an_address_outside_allowed_recipients_or_already_a_contact(session_factory):
    cli.demo("me@test.com", TRIAL, session_factory)
    ok, out = cli.demo_preflight(
        ["me@test.com", "x@else.com"], TRIAL, session_factory, OK, today=date(2027, 1, 5)
    )
    assert not ok and "already a contact" in out and "not in ALLOWED_RECIPIENTS" in out


@pytest.mark.parametrize(
    ("today", "trial", "expected"),
    [(date(2027, 1, 11), "2027-01-12", "1 trial day left"), (date(2027, 1, 5), None, "GMAIL_TRIAL_ENDS")],
)
def test_preflight_needs_two_trial_days(session_factory, today, trial, expected):
    s = Settings(_env_file=None, allowed_recipients="me@test.com", gmail_trial_ends=trial)
    ok, out = cli.demo_preflight(["me@test.com"], s, session_factory, OK, today=today)
    assert not ok and expected in out
