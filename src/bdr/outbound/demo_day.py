"""`bdr.cli demo-day`: 12 made-up companies over two simulated weeks. Every outside service is a fake, so
nothing leaves the machine. ALF starts by itself from its own schedule; the script only plays the prospects
and one caller. Then it checks where everyone ended, every limit, and every recap against its own tally."""

import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from bdr.adapters.calendar import FakeCalendar
from bdr.adapters.chat import FakeChat
from bdr.adapters.crm import FakeCrm
from bdr.adapters.mailer import FakeMailer, InboundEmail, MailEvent
from bdr.agents.reply_reader import FakeReader, ReplyRead
from bdr.agents.writer import FakeWriter
from bdr.clock import PT, is_business_day
from bdr.config import Settings
from bdr.jobs import run_due_jobs
from bdr.models import Company, Contact, Job
from bdr.outbound.intake import LeadIn, add_lead
from bdr.outbound.priorities import morning_list
from bdr.outbound.schedule import ensure_outbound_schedule, outbound_handlers
from bdr.outbound.tables import Lead, OutboundDay
from bdr.outbound.tools import log_a_call
from bdr.slack import chat_action_handlers
from bdr.states import TERMINAL_STATES, State
from bdr.workflow import Workflow

FIRST_DAY = date(2027, 3, 1)  # a Monday, clear of the quiet days
WORKDAYS = 10
MAX_NEW = 4
RECAP = re.compile(
    r"Today: (\d+) compan(?:y|ies) started, (\d+) emails? sent \((\d+) first emails?, (\d+) follow-ups?, "
    r"(\d+) answers?\), (\d+) repl(?:y|ies), (\d+) meetings? booked\."
)


def _at(days: int, hour: int) -> datetime:
    return datetime.combine(FIRST_DAY + timedelta(days=days), time(hour), PT)


def _read(category: str, **kw) -> ReplyRead:
    return ReplyRead(category=category, confidence=0.97, **kw)


# (first name, step) -> what they answer the day that email lands, and how the reader reads it.
REPLIES: dict[tuple[str, int], list[tuple[str, ReplyRead]]] = {
    ("Dana", 1): [("Can we talk Thursday at 10am?", _read("meeting", chosen_time=_at(3, 10)))],
    ("Mike", 1): [
        ("How does the machine work?", _read("question", open_questions=["how does it work"])),
        ("Great, next Tuesday at 2pm works.", _read("meeting", chosen_time=_at(8, 14))),
    ],
    ("Nora", 1): [("Not interested, thanks.", _read("firm_no"))],
    ("Omar", 1): [("Out until March 5.", _read("out_of_office", resume_on=FIRST_DAY + timedelta(days=4)))],
    ("Lena", 1): [
        ("Talk to Priya.", _read("referral", referred_name="Priya", referred_email="priya@test.com"))
    ],
    ("Theo", 1): [("STOP", _read("unsubscribe"))],
    ("Eve", 1): [("I'm not the right person for this.", _read("wrong_person"))],
}
BOUNCES = {"Hugo"}

