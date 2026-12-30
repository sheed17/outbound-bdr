from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bdr import worker
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Contact, Job
from bdr.states import State

PT = ZoneInfo("America/Los_Angeles")
NOW = datetime(2027, 2, 9, 10, tzinfo=PT).astimezone(UTC)
S = Settings(_env_file=None, anthropic_api_key="test-placeholder")  # never used: no model is called


def _jobs(session_factory, kind):
    with session_factory() as s:
        return list(s.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)))


def test_worker_runs_the_real_workflow_on_fakes(session_factory):
    handlers = worker.build_handlers(session_factory, S, now=NOW)
    assert {"draft", "send", "classify", "follow_up", "nightly_check", "alert"} <= set(handlers)


def test_worker_uses_the_claude_writer_and_reader(session_factory, monkeypatch):
    from bdr.agents.reply_reader import ClaudeReplyReader
    from bdr.agents.writer import ClaudeWriter

    seen = {}
    real = worker.Workflow

    def capture(sf, mailer, crm, chat, writer, reader, settings, **kw):
        seen.update(writer=writer, reader=reader)
        return real(sf, mailer, crm, chat, writer, reader, settings, **kw)

    monkeypatch.setattr(worker, "Workflow", capture)
    worker.build_handlers(session_factory, S, now=NOW)
    assert isinstance(seen["writer"], ClaudeWriter) and isinstance(seen["reader"], ClaudeReplyReader)
    assert seen["writer"].settings.writer_model == "claude-opus-5-6"
    assert {t.id for t in seen["writer"].templates.templates} >= {"john-1a", "john-2a", "john-3a", "john-4a"}


def test_worker_refuses_to_start_without_a_model_key(session_factory):
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        worker.build_handlers(session_factory, Settings(_env_file=None, anthropic_api_key=""), now=NOW)


def test_nightly_check_is_scheduled_once(session_factory):
    worker.build_handlers(session_factory, S, now=NOW)
    worker.build_handlers(session_factory, S, now=NOW)
    (job,) = [j for j in _jobs(session_factory, "nightly_check") if j.status == "pending"]
    assert job.run_at == datetime(2027, 2, 10, 2, tzinfo=PT).astimezone(UTC)


def test_nightly_check_alerts_and_schedules_the_next_night(session_factory, db):
    from bdr.models import Company

    co = Company(name="Stuck", domain="stuck.test")
    db.add(co)
    db.flush()
    db.add(Contact(company_id=co.id, first_name="Pat", email="pat@stuck.test", state=State.WAITING, step=1))
    db.commit()
    handlers = worker.build_handlers(session_factory, S, now=NOW)
    night = datetime(2027, 2, 10, 2, 1, tzinfo=PT).astimezone(UTC)
    run_due_jobs(session_factory, handlers, night)
    nightly = _jobs(session_factory, "nightly_check")
    assert [j.status for j in nightly] == ["done", "pending"]
    assert nightly[1].run_at == datetime(2027, 2, 11, 2, tzinfo=PT).astimezone(UTC)
    alerts = [j for j in _jobs(session_factory, "alert")]
    assert alerts and "no next step" in alerts[0].payload["text"]
    run_due_jobs(session_factory, handlers, night + timedelta(minutes=1))
    assert all(j.status == "done" for j in _jobs(session_factory, "alert"))


def test_worker_refuses_live_mode_until_real_adapters_exist(session_factory):
    with pytest.raises(RuntimeError):
        worker.build_handlers(session_factory, Settings(_env_file=None, mode="live", company="acme"), now=NOW)


def test_worker_posts_to_slack_when_a_bot_token_is_set(session_factory, monkeypatch):
    from bdr.adapters.chat import SlackChat

    seen = {}
    real = worker.Workflow

    def capture(sf, mailer, crm, chat, writer, reader, settings, **kw):
        seen["chat"] = chat
        return real(sf, mailer, crm, chat, writer, reader, settings, **kw)

    monkeypatch.setattr(worker, "Workflow", capture)
    s = Settings(_env_file=None, anthropic_api_key="test-placeholder", slack_bot_token="xoxb-test")
    handlers = worker.build_handlers(session_factory, s, now=NOW)
    assert isinstance(seen["chat"], SlackChat) and "chat_action" in handlers


def test_worker_refuses_to_start_on_a_wrong_hubspot_account(session_factory):
    import respx

    from bdr.adapters.hubspot import API, HubSpotRefused

    s = Settings(_env_file=None, anthropic_api_key="test-placeholder", hubspot_token="t")
    with respx.mock(base_url=API) as mock:
        mock.get("/account-info/2026-09/details").respond(json={"portalId": 1, "accountType": "STANDARD"})
        with pytest.raises(HubSpotRefused):
            worker.build_handlers(session_factory, s, now=NOW)


def test_the_calendar_is_used_only_when_the_account_executives_sign_in_allows_it():
    import httpx
    import respx

    from bdr.adapters.calendar import API, GoogleCalendar
    from bdr.adapters.chat import FakeChat
    from bdr.company import load_company

    company, chat = load_company("demo"), FakeChat()
    mailer = type("Gmail", (), {"_token": lambda self, inbox: "access"})()
    with respx.mock() as mock:
        mock.post(f"{API}/freeBusy").respond(json={"calendars": {company.account_executive: {"busy": []}}})
        cal = worker.calendar_for(S, company, mailer, chat, NOW, client=httpx.Client())
    assert isinstance(cal, GoogleCalendar) and not chat.alerts
    with respx.mock() as mock:
        mock.post(f"{API}/freeBusy").respond(403, json={"error": {"message": "insufficient scopes"}})
        assert worker.calendar_for(S, company, mailer, chat, NOW, client=httpx.Client()) is None
    assert "gmail-login rasheed@trydeskpour.work" in chat.alerts[0]
    assert worker.calendar_for(S, company, object(), chat, NOW) is None  # the fake mailer: no calendar
