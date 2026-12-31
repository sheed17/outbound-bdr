"""ALF's workday. Each morning it judges every lead, tries the next door at companies already in motion,
starts the best new ones, and fills the callers' list. Quality sets the number: the ceiling is never a target.

Every start goes through `Workflow.start`, so the autonomy levels and every send check stay as they are."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from bdr.clock import FOLLOW_UP_BUSINESS_DAYS, PT, is_business_day
from bdr.company import CompanyProfile, load_company
from bdr.config import Settings, get_settings
from bdr.models import CallTask, Company, Contact, ExternalRef, Flag, Job, Message, Trigger
from bdr.outbound.intake import OPEN, company_key, find_company, is_warm
from bdr.outbound.tables import Lead, OutboundDay
from bdr.rules import recipient_problems
from bdr.states import SEQUENCE_STATES, State

LIVE_TRIGGER_SCORE = 3
STRONG_FIT = 40  # this many in the office, with the right person, is reason enough without a trigger
TOP_COMPANY = 60
PLAN_DAYS = 10  # today and the next 9 workdays: a whole four-email sequence
MAIN_EMAILS, SIDE_EMAILS = 4, 2
# Reasons a lead is out for good. Anything else is held and judged again tomorrow.
DROPS = {
    "too_large_for_outbound",
    "not_a_fit",
    "do_not_pitch",
    "do_not_contact",
    "opted_out",
    "trigger_expired",
    "already_a_contact",
}
REASON_ORDER = {"comeback": 0, "trigger": 1, "good_fit": 2}  # promised dates, then triggers, then good fits

# Who to contact, best first (plan 3). At most one from the people team, never two in one role.
ROLES = (
    ("office", ("office", "workplace")),
    ("operations", ("operations", "ops", "chief of staff")),
    ("facilities", ("facilities", "facility", "real estate")),
    ("assistant", ("assistant", "admin")),
    ("people", ("people", "hr", "human resources", "talent", "culture")),
)
ROLE_RANK = {name: n for n, (name, _) in enumerate(ROLES)}


def role_of(title: str | None) -> str:
    words = f" {(title or '').lower().replace(',', ' ').replace('/', ' ')} "
    return next((name for name, keys in ROLES if any(f" {k} " in words for k in keys)), "other")


@dataclass(frozen=True)
class BarResult:
    passed: bool
    missing: list[str]
    score: int


@dataclass
class Choice:
    lead: Lead
    reason: str
    second: Lead | None = None  # a top company starts with two people in different roles


@dataclass
class DayNumbers:
    """What happened on one Pacific day, counted from the database."""

    started: int = 0  # new companies
    people: int = 0  # people started, second people included
    first_emails: int = 0
    follow_ups: int = 0
    answers: int = 0
    replies: int = 0
    booked: int = 0
    calls_queued: int = 0
    drafts_waiting: int = 0

    @property
    def sent(self) -> int:
        return self.first_emails + self.follow_ups + self.answers


def context(settings: Settings | None, profile: CompanyProfile | None, now: datetime | None = None):
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    return settings, profile or load_company(settings.company), now.astimezone(PT).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), PT)
    return start.astimezone(UTC), datetime.combine(day + timedelta(days=1), time(0), PT).astimezone(UTC)


# ------------------------------------------------------------------ the bar


def trigger_live(lead, today: date) -> bool:
    return bool(lead.trigger_kind) and (lead.trigger_expires is None or lead.trigger_expires >= today)


def strong_fit(lead) -> bool:
    size = lead.bay_area_employees or 0
    right_person = role_of(lead.title) in ("office", "facilities")
    return size >= STRONG_FIT and lead.work_style == "in_office" and right_person


def start_reason(lead, today: date) -> str | None:
    """Why start them today, or None. A trigger that is old or weak is never used as news."""
    if lead.reason == "comeback":
        return "comeback"
    if trigger_live(lead, today) and lead.trigger_score >= LIVE_TRIGGER_SCORE:
        return "trigger"
    return "good_fit" if strong_fit(lead) else None


def is_top(lead) -> bool:
    return (lead.bay_area_employees or 0) >= TOP_COMPANY and lead.work_style == "in_office"


def clears_bar(lead, today: date, settings: Settings, company: CompanyProfile) -> BarResult:
    """Everything the lead itself must have. Pure: what our database knows is `account_problems`."""
    missing: list[str] = []
    no_pitch = {x.strip().lower() for x in company.do_not_pitch}
    if {lead.company_name.lower(), (lead.domain or "").lower()} & no_pitch:
        missing.append("do_not_pitch")
    if is_warm(lead):  # they came to us, at any size: a person handles them, never a cold sequence
        missing.append("goes_to_a_person")
    else:
        size = lead.bay_area_employees
        if lead.decision == "too_large_for_outbound" or (size or 0) > company.max_bay_area_employees:
            missing.append("too_large_for_outbound")
        elif lead.decision == "potential_dq":
            missing.append("not_a_fit")
        elif lead.decision == "verify_on_call" or size is None:
            missing.append("size_not_confirmed")
    if not lead.first_name:
        missing.append("no_person")
    if not lead.email or lead.email_status != "ok":
        missing.append("email_not_verified")
    if settings.mode == "proof" and (lead.email or "") not in settings.allowed_recipient_set:
        missing.append("research_only")
    reason = start_reason(lead, today)
    if reason is None:
        expired = lead.trigger_kind and not trigger_live(lead, today)
        missing.append("trigger_expired" if expired else "no_reason")
    score = 0
    if trigger_live(lead, today):
        score += 10 * lead.trigger_score
        if lead.trigger_date:
            score -= min(max((today - lead.trigger_date).days, 0), 20)
    score += {"office": 10, "operations": 8, "facilities": 8, "assistant": 5}.get(role_of(lead.title), 0)
    score += 10 if is_top(lead) else 0
    return BarResult(not missing, missing, score)


def account_problems(s: Session, lead, today: date, settings: Settings) -> list[str]:
    """What we already know about the person and company that stops a new start."""
    out = []
    if lead.email:
        if "suppressed" in recipient_problems(s, lead.email, settings):
            out.append("opted_out")
        if s.scalar(select(exists().where(func.lower(Contact.email) == lead.email))):
            out.append("already_a_contact")
    co = find_company(s, lead)
    if co is None:
        return out
    if co.do_not_contact:
        out.append("do_not_contact")
    if co.bdr:
        out.append("owned")
    if co.rest_until and co.rest_until > today:
        out.append("resting")
    if s.scalar(select(exists().where(Contact.company_id == co.id))):
        out.append("already_working_there")  # `next_move` decides who comes next there
        done = (State.SUPPRESSED, State.BOOKED)
        if s.scalar(select(exists().where(Contact.company_id == co.id, Contact.state.in_(done)))):
            out.append("company_closed")
    return out


def judge(s: Session, lead, today: date, settings: Settings, company: CompanyProfile):
    bar = clears_bar(lead, today, settings, company)
    return bar, bar.missing + account_problems(s, lead, today, settings)


# ------------------------------------------------------------------ room


def plan_days(today: date, settings: Settings) -> list[date]:
    days, d = [], today
    while len(days) < PLAN_DAYS:
        if is_business_day(d, settings):
            days.append(d)
        d += timedelta(days=1)
    return days


def inbox_room(s: Session, today: date, settings: Settings, company: CompanyProfile) -> int | None:
    """How many more four-email sequences the inboxes can carry, after every email already promised to
    people in motion. None when no inboxes are listed."""
    if not company.sending_inboxes:
        return None
    days = plan_days(today, settings)
    load = {i.email.lower(): [0] * PLAN_DAYS for i in company.sending_inboxes}
    start, end = day_bounds(today)
    sent = select(func.lower(Message.sender), func.count()).where(
        Message.direction == "out", Message.answers_message_id.is_(None)
    )
    for inbox, n in s.execute(
        sent.where(Message.dispatched_at >= start, Message.dispatched_at < end).group_by(
            func.lower(Message.sender)
        )
    ):
        if inbox in load:
            load[inbox][0] += n
    due = {
        j.payload["contact_id"]: j.run_at
        for j in s.scalars(select(Job).where(Job.kind == "follow_up", Job.status == "pending"))
    }
    moving = select(Contact, Company.sender).join(Company, Company.id == Contact.company_id)
    moving = moving.where(
        Contact.state.in_((*SEQUENCE_STATES, State.PAUSED)), Contact.step < Contact.max_step
    )
    for c, company_inbox in s.execute(moving.order_by(Contact.id)).all():
        when = c.resume_at if c.state is State.PAUSED else due.get(c.id)
        first = when.astimezone(PT).date() if when else today
        at = next((n for n, d in enumerate(days) if d >= first), PLAN_DAYS)
        inbox = (c.sender or company_inbox or "").lower()
        if inbox not in load:
            inbox = min(load, key=lambda i: sum(load[i]))
        for n in range(at, PLAN_DAYS, FOLLOW_UP_BUSINESS_DAYS)[: c.max_step - c.step]:
            load[inbox][n] += 1
    steps = range(0, PLAN_DAYS, FOLLOW_UP_BUSINESS_DAYS)
    limits = {i.email.lower(): i.daily_limit for i in company.sending_inboxes}
    return sum(max(min(limits[i] - load[i][n] for n in steps), 0) for i in load)


def waiting_companies(s: Session) -> int:
    """Companies that cleared the bar and wait for room."""
    return len({company_key(x) for x in s.scalars(select(Lead).where(Lead.status == "ready"))})


def paused(s: Session) -> bool:
    flag = s.get(Flag, "sending_paused")
    return bool(flag and flag.value == "true")


def started_companies(s: Session, day: date) -> int:
    return s.scalar(
        select(func.count()).where(Lead.started_on == day, Lead.new_company, Lead.status == "started")
    )


def room_for_new(s: Session, today: date, settings: Settings, company: CompanyProfile) -> int:
    """A safety ceiling, never a target: the daily maximum, or what the inboxes can carry if that's less."""
    if paused(s) or not is_business_day(today, settings):
        return 0
    left = settings.max_new_companies_per_day - started_companies(s, today)
    inboxes = inbox_room(s, today, settings, company)
    return max(left if inboxes is None else min(left, inboxes), 0)


