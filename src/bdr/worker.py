"""The worker process: polls the job table every 2 seconds. On SIGTERM it finishes its job and exits."""

import logging
import signal
import threading
from datetime import UTC, datetime

from bdr.db import get_session_factory
from bdr.jobs import Handler, run_due_jobs

log = logging.getLogger(__name__)
POLL_SECONDS = 2.0


def build_handlers() -> dict[str, Handler]:
    return {}  # filled in when the workflow is wired to real services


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
