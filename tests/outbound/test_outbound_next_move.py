from datetime import date

import pytest
from sqlalchemy import select
from test_outbound_day import AUTO, TODAY, add, get, lead, run
from test_workflow import PT, Harness, read

from bdr.adapters.mailer import MailEvent
from bdr.models import CallTask, Company, Contact
from bdr.outbound.next_move import next_move
from bdr.states import State

NAMES = {
    "dana": "Office Manager",
    "sam": "Head of Operations",
    "lee": "Facilities Manager",
    "kim": "Executive Assistant",
    "ari": "Head of People",
}


@pytest.fixture
def h(session_factory):
    return Harness(session_factory, autonomy=AUTO)


def team(h, *names):
    return add(h, *(lead(first_name=n.title(), email=f"{n}@test.com", title=NAMES[n]) for n in names))


def move(h):
    with h.sf() as s:
        co = s.scalars(select(Company)).one()
        return next_move(s, co.id, h.clock.now, h.settings, h.wf.company)


def people(h) -> dict[str, Contact]:
    with h.sf() as s:
        return {c.first_name: c for c in s.scalars(select(Contact))}


def bounce(h, name):
    c = people(h)[name]
    h.wf.on_mail_event(MailEvent(kind="bounce", thread_ref=f"thread-{c.id}"))
    h.run()


def test_after_email_two_goes_unanswered_a_second_person_starts_in_another_role(h):
    team(h, "dana", "sam", "lee")
    run(h)
    assert move(h).kind == "wait"
    h.business_days(3)  # email 2 goes out
    assert move(h).kind == "wait"
    h.business_days(1)
    assert move(h).kind == "wait"
    h.business_days(1)
    assert move(h).kind == "second_person"
    run(h)
    assert set(people(h)) == {"Dana", "Sam"} and people(h)["Sam"].role == "side"
    run(h)
    assert set(people(h)) == {"Dana", "Sam"}  # one at a time


def test_never_two_people_in_one_role(h):
    add(h, lead(), lead(first_name="Lee", email="lee@test.com", title="Workplace Manager"))
    run(h)
    h.business_days(3)  # email 2
    h.business_days(2)
    assert move(h).kind == "find_person"
    run(h)
    assert set(people(h)) == {"Dana"}


def test_never_over_three_people_at_once(h):
    team(h, *NAMES)
    run(h)
    for _ in range(12):
        h.business_days(1)
        run(h)
        with h.sf() as s:
            active = [c for c in s.scalars(select(Contact)) if c.state in (State.WAITING, State.READY)]
        assert len(active) <= 3


def test_a_bounce_calls_the_main_line_then_tries_the_next_role(h):
    team(h, "dana", "sam")
    run(h)
    bounce(h, "Dana")
    assert move(h).kind == "call_main_line"
    h.business_days(1)
    run(h)
    with h.sf() as s:
        (task,) = s.scalars(select(CallTask))
    assert task.reason == "main_line" and "front desk" in task.brief
    assert h.chat.call_cards == []  # on the list, not another Slack post
    h.business_days(1)
    run(h)
    assert people(h)["Sam"].state is State.WAITING and people(h)["Sam"].role == "main"


def test_the_wrong_person_leads_to_the_next_role(h):
    team(h, "dana", "sam")
    run(h)
    h.reply(people(h)["Dana"].id, "I left that team", read("wrong_person"))
    assert move(h).kind == "next_role"
    run(h)
    assert "Sam" in people(h)


def test_the_wrong_person_with_nobody_else_asks_research_then_rests(h):
    team(h, "dana")
    run(h)
    h.reply(people(h)["Dana"].id, "Not me", read("wrong_person"))
    assert move(h).kind == "find_person"
    h.business_days(6)
    assert move(h).kind == "rest"


def test_everyone_tried_means_a_rest_then_a_return_with_someone_new(h):
    team(h, "dana")
    run(h)
    for _ in range(4):
        h.business_days(3)
    assert people(h)["Dana"].state is State.ENDED
    run(h)
    with h.sf() as s:
        until = s.scalars(select(Company)).one().rest_until
    assert (until - h.clock.now.astimezone(PT).date()).days == 90
    team(h, "sam")
    assert move(h).kind == "wait"
    h.advance(days=91)
    assert move(h).kind == "come_back"


def test_a_new_trigger_ends_a_quiet_rest_early(h):
    team(h, "dana")
    run(h)
    for _ in range(4):
        h.business_days(3)
    run(h)
    today = h.clock.now.astimezone(PT).date()
    add(h, lead(first_name="Sam", email="sam@test.com", title=NAMES["sam"], trigger_date=today))
    assert move(h).kind == "come_back"
    run(h)
    assert people(h)["Sam"].state is State.WAITING


def test_a_firm_no_rests_the_company_even_with_a_new_trigger(h):
    team(h, "dana", "sam")
    run(h)
    h.reply(people(h)["Dana"].id, "Not interested", read("firm_no"))
    add(h, lead(first_name="Sam", email="sam@test.com", title=NAMES["sam"], trigger_date=date(2027, 2, 20)))
    h.business_days(9)
    assert move(h).kind == "wait"
    run(h)
    assert set(people(h)) == {"Dana"}


@pytest.mark.parametrize(
    "words,category,extra",
    [
        ("STOP", "unsubscribe", {}),
        ("None of us want this", "firm_no", {"whole_company": True}),
    ],
)
def test_never_past_an_opt_out_or_a_company_wide_no(h, words, category, extra):
    team(h, "dana", "sam")
    run(h)
    h.reply(people(h)["Dana"].id, words, read(category, **extra))
    h.advance(days=120)
    assert move(h).kind == "leave"
    run(h)
    assert set(people(h)) == {"Dana"}


def test_nobody_new_while_someone_is_talking_to_us(h):
    team(h, "dana", "sam")
    run(h)
    h.reply(people(h)["Dana"].id, "What does it cost?", read("question"))
    assert move(h).kind == "wait"


def test_a_person_stopping_someone_is_respected(h):
    team(h, "dana", "sam")
    run(h)
    h.wf.decide(people(h)["Dana"].id, "stop", "U1")
    assert move(h).kind == "leave"


def test_the_next_person_must_be_a_test_inbox_too(h):
    add(h, lead(), lead(first_name="Real", email="real@northlake.test", title=NAMES["sam"]))
    run(h)
    h.business_days(3)  # email 2
    h.business_days(2)
    run(h)
    assert set(people(h)) == {"Dana"}


def test_the_second_persons_old_trigger_does_not_lose_them(h):
    _, sam = team(h, "dana", "sam")
    with h.sf.begin() as s:
        from bdr.outbound.tables import Lead

        s.get(Lead, sam).trigger_expires = TODAY
        s.get(Lead, sam).bay_area_employees = 30
    run(h)
    h.business_days(3)  # email 2
    h.business_days(2)
    run(h)
    assert get(h, sam).status == "started"