def choose_new(
    leads: list[Lead],
    room: int,
    today: date,
    settings: Settings,
    company: CompanyProfile,
    inboxes: int | None = None,
) -> list[Choice]:
    """The best companies first, one person each. `leads` have all cleared the bar; `room` is companies.
    Once every place is filled, a top company gets a second person if the inboxes can still carry one."""

    def best_first(lead: Lead):
        score = clears_bar(lead, today, settings, company).score
        waited = 0 if lead.status == "ready" else 1  # yesterday's leftovers go ahead of equals
        return (REASON_ORDER[start_reason(lead, today)], -score, waited, lead.id or 0)

    by_company: dict[str, list[Lead]] = {}
    for lead in sorted(leads, key=best_first):
        by_company.setdefault(company_key(lead), []).append(lead)
    teams = list(by_company.values())[: max(room, 0)]
    out = [Choice(team[0], start_reason(team[0], today)) for team in teams]
    spare = len(teams) if inboxes is None else inboxes - len(teams)
    for choice, team in zip(out, teams, strict=True):
        if spare > 0 and is_top(choice.lead):
            mine = role_of(choice.lead.title)
            choice.second = next((p for p in team if role_of(p.title) != mine), None)
            spare -= choice.second is not None
    return out


# ------------------------------------------------------------------ starting


