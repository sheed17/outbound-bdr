from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select
from test_workflow import PT, Harness, read

from bdr.models import Company, Contact, Flag, Job, Message, Trigger
from bdr.outbound.day import (
    choose_new,
    clears_bar,
    day_numbers,
    finish_launches,
    inbox_room,
    launch,
    role_of,
    room_for_new,
    run_outbound_day,
)
from bdr.outbound.intake import LeadIn, add_lead
from bdr.outbound.tables import Lead, OutboundDay
from bdr.states import State

TODAY = date(2027, 2, 9)  # the Harness starts here, a Tuesday
AUTO = "first_email=auto,follow_up=auto"


def person(n: int) -> str:
    return f"p{n}@test.com"


@pytest.fixture
def h(session_factory):
    allowed = ",".join([person(n) for n in range(60)] + [f"{x}@test.com" for x in ("dana", "sam", "lee")])
    return Harness(session_factory, allowed_recipients=allowed, autonomy=AUTO)


def lead(**kw) -> Lead:
    facts = {
        "company_name": "Northlake",
        "domain": "northlake.test",
        "first_name": "Dana",
        "title": "Office Manager",
        "email": "dana@test.com",
        "email_status": "ok",
        "phone": "+14155550100",
        "decision": "qualified",
        "bay_area_employees": 50,
        "work_style": "in_office",
        "trigger_kind": "new_office",
        "trigger_summary": "Northlake is opening on Howard St.",
        "trigger_date": date(2027, 2, 1),
        "trigger_expires": date(2027, 4, 1),
        "trigger_score": 4,
        "source": "radar",
    }
    return LeadIn(**{**facts, **kw})


def add(h, *leads):
    with h.sf.begin() as s:
        return [add_lead(s, x).id for x in leads]


def many(h, n, **kw):
    def one(i):
        return lead(company_name=f"Co {i}", domain=f"co{i}.test", email=person(i), first_name=f"P{i}", **kw)

    return add(h, *map(one, range(n)))


def run(h, today=None):
    row = run_outbound_day(h.wf, today)
    h.run()
    return row


def get(h, lead_id) -> Lead:
    with h.sf() as s:
        return s.get(Lead, lead_id)


def as_row(x: LeadIn) -> Lead:
    return Lead(**{"reason": "trigger" if x.trigger_kind else "good_fit", **x.model_dump(exclude={"reason"})})


# ------------------------------------------------------------------ the bar


@pytest.mark.parametrize(
    "change,missing",
    [
        ({}, []),
        ({"bay_area_employees": 250}, []),
        ({"bay_area_employees": 251}, ["too_large_for_outbound"]),
        ({"decision": "too_large_for_outbound"}, ["too_large_for_outbound"]),
        ({"decision": "potential_dq"}, ["not_a_fit"]),
        ({"decision": "verify_on_call"}, ["size_not_confirmed"]),
        ({"bay_area_employees": None}, ["size_not_confirmed"]),
        ({"email_status": "catch_all"}, ["email_not_verified"]),
        ({"first_name": None}, ["no_person"]),
        ({"email": "real@northlake.test"}, ["research_only"]),
        ({"trigger_score": 2, "bay_area_employees": 30}, ["no_reason"]),
        ({"trigger_expires": date(2027, 2, 8), "bay_area_employees": 30}, ["trigger_expired"]),
        ({"trigger_expires": date(2027, 2, 8)}, []),  # still a strong fit, just not news
        ({"source": "hand", "bay_area_employees": 900}, ["goes_to_a_person"]),  # the cap is for cold only
    ],
)
def test_the_bar_names_every_reason_a_lead_fails(h, change, missing):
    assert clears_bar(as_row(lead(**change)), TODAY, h.settings, h.wf.company).missing == missing


def test_the_bar_names_all_the_gaps_at_once(h):
    x = as_row(lead(first_name=None, email=None, decision="verify_on_call"))
    gaps = clears_bar(x, TODAY, h.settings, h.wf.company).missing
    assert gaps == ["size_not_confirmed", "no_person", "email_not_verified", "research_only"]


def test_the_size_cap_comes_from_the_company_file(h):
    small = h.wf.company.model_copy(update={"max_bay_area_employees": 40})
    assert "too_large_for_outbound" in clears_bar(as_row(lead()), TODAY, h.settings, small).missing


