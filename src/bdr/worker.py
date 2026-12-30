"""The worker process: polls the job table every 2 seconds. On SIGTERM it finishes its job and exits."""

import logging
import signal
import threading
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer
from bdr.agents.reply_reader import FakeReader
from bdr.agents.writer import FakeWriter
from bdr.config import Settings, get_settings
from bdr.db import get_session_factory
from bdr.jobs import Handler, run_due_jobs
from bdr.workflow import Workflow

log = logging.getLogger(__name__)
POLL_SECONDS = 2.0


def build_handlers(
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Handler]:
    """The real workflow on fake services. Real Slack, HubSpot, Smartlead and Claude come in Tasks 6 to 9."""
    settings = settings or get_settings()
    if settings.mode != "proof":
        raise RuntimeError("Live mode needs the real adapters (plan 1, Tasks 6 to 9). Refusing to start.")
    factory = session_factory or get_session_factory()
    wf = Workflow(factory, FakeMailer(), FakeCrm(), FakeChat(), FakeWriter(), FakeReader(), settings)
    wf.ensure_schedules(now)
    return wf.handlers()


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