def launch(wf, lead_id: int, today: date, why: str, new_company: bool = False) -> bool:
    """Creates the company, trigger and contact, then starts the contact through the workflow. A crash
    between the two is finished by `finish_launches`; nobody is ever started twice."""
    with wf.sf.begin() as s:
        lead = s.get(Lead, lead_id, with_for_update=True)
        if lead.status == "started":
            return False
        co = find_company(s, lead)
        if co is None:
            co = Company(name=lead.company_name, domain=lead.domain, city=lead.city)
            s.add(co)
            s.flush()
        s.get(Company, co.id, with_for_update=True)
        co.rest_until = None  # only `next_move` brings back a resting company
        if is_top(lead):
            co.tier = "top"
        reason = start_reason(lead, today)
        if lead.trigger_summary and reason in ("trigger", "comeback"):  # a good fit never claims news
            known = select(
                exists().where(Trigger.company_id == co.id, Trigger.summary == lead.trigger_summary)
            )
            if not s.scalar(known):
                s.add(
                    Trigger(
                        company_id=co.id,
                        kind=lead.trigger_kind or "comeback",
                        summary=lead.trigger_summary,
                        occurred_on=lead.trigger_date or today,
                        expires_on=lead.trigger_expires,
                    )
                )
        has_main = s.scalar(
            select(
                exists().where(
                    Contact.company_id == co.id,
                    Contact.role == "main",
                    Contact.state.not_in((State.STOPPED, State.ENDED, State.SUPPRESSED, State.BOOKED)),
                )
            )
        )
        c = Contact(
            company_id=co.id,
            first_name=lead.first_name,
            last_name=lead.last_name,
            title=lead.title,
            email=lead.email,
            phone=lead.phone,
            phone_type=lead.phone_type,
            role="side" if has_main else "main",
            max_step=SIDE_EMAILS if has_main else MAIN_EMAILS,
            created_at=wf.now(),
        )
        s.add(c)
        s.flush()
        lead.company_id, lead.contact_id = co.id, c.id
        lead.status, lead.started_on, lead.why = "started", today, why
        lead.new_company, lead.launched = new_company, False
    return _finish_launch(wf, lead_id)