# company, Bay Area people, trigger, then its people: name, title, extra facts
COMPANIES = [
    ("Northlake", 80, "new_office", [("Dana", "Office Manager"), ("Drew", "Head of Operations")]),
    ("Ridgeline", 55, "new_office", [("Mike", "Workplace Manager")]),
    ("Fernwood", 45, "new_office", [("Nora", "Office Manager"), ("Neil", "Head of Operations")]),
    ("Harbor", 50, "new_workplace_leader", [("Omar", "Workplace Manager")]),
    ("Juniper", 48, "new_office", [("Lena", "Office Manager")]),
    ("Cedar", 45, None, [("Theo", "Office Manager"), ("Tess", "Facilities Manager")]),
    ("Summit", 58, "new_office", [("Sam", "Office Manager"), ("Ruth", "Head of Operations")]),
    ("Alder", 47, "new_office", [("Hugo", "Office Manager"), ("Jill", "Head of Operations")]),
    ("Beacon", 42, None, [("Bea", "Office Manager"), ("Real Person", "Head of Operations")]),
    ("Cobalt", 400, "new_office", [("Cole", "Office Manager")]),
    ("Dune", 50, "new_office", [("Dee", "Office Manager")]),
    ("Ember", 52, "new_office", [("Ivy", "Head of People"), ("Eve", "Office Manager")]),
]
# Where each person must be after two weeks. None: never contacted at all.
EXPECTED: dict[str, tuple[State, ...] | None] = {
    "Dana": (State.BOOKED,),
    "Drew": (State.STOPPED,),  # started with Dana at a top company, stopped when she booked
    "Mike": (State.BOOKED,),
    "Nora": (State.STOPPED,),
    "Neil": None,  # the company said no
    "Omar": (State.WAITING,),  # back from leave, and the emails carried on
    "Lena": (State.CONVERSING, State.ENDED),
    "Priya": (State.WAITING, State.ENDED),
    "Theo": (State.SUPPRESSED,),
    "Tess": None,  # never past an opt-out
    "Sam": (State.WAITING,),
    "Ruth": (State.WAITING, State.ENDED),  # the second person, after two unanswered emails
    "Hugo": (State.STOPPED,),
    "Jill": (State.WAITING,),
    "Bea": (State.WAITING,),
    "Real Person": None,  # not a test inbox: research only
    "Cole": None,  # over the size cap
    "Dee": None,  # no verified email: a call, never an email
    "Eve": (State.STOPPED,),  # the wrong person
    "Ivy": (State.WAITING,),  # so the next role
}