def test_do_not_pitch_blocks_by_name_and_by_website(h):
    for word in ("NORTHLAKE", "northlake.test"):
        co = h.wf.company.model_copy(update={"do_not_pitch": [word]})
        assert "do_not_pitch" in clears_bar(as_row(lead()), TODAY, h.settings, co).missing


def test_titles_map_to_roles():
    titles = [
        "Workplace Manager",
        "VP, Operations",
        "Facilities Lead",
        "Executive Assistant",
        "HR",
    ]
    assert [role_of(t) for t in titles] == ["office", "operations", "facilities", "assistant", "people"]
    assert role_of("Head of People") == "people" and role_of("CEO") == role_of(None) == "other"
    assert role_of("Three Shops Director") == "other"


# ------------------------------------------------------------------ how many, and who first


def test_six_good_leads_and_a_high_ceiling_start_six(h):
    h.settings.max_new_companies_per_day = 25
    many(h, 6)
    assert run(h).started == 6


def test_leads_over_the_ceiling_wait_and_go_first_tomorrow(h):
    h.settings.max_new_companies_per_day = 5
    ids = many(h, 8)
    row = run(h)
    assert row.started == 5 and row.notes["waiting"] == 3
    waiting = {i for i in ids if get(h, i).status == "ready"}
    add(h, *(lead(company_name=f"New {i}", domain=f"new{i}.test", email=person(40 + i)) for i in range(5)))
    h.business_days(1)
    run(h)
    assert all(get(h, i).status == "started" for i in waiting)


def test_a_slow_day_never_lowers_the_bar(h):
    many(h, 3, bay_area_employees=30, trigger_score=1)
    assert run(h).started == 0


def test_comebacks_then_triggers_then_good_fits(h):
    rows = [
        as_row(lead(company_name="Fit", domain="fit.test", trigger_kind=None)),
        as_row(lead(company_name="News", domain="news.test")),
    ]
    back = as_row(lead(company_name="Back", domain="back.test"))
    back.reason = "comeback"
    chosen = choose_new([*rows, back], 9, TODAY, h.settings, h.wf.company)
    assert [(c.lead.company_name, c.reason) for c in chosen] == [
        ("Back", "comeback"),
        ("News", "trigger"),
        ("Fit", "good_fit"),
    ]


def test_starting_today_leaves_inbox_room_for_every_follow_up(h):
    h.settings.max_new_companies_per_day = 100
    many(h, 60)
    h.clock.now = datetime(2027, 2, 9, 8, tzinfo=PT).astimezone(h.clock.now.tzinfo)
    limit = sum(i.daily_limit for i in h.wf.company.sending_inboxes)
    assert run(h).started == limit == 40
    h.advance(hours=2)
    h.business_days(1)
    assert run(h).started == 20  # the last 20: today's emails, and their follow-ups fit on other days
    h.business_days(2)
    with h.sf() as s:  # the first 40 have follow-ups due today, so nobody new fits
        assert room_for_new(s, date(2027, 2, 12), h.settings, h.wf.company) == 0


def test_inbox_room_shrinks_with_people_in_motion(h):
    with h.sf() as s:
        before = inbox_room(s, TODAY, h.settings, h.wf.company)
    many(h, 3)
    run(h)
    with h.sf() as s:
        assert inbox_room(s, TODAY, h.settings, h.wf.company) == before - 3


def test_a_top_company_starts_with_two_people_in_different_roles(h):
    add(
        h,
        lead(bay_area_employees=80),
        lead(first_name="Lee", email="lee@test.com", title="Workplace Lead", bay_area_employees=80),
        lead(first_name="Sam", email="sam@test.com", title="Head of Operations", bay_area_employees=80),
    )
    assert run(h).started == 1  # one company
    with h.sf() as s:
        roles = {c.first_name: c.role for c in s.scalars(select(Contact))}
    assert roles == {"Dana": "main", "Sam": "side"}


# ------------------------------------------------------------------ the run


def test_a_start_goes_through_the_workflow_and_its_approval(session_factory):
    h = Harness(session_factory)  # everything on approve
    (lid,) = add(h, lead())
    run(h)
    x = get(h, lid)
    assert x.status == "started" and x.why == "trigger"
    assert h.get(x.contact_id).state is State.AWAITING_APPROVAL
    assert h.mailer.sends == [] and len(h.chat.approvals) == 1