def _finish_launch(wf, lead_id: int) -> bool:
    with wf.sf() as s:
        lead = s.get(Lead, lead_id)
        c = s.get(Contact, lead.contact_id)
        drafting = s.scalar(
            select(exists().where(Job.kind == "draft", Job.payload["contact_id"].as_integer() == c.id))
        )
    ok = bool(drafting) or c.state is not State.READY or wf.start(c.id)
    with wf.sf.begin() as s:
        lead = s.get(Lead, lead_id, with_for_update=True)
        lead.launched = True
        if not ok:
            lead.status, lead.why = "dropped", "company_contact_limit"
    return ok


def finish_launches(wf) -> None:
    with wf.sf() as s:
        waiting = list(s.scalars(select(Lead.id).where(Lead.status == "started", Lead.launched.is_(False))))
    for lead_id in waiting:
        _finish_launch(wf, lead_id)


# ------------------------------------------------------------------ the day


def _sort_leads(s: Session, today: date, settings: Settings, company: CompanyProfile) -> list[Lead]:
    """Judges every open lead and writes down why each one isn't starting. Returns those that pass."""
    passing = []
    for lead in s.scalars(select(Lead).where(Lead.status.in_(OPEN)).order_by(Lead.id).with_for_update()):
        _, missing = judge(s, lead, today, settings, company)
        if not missing:
            passing.append(lead)
            continue
        out = set(missing) & DROPS
        if is_warm(lead) or "already_working_there" in missing:  # still the next person to try there
            out -= {"trigger_expired"}
        lead.status, lead.why = "dropped" if out else "held", ", ".join(missing)
    return passing


