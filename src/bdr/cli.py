"""Commands. `hubspot-setup` prepares the HubSpot test account.
`gmail-login <inbox>` signs one sending inbox in (on a laptop); `gmail-check` checks every listed inbox.
`demo --email <inbox>` creates Dana at Northlake with a new-office trigger and starts her.
The worker then drafts email 1 with the real writer and posts the approval card.
`demo-reset` lists (and with --yes deletes) the test contacts and everything about them; suppressions stay.
`demo-preflight --email <inbox>` checks the services, the test inboxes and the trial before a run."""

import argparse
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select

from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer
from bdr.agents.reply_reader import FakeReader
from bdr.agents.writer import FakeWriter
from bdr.clock import PT
from bdr.config import Settings, get_settings
from bdr.db import get_session_factory
from bdr.models import (
    AgentRun,
    Approval,
    CallTask,
    Company,
    Contact,
    ExternalRef,
    Job,
    Meeting,
    Message,
    Suppression,
    Trigger,
)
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


def demo_reset(
    settings: Settings | None = None,
    session_factory=None,
    emails: Iterable[str] | None = None,
    yes: bool = False,
) -> str:
    """Test contacts are the ones at ALLOWED_RECIPIENTS addresses (or just `emails`). Deletes them with their
    company (when nobody else works there), triggers, emails, approvals, call tasks, model runs, jobs and
    HubSpot links. Suppressions always stay: an unsubscribe is permanent. HubSpot itself is not touched."""
    settings = settings or get_settings()
    if settings.mode != "proof":
        raise SystemExit("demo-reset runs only in proof mode.")
    factory = session_factory or get_session_factory()
    wanted = {e.strip().lower() for e in emails} if emails else settings.allowed_recipient_set
    if not wanted <= settings.allowed_recipient_set:
        raise SystemExit("demo-reset only clears addresses in ALLOWED_RECIPIENTS.")
    with factory.begin() as s:
        contacts = s.scalars(select(Contact).where(func.lower(Contact.email).in_(wanted))).all()
        cids = [c.id for c in contacts]
        mids = s.scalars(select(Message.id).where(Message.contact_id.in_(cids))).all()
        if s.scalar(select(exists().where(Message.id.in_(mids), Message.status == "sending"))):
            raise SystemExit("An email to a test contact is being sent right now. Try again in a minute.")
        tids = s.scalars(select(CallTask.id).where(CallTask.contact_id.in_(cids))).all()
        coids = {c.company_id for c in contacts}
        shared = set(
            s.scalars(select(Contact.company_id).where(Contact.company_id.in_(coids), ~Contact.id.in_(cids)))
        )
        coids -= shared
        jobs = or_(
            Job.payload["contact_id"].as_integer().in_(cids),
            Job.payload["message_id"].as_integer().in_(mids),
            Job.payload["task_id"].as_integer().in_(tids),
        )
        refs = or_(
            *(ExternalRef.key.like(f"crm_deal:{c}:%") for c in cids),
            *(ExternalRef.key.like(f"calendar:{c}:%") for c in cids),
            ExternalRef.key.in_([f"call_task:{t}" for t in tids]),
        )
        plan = [
            ("job", delete(Job).where(jobs)),
            ("HubSpot link", delete(ExternalRef).where(refs)),
            ("approval", delete(Approval).where(Approval.message_id.in_(mids))),
            ("email", delete(Message).where(Message.id.in_(mids))),
            ("meeting", delete(Meeting).where(Meeting.contact_id.in_(cids))),
            ("call task", delete(CallTask).where(CallTask.id.in_(tids))),
            ("model run", delete(AgentRun).where(AgentRun.contact_id.in_(cids))),
            ("contact", delete(Contact).where(Contact.id.in_(cids))),
            ("trigger", delete(Trigger).where(Trigger.company_id.in_(coids))),
            ("company", delete(Company).where(Company.id.in_(coids))),
        ]
        counted = [
            (name, s.scalar(select(func.count()).select_from(q.table).where(q.whereclause)))
            for name, q in plan
        ]
        if yes:
            for _, q in plan:
                s.execute(q)
        kept = s.scalar(select(func.count()).select_from(Suppression))
    who = ", ".join(sorted(c.email for c in contacts)) or "nobody"
    lines = [f"{'Deleted' if yes else 'Would delete'} (contacts: {who}):"]
    plural = {"company": "companies"}
    lines += [f"  {n} {name if n == 1 else plural.get(name, name + 's')}" for name, n in counted]
    lines.append(f"Suppressions kept: {kept}. HubSpot records are not touched.")
    if not yes:
        lines.append("Nothing was deleted. Run again with --yes to delete.")
    return "\n".join(lines)