def test_nobody_is_started_twice_on_a_rerun(h):
    many(h, 3)
    first, again = run(h), run(h)
    assert first.started == again.started == 3
    assert len(h.mailer.sends) == 3
    with h.sf() as s:
        assert s.scalar(select(func.count()).select_from(OutboundDay)) == 1


def test_a_crash_between_creating_and_starting_is_finished_on_the_rerun(h, monkeypatch):
    many(h, 2)
    real, calls = h.wf.start, []

    def crash_once(cid):
        calls.append(cid)
        if len(calls) == 1:
            raise RuntimeError("the worker died")
        return real(cid)

    monkeypatch.setattr(h.wf, "start", crash_once)
    with pytest.raises(RuntimeError):
        run_outbound_day(h.wf)
    assert run(h).started == 2
    assert len(h.mailer.sends) == 2 and h.wf.forgotten_contacts() == []


def test_a_crash_after_starting_does_not_draft_twice(h):
    (lid,) = many(h, 1)
    launch(h.wf, lid, TODAY, "trigger", new_company=True)
    with h.sf.begin() as s:
        s.get(Lead, lid).launched = False
    finish_launches(h.wf)
    with h.sf() as s:
        assert s.scalar(select(func.count()).where(Job.kind == "draft")) == 1


def test_a_holiday_starts_nothing(h):
    many(h, 2)
    row = run(h, date(2027, 2, 15))
    assert row.started == 0 and row.notes["closed"]


def test_a_pause_starts_nobody(h):
    many(h, 2)
    with h.sf.begin() as s:
        s.merge(Flag(name="sending_paused", value="true"))
    assert run(h).started == 0


def test_real_people_stay_research_only_in_the_proof(h):
    (lid,) = add(h, lead(email="real@northlake.test"))
    run(h)
    x = get(h, lid)
    assert x.status == "held" and "research_only" in x.why and x.contact_id is None
    with h.sf() as s:
        assert s.scalar(select(func.count()).select_from(Contact)) == 0
    assert h.mailer.sends == []


@pytest.mark.parametrize(
    "company,why",
    [
        ({"do_not_contact": True}, "do_not_contact"),
        ({"bdr": "Rasheed Samady"}, "owned"),
        ({"rest_until": date(2027, 3, 1)}, "resting"),
    ],
)
def test_blocked_owned_and_resting_companies_are_not_started(h, company, why):
    with h.sf.begin() as s:
        s.add(Company(name="Northlake", domain="northlake.test", **company))
    (lid,) = add(h, lead())
    run(h)
    assert why in get(h, lid).why and h.mailer.sends == []


def test_someone_who_opted_out_is_dropped(h):
    h.wf.opt_out("dana@test.com", "email", "U1")
    (lid,) = add(h, lead())
    run(h)
    assert get(h, lid).status == "dropped" and "opted_out" in get(h, lid).why


def test_a_good_fit_never_claims_news(h):
    (lid,) = add(h, lead(trigger_expires=date(2027, 2, 1)))
    run(h)
    assert get(h, lid).why == "good_fit"
    with h.sf() as s:
        assert s.scalar(select(func.count()).select_from(Trigger)) == 0


def test_a_waiting_lead_is_checked_again_before_it_starts(h):
    h.settings.max_new_companies_per_day = 1
    first, second = many(h, 2)
    run(h)
    h.wf.opt_out(get(h, second).email, "email", "U1")
    h.business_days(1)
    run(h)
    assert get(h, second).status == "dropped"


def test_the_day_row_matches_the_database(h):
    many(h, 2)
    run(h)
    with h.sf() as s:
        cid = s.scalars(select(Contact.id)).first()
    h.reply(cid, "Tell me more", read("question"))
    with h.sf() as s:
        n = day_numbers(s, TODAY)
        sent = s.scalar(select(func.count()).where(Message.status == "sent"))
    assert (n.started, n.people, n.first_emails, n.replies, n.sent) == (2, 2, 2, 1, sent)
    with h.sf() as s:
        assert day_numbers(s, TODAY - timedelta(days=1)).sent == 0