def run_outbound_day(wf, today: date | None = None) -> OutboundDay:
    """The morning. Safe to run again the same day: it carries on where it stopped."""
    from bdr.outbound.next_move import run_next_moves

    settings, company = wf.settings, wf.company
    today = today or wf.now().astimezone(PT).date()
    with wf.sf.begin() as lock:  # one run at a time; a second waits here, then finds nothing left to do
        lock.execute(text("select pg_advisory_xact_lock(hashtext('outbound_day'))"))
        working = is_business_day(today, settings)
        moves = []
        if working:
            finish_launches(wf)
            moves = run_next_moves(wf, today)
        with wf.sf.begin() as s:
            passing = _sort_leads(s, today, settings, company)
            room, inboxes = room_for_new(s, today, settings, company), inbox_room(s, today, settings, company)
            chosen = choose_new(passing, room, today, settings, company, inboxes)
            picks = [(c.lead.id, c.reason, c.second.id if c.second else None) for c in chosen]
            busy = {company_key(c.lead) for c in chosen}
            for lead in passing:
                if company_key(lead) in busy:  # picked now, or the next person to try there
                    lead.status, lead.why = "held", "already_working_there"
                else:
                    lead.status, lead.why = "ready", "waiting for room"
        for lead_id, reason, second in picks:
            launch(wf, lead_id, today, reason, new_company=True)
            if second:
                launch(wf, second, today, "second person at a top company")
        if working:
            wf.call_queue(
                settings.calls_per_day, today, cards=False
            )  # the list lives in one place, not 50 posts
        with wf.sf.begin() as s:
            s.execute(
                insert(OutboundDay)
                .values(day=today, started=0, held=0, drafts=0, sent=0, calls_queued=0, replies=0, booked=0)
                .values(notes={}, created_at=wf.now())
                .on_conflict_do_nothing(index_elements=["day"])
            )
            row = s.scalars(select(OutboundDay).where(OutboundDay.day == today)).one()
            seen = row.notes.get("moves", [])
            row.notes = {"moves": [*seen, *(m for m in moves if m not in seen)], "closed": not working}
            return write_counts(s, row)


def write_counts(s: Session, row: OutboundDay) -> OutboundDay:
    n = day_numbers(s, row.day)
    row.started, row.sent, row.replies, row.booked = n.started, n.sent, n.replies, n.booked
    row.calls_queued, row.drafts = n.calls_queued, n.drafts_waiting
    leads = Counter(dict(s.execute(select(Lead.status, func.count()).group_by(Lead.status)).all()))
    row.held = leads["held"]
    row.notes = {**row.notes, "waiting": waiting_companies(s), "people_started": n.people}
    s.flush()
    return row


def close_day(wf, today: date) -> None:
    """Writes the day's final counts, just before the recap."""
    with wf.sf.begin() as s:
        row = s.scalars(select(OutboundDay).where(OutboundDay.day == today).with_for_update()).first()
        if row is not None:
            write_counts(s, row)


def day_numbers(s: Session, day: date) -> DayNumbers:
    start, end = day_bounds(day)
    n = DayNumbers(started=started_companies(s, day))
    n.people = s.scalar(select(func.count()).where(Lead.started_on == day, Lead.status == "started"))
    for m in s.scalars(
        select(Message).where(Message.direction == "out", Message.sent_at >= start, Message.sent_at < end)
    ):
        if m.answers_message_id is not None:
            n.answers += 1
        elif m.step == 1:  # a meeting reminder has no step and counts as a follow-up
            n.first_emails += 1
        else:
            n.follow_ups += 1
    n.replies = s.scalar(
        select(func.count())
        .select_from(Message)
        .where(Message.direction == "in", Message.contact_id.is_not(None))
        .where(Message.created_at >= start, Message.created_at < end)
        .where(func.coalesce(Message.category, "") != "auto_reply")
    )
    n.booked = s.scalar(
        select(func.count())
        .select_from(ExternalRef)
        .where(ExternalRef.key.like("crm_deal:%"))
        .where(ExternalRef.created_at >= start, ExternalRef.created_at < end)
    )
    n.calls_queued = s.scalar(
        select(func.count())
        .select_from(CallTask)
        .where(CallTask.created_at >= start, CallTask.created_at < end, CallTask.reason != "logged")
    )
    n.drafts_waiting = s.scalar(select(func.count()).select_from(Message).where(Message.status == "draft"))
    return n