TRIAL_DAYS_NEEDED = 2


def _service_checks(settings: Settings) -> dict[str, Callable[[], str]]:
    """Each check signs in to one real service and changes nothing."""

    def slack() -> str:
        from slack_sdk import WebClient

        token = settings.slack_bot_token.get_secret_value()
        if not token:
            raise RuntimeError("SLACK_BOT_TOKEN is not set")
        return f"signed in as {WebClient(token=token).auth_test()['user']}"

    def hubspot() -> str:
        from bdr.adapters.hubspot import HubSpotCrm, permission_problems
        from bdr.company import load_company

        crm = HubSpotCrm(settings, load_company(settings.company))
        if problems := permission_problems(crm):
            raise RuntimeError(f"portal {crm.portal_id}, but " + "; ".join(problems))
        return f"portal {crm.portal_id}, every permission there"

    def gmail() -> str:
        from bdr.adapters.gmail import GmailMailer
        from bdr.company import load_company

        if not settings.gmail_refresh_tokens.get_secret_value():
            raise RuntimeError("GMAIL_REFRESH_TOKENS is not set")
        company = load_company(settings.company)
        mailer = GmailMailer(settings, company)  # refuses a wrong account or a protected domain
        if mailer.inbox_problems:
            raise RuntimeError("signed out: " + ", ".join(sorted(mailer.inbox_problems)))
        return f"{len(company.sending_inboxes)} inboxes signed in"

    def claude() -> str:
        import anthropic

        key = settings.anthropic_api_key.get_secret_value()
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        client = anthropic.Anthropic(api_key=key)
        for model in {settings.writer_model, settings.reader_model}:
            client.models.retrieve(model)  # free; fails on a bad key or an unknown model name
        return f"{settings.writer_model} and {settings.reader_model} available"

    return {"Slack": slack, "HubSpot": hubspot, "Gmail": gmail, "Claude": claude}


def demo_preflight(
    emails: Iterable[str],
    settings: Settings | None = None,
    session_factory=None,
    checks: dict[str, Callable[[], str]] | None = None,
    today: date | None = None,
) -> tuple[bool, str]:
    """Before a live run: every service answers, each test inbox can be used, and the trial has days left."""
    settings = settings or get_settings()
    factory = session_factory or get_session_factory()
    lines: list[str] = []
    for name, check in (checks or _service_checks(settings)).items():
        try:
            lines.append(f"ok  {name}: {check()}")
        except Exception as e:  # noqa: BLE001 - any failure is reported, never raised
            lines.append(f"FAIL  {name}: {e or type(e).__name__}")
    with factory() as s:
        for email in [e.strip().lower() for e in emails]:
            domain = email.rpartition("@")[2]
            suppressed = s.scalar(
                select(
                    exists().where(
                        ((Suppression.scope == "email") & (func.lower(Suppression.value) == email))
                        | ((Suppression.scope == "domain") & (func.lower(Suppression.value) == domain))
                    )
                )
            )
            if email not in settings.allowed_recipient_set:
                lines.append(f"FAIL  {email} is not in ALLOWED_RECIPIENTS")
            elif suppressed:
                lines.append(f"FAIL  {email} is suppressed. Use another test address.")
            elif s.scalar(select(exists().where(func.lower(Contact.email) == email))):
                lines.append(f"FAIL  {email} is already a contact. Run demo-reset or use another address.")
            else:
                lines.append(f"ok  {email}")
    ends, today = settings.gmail_trial_ends, today or date.today()
    if ends is None:
        lines.append("FAIL  GMAIL_TRIAL_ENDS is not set")
    else:
        left = (ends - today).days
        plural = "day" if left == 1 else "days"
        lines.append(
            f"{'ok' if left >= TRIAL_DAYS_NEEDED else 'FAIL'}  {left} trial {plural} left (ends {ends})"
        )
    ok = not any(line.startswith("FAIL") for line in lines)
    return ok, "\n".join(lines + ["Ready." if ok else "Not ready."])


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


def _do_not_pitch() -> list[str]:
    from bdr.company import load_company

    return list(load_company(get_settings().company).do_not_pitch)


