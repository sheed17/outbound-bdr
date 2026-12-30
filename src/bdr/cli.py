"""Commands. `hubspot-setup` prepares the HubSpot test account.
`demo --email <inbox>` creates Dana at Northlake with a new-office trigger and starts her.
The worker then drafts email 1 with the real writer and posts the approval card."""

import argparse
import sys
from datetime import date, timedelta

from sqlalchemy import func, select

from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer
from bdr.agents.reply_reader import FakeReader
from bdr.agents.writer import FakeWriter
from bdr.config import Settings, get_settings
from bdr.db import get_session_factory
from bdr.models import Company, Contact, Trigger
from bdr.workflow import Workflow


def demo(
    email: str, settings: Settings | None = None, session_factory=None, today: date | None = None
) -> str:
    settings = settings or get_settings()
    factory = session_factory or get_session_factory()
    email, today = email.strip().lower(), today or date.today()
    if email not in settings.allowed_recipient_set:
        raise SystemExit(f"{email} is not in ALLOWED_RECIPIENTS. Add it there first.")
    with factory.begin() as s:
        if s.scalar(select(Contact.id).where(func.lower(Contact.email) == email)):
            raise SystemExit(f"{email} is already a contact. Use another test inbox.")
        co = Company(name="Northlake", domain=email.split("@")[1], city="San Francisco")
        s.add(co)
        s.flush()
        s.add(
            Trigger(
                company_id=co.id,
                kind="new_office",
                summary="Northlake is moving its San Francisco team into a new office on Howard St.",
                occurred_on=today - timedelta(days=3),
                expires_on=today + timedelta(days=60),
            )
        )
        c = Contact(
            company_id=co.id,
            first_name="Dana",
            last_name="Reyes",
            title="Office Manager",
            email=email,
            phone="+14155550100",
        )
        s.add(c)
        s.flush()
        cid = c.id
    # start() only records jobs; the worker does the drafting and posting with the real services.
    wf = Workflow(factory, FakeMailer(), FakeCrm(), FakeChat(), FakeWriter(), FakeReader(), settings)
    if not wf.start(cid):
        raise SystemExit("The contact could not be started. Check the alerts in Slack.")
    return f"Started Dana at Northlake ({email}). The worker will post the draft to Slack shortly."


def hubspot_setup(settings: Settings | None = None) -> str:
    """Safe to run again: existing fields and the pipeline are kept. Paste the printed block into
    companies/<COMPANY>.yaml and commit it."""
    from bdr.adapters.hubspot import HubSpotCrm, setup
    from bdr.company import load_company

    settings = settings or get_settings()
    return setup(HubSpotCrm(settings, load_company(settings.company)))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bdr")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="start a test contact; the worker drafts email 1 and posts the card")
    d.add_argument("--email", required=True)
    sub.add_parser("hubspot-setup", help="create this project's HubSpot fields and pipeline; print the IDs")
    args = parser.parse_args(argv)
    if args.command == "demo":
        print(demo(args.email))
    elif args.command == "hubspot-setup":
        print(hubspot_setup())


if __name__ == "__main__":
    main(sys.argv[1:])