class DemoDay:
    def __init__(self, session_factory, say: Callable[[str], None] = print):
        self.sf, self.say = session_factory, say
        self.now = _at(0, 7).astimezone(UTC)
        people = [p[0].lower() for _, _, _, team in COMPANIES for p in team] + ["priya"]
        allowed = ",".join(f"{p}@test.com" for p in people if " " not in p)
        self.settings = Settings(
            _env_file=None,
            mode="proof",
            company="demo",
            demo_mode=False,
            allowed_recipients=allowed,
            autonomy="first_email=auto,follow_up=auto,reply=auto,booking=auto",
            max_new_companies_per_day=MAX_NEW,
            outbound_day="on",
            call_first_minutes=0,
        )
        self.mailer, self.crm, self.chat = FakeMailer(), FakeCrm(), FakeChat()
        self.reader = FakeReader()
        self.wf = Workflow(
            session_factory,
            self.mailer,
            self.crm,
            self.chat,
            FakeWriter(),
            self.reader,
            self.settings,
            clock=lambda: self.now,
            calendar=FakeCalendar(allowed=frozenset(self.settings.allowed_recipient_set)),
        )
        self.handlers = {**self.wf.handlers(), **outbound_handlers(self.wf, self.settings)}
        self.handlers |= chat_action_handlers(self.wf, self.chat)
        self.scripts = {k: list(v) for k, v in REPLIES.items()}
        self.delivered: set[int] = set()
        self.problems: list[str] = []
        self.sent_on: dict[date, Counter] = {}
        self.replied_on: Counter = Counter()
        self.deals_seen, self.inbound = 0, 0

    # ------------------------------------------------------------------ the made-up world

    def load(self) -> None:
        with self.sf.begin() as s:
            for name, size, trigger, team in COMPANIES:
                for person, title in team:
                    first = person.lower()
                    outside = " " in person
                    add_lead(
                        s,
                        LeadIn(
                            company_name=name,
                            domain=f"{name.lower()}.test",
                            city="San Francisco",
                            first_name=person,
                            title=title,
                            email=f"real.person@{name.lower()}.test" if outside else f"{first}@test.com",
                            email_status="catch_all" if person == "Dee" else "ok",
                            phone="+14155550100",
                            phone_type="main_line",
                            decision="qualified",
                            bay_area_employees=size,
                            work_style="in_office",
                            trigger_kind=trigger,
                            trigger_summary=f"{name} has a new office." if trigger else None,
                            trigger_date=FIRST_DAY - timedelta(days=5) if trigger else None,
                            trigger_expires=FIRST_DAY + timedelta(days=60) if trigger else None,
                            trigger_score=4 if trigger else 0,
                            source="demo",
                        ),
                    )

    def _day(self) -> date:
        return self.now.astimezone(PT).date()

    def settle(self) -> None:
        for _ in range(100):
            ran = run_due_jobs(self.sf, self.handlers, self.now)
            fresh = [x for x in self.mailer.sends if x["message_id"] not in self.delivered]
            for send in fresh:
                self._deliver(send)
            if not ran and not fresh:
                return
        self.problems.append("jobs never settled")

    def _deliver(self, send: dict) -> None:
        """The provider accepts it, then the person reads it, bounces it, or answers it."""
        from bdr.models import Message

        self.delivered.add(send["message_id"])
        with self.sf() as s:
            m = s.get(Message, send["message_id"])
            c = s.get(Contact, m.contact_id)
        thread = f"thread-{c.id}"
        self.wf.on_mail_event(MailEvent(kind="sent", provider_id=send["ref"], thread_ref=thread))
        kind = "answer" if m.answers_message_id else "first" if m.step == 1 else "follow_up"
        self.sent_on.setdefault(self._day(), Counter())[kind] += 1
        if c.first_name in BOUNCES:
            self.wf.on_mail_event(MailEvent(kind="bounce", provider_id=send["ref"], thread_ref=thread))
            return
        script = self.scripts.get((c.first_name, 1))
        if script:
            words, read = script.pop(0)
            if read.category != "unsubscribe":  # a plain STOP never reaches the reader
                self.reader.queue.append(read)
            self.inbound += 1
            self.replied_on[self._day()] += 1
            self.wf.on_reply(
                InboundEmail(
                    provider_id=f"in-{self.inbound}",
                    thread_ref=thread,
                    from_email=c.email,
                    to=[m.sender or "us@test.com"],
                    cc=[],
                    new_text=words,
                    raw=words,
                )
            )

    def _one_call(self) -> None:
        """The caller rings the best person who hasn't written to us. Nobody picks up."""
        with self.sf() as s:
            calls = morning_list(s, self.now, 50, self.settings, self.wf.company)
        top = next((p for p in calls if not p.waiting), None)
        if top:
            who = top.email if top.contact_id else f"lead {top.lead_id}"
            log_a_call(self.sf, "U1", who, "no_answer", self.now, self.settings)

    # ------------------------------------------------------------------ two weeks

    def run(self) -> bool:
        self.load()
        ensure_outbound_schedule(self.wf, self.settings, self.now)
        day, worked = FIRST_DAY, 0
        while worked < WORKDAYS:
            before = len(self.chat.alerts)
            for hour in (8, 9, 11, 14, 17):
                self.now = datetime.combine(day, time(hour), PT).astimezone(UTC)
                if hour == 14 and is_business_day(day, self.settings):
                    self._one_call()
                self.settle()
            if is_business_day(day, self.settings):
                worked += 1
                self._check_day(day, self.chat.alerts[before:])
            day += timedelta(days=1)
        self._check_end()
        self.say("")
        good = "All good: everyone ended where they should, limits held, and every recap added up."
        self.say("\n".join(f"PROBLEM  {p}" for p in self.problems) or good)
        return not self.problems

    # ------------------------------------------------------------------ checks

    def _check_day(self, day: date, posts: list[str]) -> None:
        recaps = [p for p in posts if RECAP.search(p)]
        with self.sf() as s:
            row = s.scalars(select(OutboundDay).where(OutboundDay.day == day)).first()
            started = list(s.scalars(select(Lead).where(Lead.started_on == day)))
        brief = next((p for p in posts if p.startswith(("Morning.", "Call ", "I'm "))), None)
        self.say(f"\n=== {day:%A %b %d}, 8:00\n{brief}")
        self.say(f"--- 17:00\n{recaps[0] if recaps else 'no recap'}")
        if row is None or brief is None or len(recaps) != 1:
            self.problems.append(f"{day}: expected one day row, one brief and one recap")
            return
        sent, deals = self.sent_on.get(day, Counter()), len(self.crm.deals)
        companies = len({x.company_name for x in started if x.new_company})
        ours = (
            companies,
            sum(sent.values()),
            sent["first"],
            sent["follow_up"],
            sent["answer"],
            self.replied_on[day],
            deals - self.deals_seen,
        )
        self.deals_seen = deals
        said = tuple(int(x) for x in RECAP.search(recaps[0]).groups())
        if said != ours:
            self.problems.append(f"{day}: the recap says {said}, the tally says {ours}")
        if (row.started, row.sent, row.replies, row.booked) != (ours[0], ours[1], ours[5], ours[6]):
            self.problems.append(f"{day}: the day's row doesn't match the tally")
        if companies > MAX_NEW:
            self.problems.append(f"{day}: {companies} new companies, over the ceiling of {MAX_NEW}")

    def _check_end(self) -> None:
        with self.sf() as s:
            people = {c.first_name: c for c in s.scalars(select(Contact))}
            names = {co.id: co.name for co in s.scalars(select(Company))}
            failed = list(s.scalars(select(Job).where(Job.status == "failed")))
            dune = s.scalars(select(Lead).where(Lead.company_name == "Dune")).one()
        for name, states in EXPECTED.items():
            c = people.get(name)
            if states is None and c is not None:
                self.problems.append(f"{name} was contacted and never should be")
            elif states is not None and (c is None or c.state not in states):
                self.problems.append(f"{name} ended {c.state.value if c else 'never started'}, not {states}")
        for name in people.keys() - EXPECTED.keys():
            self.problems.append(f"{name} is nobody we know")
        outside = {x["to"] for x in self.mailer.sends} - self.settings.allowed_recipient_set
        if outside:
            self.problems.append(f"emailed outside the test inboxes: {outside}")
        used = Counter((x["to"], x["message_id"]) for x in self.mailer.sends)
        if any(n > 1 for n in used.values()):
            self.problems.append("an email went out twice")
        for co_id, name in names.items():
            active = [c for c in people.values() if c.company_id == co_id and c.state not in TERMINAL_STATES]
            if len(active) > 3:
                self.problems.append(f"{name} has {len(active)} people in motion")
        limit = sum(i.daily_limit for i in self.wf.company.sending_inboxes)
        for day, n in self.sent_on.items():
            if n["first"] + n["follow_up"] > limit:
                self.problems.append(f"{day}: over the inboxes' daily limit")
        if forgotten := self.wf.forgotten_contacts():
            self.problems.append(f"no next step for contacts {forgotten}")
        self.problems += [f"job {j.kind} failed: {j.last_error}" for j in failed]
        if not dune.calls:
            self.problems.append("Dune was never on the call list")
        if not any(t["reason"] == "main_line" for t in self.crm.tasks.values()):
            self.problems.append("Alder's front desk was never on the call list")


def scratch_factory(database_url: str) -> sessionmaker:
    """A database of its own on this machine, emptied first. Refuses any other server."""
    from bdr.db import Base, make_engine

    url = make_url(database_url)
    if url.host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("demo-day only runs against a local Postgres. Start one with docker compose up -d.")
    url = url.set(database="bdr_demo_day")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        if not c.scalar(text("select 1 from pg_database where datname = 'bdr_demo_day'")):
            c.execute(text("create database bdr_demo_day"))
    admin.dispose()
    engine = make_engine(url.render_as_string(hide_password=False))
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def demo_day(database_url: str, say: Callable[[str], None] = print) -> bool:
    return DemoDay(scratch_factory(database_url), say).run()