def radar_fetch(days: int, top: int = 15, feeds=None, today: date | None = None) -> str:
    """Reads the city feeds and prints what the radar would keep, and what is for a person. Stores nothing."""
    from bdr.radar.feeds import FEEDS, SfBusinesses
    from bdr.radar.filter import is_candidate, merge

    today = today or date.today()
    since, lines, kept, people = today - timedelta(days=days), [], [], []
    banned, shared = _do_not_pitch(), []
    for feed in feeds if feeds is not None else [F() for F in FEEDS]:
        try:
            signals = feed.fetch(since)
            if isinstance(feed, SfBusinesses):
                shared += feed.crowded_addresses()  # mail drops and coworking
        except Exception as e:  # one feed down must not hide the others
            lines.append(f"DOWN  {feed.source}: {e}")
            continue
        judged = [(s, *is_candidate(s, banned)) for s in signals]
        good = [s for s, keep, _ in judged if keep]
        people += [(s, why.removeprefix("person: ")) for s, keep, why in judged if why.startswith("person:")]
        kept += good
        note = f"  SUSPECT: {feed.suspect}" if feed.suspect else ""
        lines.append(f"{feed.source}: {len(signals)} records, {len(good)} kept{note}")
    found = [c for c in merge(kept, shared_addresses=shared) if not c.registration_only]
    lines.append(f"{len(found)} possible new offices since {since}. Best first:")
    for c in found[:top]:
        cost = max((s.cost or 0 for s in c.signals), default=0)
        money = f", ${cost:,}" if cost else ""
        lines.append(f"  {c.score}  {c.company_name or 'tenant unknown'}, {c.address}, {c.city}{money}")
    if people:
        lines.append(f"For a person ({len(people)}):")
        lines += [f"  {s.company_name or s.address}: {why}" for s, why in people[:top]]
    return "\n".join(lines)


def radar_digest(today: date | None = None, parts=None, session_factory=None) -> str:
    """Today's digest as it would be posted, then everything is rolled back: nothing stored, nothing
    posted. With TAVILY_API_KEY set this spends up to 30 searches and the judge's model calls."""
    from bdr.agents.llm import Llm
    from bdr.company import load_company
    from bdr.radar.digest import real_parts, run_radar

    settings = get_settings()
    sf = session_factory or get_session_factory()
    today = today or datetime.now(UTC).astimezone(PT).date()
    make = parts or real_parts(Llm(sf, settings), settings, load_company(settings.company))
    feeds, search, model, do_not_pitch = make(today)
    s = sf()
    try:
        result = run_radar(s, settings, do_not_pitch, feeds, search, model, today)
        return result.text if result else f"Today's digest ({today}) was already made."
    finally:
        s.rollback()
        s.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bdr")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="start a test contact; the worker drafts email 1 and posts the card")
    d.add_argument("--email", required=True)
    r = sub.add_parser("demo-reset", help="list, and with --yes delete, the test contacts; suppressions stay")
    r.add_argument("--email", action="append", help="only this test address (repeatable)")
    r.add_argument("--yes", action="store_true", help="really delete")
    f = sub.add_parser("demo-preflight", help="check services, test inboxes and trial days before a live run")
    f.add_argument("--email", action="append", required=True, help="a test address the run will use")
    sub.add_parser("hubspot-setup", help="create this project's HubSpot fields and pipeline; print the IDs")
    g = sub.add_parser(
        "gmail-login", help="sign one sending inbox in; saves its token to .env, never prints it"
    )
    g.add_argument("inbox")
    sub.add_parser("gmail-check", help="check that every sending inbox signs in and is on our domains")
    rf = sub.add_parser(
        "radar-fetch", help="read the city feeds and list possible new offices; stores nothing"
    )
    rf.add_argument("--days", type=int, default=14)
    rf.add_argument("--top", type=int, default=15)
    sub.add_parser("radar-digest", help="print today's new-office digest without storing or posting it")
    sub.add_parser("demo-day", help="two simulated weeks of ALF's workday on fakes; sends nothing")
    args = parser.parse_args(argv)
    if args.command == "demo":
        print(demo(args.email))
    elif args.command == "demo-reset":
        print(demo_reset(emails=args.email, yes=args.yes))
    elif args.command == "demo-preflight":
        ok, report = demo_preflight(args.email)
        print(report)
        if not ok:
            sys.exit(1)
    elif args.command == "demo-day":
        from bdr.outbound.demo_day import demo_day

        sys.exit(0 if demo_day(get_settings().database_url) else 1)
    elif args.command == "radar-fetch":
        print(radar_fetch(args.days, args.top))
    elif args.command == "radar-digest":
        print(radar_digest())
    elif args.command == "hubspot-setup":
        print(hubspot_setup())
    elif args.command == "gmail-login":
        from bdr.company import load_company
        from bdr.gmail_login import login

        settings = get_settings()
        company = load_company(settings.company)
        if company.inbox(args.inbox) is None:
            sys.exit(f"{args.inbox} is not under sending_inboxes in companies/{settings.company}.yaml.")
        print(login(settings, args.inbox, account_executive=company.account_executive))
    elif args.command == "gmail-check":
        from bdr.adapters.gmail import GmailRefused

        try:
            print(gmail_check())
        except GmailRefused as e:
            sys.exit(f"Problem: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
