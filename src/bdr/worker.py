"""The worker process: polls the job table every 2 seconds. On SIGTERM it finishes its job and exits."""

import logging
import signal
import threading
from datetime import UTC, datetime, timedelta

from slack_sdk import WebClient
from sqlalchemy.orm import Session, sessionmaker

from bdr.adapters.chat import FakeChat, SlackChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.gmail import GmailMailer
from bdr.adapters.hubspot import HubSpotCrm
from bdr.adapters.mailer import FakeMailer
from bdr.agents.llm import Llm
from bdr.agents.reply_reader import ClaudeReplyReader
from bdr.agents.templates import load_templates
from bdr.agents.writer import ClaudeWriter
from bdr.company import load_company
from bdr.config import Settings, get_settings
from bdr.db import get_session_factory
from bdr.jobs import Handler, run_due_jobs
from bdr.memory.extract import ClaudeExtractor
from bdr.memory.jobs import memory_handlers
from bdr.outbound.schedule import ensure_outbound_schedule, outbound_handlers
from bdr.radar.digest import ensure_radar_schedule, radar_handlers, real_parts
from bdr.slack import chat_action_handlers
from bdr.weekly_job import ensure_results_schedule, results_handlers
from bdr.workflow import Workflow

log = logging.getLogger(__name__)
POLL_SECONDS = 2.0


def build_handlers(
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Handler]:
    """The real workflow with the Claude writer and reader. Cards go to Slack when SLACK_BOT_TOKEN is set,
    records to HubSpot when HUBSPOT_TOKEN is set, and email through Gmail when GMAIL_REFRESH_TOKENS is set
    (each refusing to start on a wrong account). Without Gmail tokens the mailer is a fake and no email
    leaves this process."""
    settings = settings or get_settings()
    if settings.mode != "proof":
        raise RuntimeError("Live mode needs the real adapters (plan 1, Tasks 7 to 9). Refusing to start.")
    if not settings.anthropic_api_key.get_secret_value():
        raise RuntimeError("ANTHROPIC_API_KEY is not set. Refusing to start.")
    factory = session_factory or get_session_factory()
    llm = Llm(factory, settings)
    templates = load_templates(settings.company)  # approved templates only
    writer = ClaudeWriter(llm, settings, templates)
    company = load_company(settings.company)
    reader = ClaudeReplyReader(llm, settings, templates, company)
    token = settings.slack_bot_token.get_secret_value()
    chat = SlackChat(WebClient(token=token), settings) if token else FakeChat()
    crm = HubSpotCrm(settings, company) if settings.hubspot_token.get_secret_value() else FakeCrm()
    gmail = settings.gmail_refresh_tokens.get_secret_value()
    mailer = GmailMailer(settings, company) if gmail else FakeMailer()
    calendar = calendar_for(settings, company, mailer, chat, now or datetime.now(UTC))
    wf = Workflow(factory, mailer, crm, chat, writer, reader, settings, calendar=calendar)
    wf.ensure_schedules(now)
    ensure_results_schedule(factory, settings, now)
    ensure_outbound_schedule(wf, settings, now)
    ensure_radar_schedule(factory, settings, now)
    return {
        **wf.handlers(),
        **chat_action_handlers(wf, chat),
        **results_handlers(factory, chat, settings),
        **memory_handlers(factory, ClaudeExtractor(llm, settings), settings),
        **outbound_handlers(wf, settings),
        **radar_handlers(factory, chat, settings, real_parts(llm, settings, company)),
    }


def calendar_for(settings, company, mailer, chat, now: datetime, client=None):
    """The account executive's calendar, if its sign-in allows it. Otherwise None: a person sets every
    meeting time, as before, and Slack says why once at startup."""
    if not company.account_executive or not hasattr(mailer, "_token"):
        return None
    from bdr.adapters.calendar import CalendarRefused, GoogleCalendar
    from bdr.adapters.mailer import MailRejected
    from bdr.jobs import ServiceDown

    allowed = settings.allowed_recipient_set if settings.mode == "proof" else None
    cal = GoogleCalendar(company.account_executive, mailer._token, allowed, client=client)
    try:
        cal.busy(now, now + timedelta(hours=1))
    except (CalendarRefused, MailRejected, ServiceDown) as e:
        log.warning("calendar booking is off: %s", type(e).__name__)
        chat.post_alert(
            f"Calendar booking is off: {company.account_executive}'s calendar can't be read ({e}). "
            "Meetings are booked by hand. To turn it on, run "
            f"`bdr.cli gmail-login {company.account_executive}`, allow the calendar, "
            "then copy the token to Railway."
        )
        return None
    return cal


def run_forever(stop: threading.Event, handlers: dict[str, Handler] | None = None) -> None:
    factory, handlers = get_session_factory(), handlers if handlers is not None else build_handlers()
    while not stop.is_set():
        run_due_jobs(factory, handlers, datetime.now(UTC), stop=stop.is_set)
        stop.wait(POLL_SECONDS)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("worker started")
    run_forever(stop)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
