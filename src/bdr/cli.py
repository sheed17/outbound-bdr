"""Commands. `hubspot-setup` prepares the HubSpot test account.
`gmail-login <inbox>` signs one sending inbox in (on a laptop); `gmail-check` checks every listed inbox.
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


def gmail_check(settings: Settings | None = None, http=None) -> str:
    """Each listed inbox has a token that signs in as that inbox, on the company's sender domains and never
    on a protected one."""
    from bdr.adapters.gmail import GmailMailer
    from bdr.company import load_company

    settings = settings or get_settings()
    company = load_company(settings.company)
    GmailMailer(settings, company, client=http)  # refuses on any problem
    lines = [f"ok  {i.email}  (up to {i.daily_limit} emails a day)" for i in company.sending_inboxes]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bdr")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="start a test contact; the worker drafts email 1 and posts the card")
    d.add_argument("--email", required=True)
    sub.add_parser("hubspot-setup", help="create this project's HubSpot fields and pipeline; print the IDs")
    g = sub.add_parser(
        "gmail-login", help="sign one sending inbox in; saves its token to .env, never prints it"
    )
    g.add_argument("inbox")
    sub.add_parser("gmail-check", help="check that every sending inbox signs in and is on our domains")
    args = parser.parse_args(argv)
    if args.command == "demo":
        print(demo(args.email))
    elif args.command == "hubspot-setup":
        print(hubspot_setup())
    elif args.command == "gmail-login":
        from bdr.company import load_company
        from bdr.gmail_login import login

        settings = get_settings()
        if load_company(settings.company).inbox(args.inbox) is None:
            sys.exit(f"{args.inbox} is not under sending_inboxes in companies/{settings.company}.yaml.")
        print(login(settings, args.inbox))
    elif args.command == "gmail-check":
        from bdr.adapters.gmail import GmailRefused

        try:
            print(gmail_check())
        except GmailRefused as e:
            sys.exit(f"Problem: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
