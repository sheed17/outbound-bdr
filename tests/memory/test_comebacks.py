from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from bdr.config import Settings
from bdr.memory.comebacks import Comeback, schedule_comebacks
from bdr.memory.store import correct, forget_memory, remember
from bdr.models import ExternalRef, Job, Message, Suppression, Trigger
from bdr.states import State

PT = ZoneInfo("America/Los_Angeles")
S = Settings(_env_file=None)
JAN = date(2027, 1, 12)
JUNE = date(2027, 6, 30)


def email(db, contact, day, direction="out", category=None):
    at = datetime.combine(day, time(10), PT).astimezone(UTC)
    status = "sent" if direction == "out" else "received"
    m = Message(contact_id=contact.id, direction=direction, status=status, category=category, created_at=at)
    m.sent_at = at if direction == "out" else None
    db.add(m)
    db.flush()


@pytest.fixture
def ended(db, people):
    """Dana answered in January and the conversation is over. Sam was never written to."""
    co, dana, sam = people
    dana.state, dana.step = State.ENDED, 4
    email(db, dana, JAN)
    db.commit()
    return co, dana, sam


def run(db, day):
    out = schedule_comebacks(db, day, S)
    db.commit()
    return out


def first_day(db, start=date(2027, 1, 27), days=400):
    """The first business day a comeback starts, checking every day as the worker does."""
    from bdr.clock import is_business_day

    for n in range(days):
        day = start + timedelta(days=n)
        if is_business_day(day, S) and (out := run(db, day)):
            return day, out[0]
    return None, None


@pytest.mark.parametrize(
    "topic, text, when, comes_back",
    [
        ("contract_end", "Contract ends in June.", JUNE, date(2027, 5, 17)),  # 45 days before is a Sunday
        ("move_in", "Moving in on June 1.", date(2027, 6, 1), date(2027, 4, 2)),
        ("check_back", "Check back in March.", date(2027, 3, 1), date(2027, 3, 1)),
        ("check_back", "Try me in August.", date(2027, 8, 1), date(2027, 8, 2)),
        ("new_budget", "New budget in Q3.", date(2027, 7, 1), date(2027, 7, 1)),
        ("just_switched", "They just switched.", None, date(2027, 5, 12)),
    ],
)
def test_each_reason_comes_back_on_its_day(db, item, ended, topic, text, when, comes_back):
    remember(db, item(topic, text, event_date=when, date_precision="month"))
    day, trigger = first_day(db)
    assert day == comes_back
    assert trigger.kind == "comeback" and trigger.summary == f"Dana told us in January 2027: {text}"


def test_a_comeback_starts_a_new_sequence_from_email_1(db, item, ended):
    _, dana, _ = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    assert run(db, date(2027, 5, 17)) and run(db, date(2027, 5, 18)) == []
    db.refresh(dana)
    assert (dana.sequence_no, dana.step, dana.state, dana.max_step) == (2, 0, State.READY, 4)
    drafts = db.scalars(select(Job).where(Job.kind == "draft")).all()
    assert [j.payload for j in drafts] == [{"contact_id": dana.id, "step": 1}]


@pytest.mark.parametrize("category, summary", [(None, "last wrote to Dana"), ("soft_no", "passed for now")])
def test_a_soft_no_or_no_answer_comes_back_once_after_90_days(db, ended, category, summary):
    _, dana, _ = ended
    if category:
        email(db, dana, JAN, "in", category)
    day, trigger = first_day(db)
    assert (day - JAN).days == 90 and summary in trigger.summary
    db.refresh(dana)
    assert dana.max_step == 2
    dana.state = State.ENDED
    for j in db.scalars(select(Job)):
        j.status = "done"
    email(db, dana, day)
    assert first_day(db, day) == (None, None)


def test_someone_who_asked_a_question_or_is_past_120_days_is_left_alone(db, ended):
    _, dana, _ = ended
    assert run(db, JAN + timedelta(days=121)) == []
    email(db, dana, JAN, "in", "question")
    assert run(db, JAN + timedelta(days=90)) == []


def test_a_known_date_is_waited_for_instead_of_the_90_days(db, item, ended):
    remember(db, item("contract_end", "Contract ends in December.", event_date=date(2027, 12, 31)))
    day, _ = first_day(db)
    assert day == date(2027, 11, 16)


def test_a_changed_or_deleted_memory_cancels_its_comeback(db, item, ended):
    m = remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    n = correct(db, m.id, "The contract ends September 30.", "U1", date(2027, 3, 1))
    assert run(db, date(2027, 5, 17)) == []
    forget_memory(db, n.id, "U1")
    assert run(db, date(2027, 8, 16)) == []


def test_a_changed_memory_takes_back_a_comeback_that_has_not_been_sent(db, item, ended):
    _, dana, _ = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    run(db, date(2027, 5, 17))
    draft = Message(contact_id=dana.id, direction="out", step=1, status="draft", body="x")
    db.add(draft)
    dana.state = State.AWAITING_APPROVAL
    db.flush()
    remember(db, item("just_switched", "They switched.", said_on=date(2027, 5, 17)))
    assert run(db, date(2027, 5, 18)) == []
    db.refresh(dana)
    db.refresh(draft)
    assert (dana.state, draft.status) == (State.ENDED, "cancelled")
    assert db.scalars(select(Trigger)).all() == []
    assert db.scalars(select(Job.status).where(Job.kind == "draft")).all() == ["cancelled"]


@pytest.mark.parametrize("why", ["opt_out", "suppressed", "do_not_contact", "customer", "deal", "resting"])
def test_an_opt_out_a_block_a_customer_or_an_open_deal_stops_it(db, item, ended, why):
    co, dana, sam = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    if why == "opt_out":
        dana.state = State.SUPPRESSED
    elif why == "suppressed":
        db.add(Suppression(value="test.com", scope="domain"))
    elif why == "do_not_contact":
        co.do_not_contact = True
    elif why == "customer":
        sam.state = State.BOOKED
    elif why == "deal":
        db.add(ExternalRef(key=f"crm_deal:{sam.id}:1", external_id="d1"))
    else:
        co.rest_until = date(2027, 12, 1)
    db.commit()
    assert run(db, date(2027, 5, 17)) == []
    assert db.scalars(select(Job)).all() == []


def test_it_waits_while_we_are_talking_to_anyone_there(db, item, ended):
    _, _, sam = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    sam.state, sam.step = State.WAITING, 1
    db.commit()
    assert run(db, date(2027, 5, 17)) == []
    sam.state = State.ENDED
    db.commit()
    assert len(run(db, date(2027, 5, 18))) == 1


def test_an_uncertain_date_asks_a_person_once_and_sends_nothing(db, item, ended):
    remember(db, item("contract_end", "It ends at some point.", certainty="uncertain"))
    assert run(db, date(2027, 2, 9)) == [] and run(db, date(2027, 2, 10)) == []
    (job,) = db.scalars(select(Job))
    assert job.kind == "alert" and "When should we go back to Dana at Northlake?" in job.payload["text"]


def test_an_uncertain_guess_with_a_date_asks_when_it_comes_up(db, item, ended):
    remember(db, item("contract_end", "Maybe June.", event_date=JUNE, certainty="uncertain"))
    assert run(db, date(2027, 2, 9)) == [] and db.scalars(select(Job)).all() == []
    assert run(db, date(2027, 5, 17)) == []
    assert db.scalars(select(Job.kind)).all() == ["alert"]


def test_two_reasons_in_one_month_make_one_comeback(db, item, ended):
    _, dana, _ = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    remember(db, item("move_in", "Moving in on July 20.", event_date=date(2027, 7, 20)))
    day, _ = first_day(db)
    dana.state = State.ENDED
    for j in db.scalars(select(Job)):
        j.status = "done"
    db.commit()
    assert first_day(db, day + timedelta(days=1), 60) == (None, None)
    assert sorted(db.scalars(select(Comeback.status))) == ["merged", "started"]


def test_if_they_left_a_colleague_hears_and_it_does_not_claim_they_spoke_with_us(db, item, ended):
    _, dana, sam = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    dana.state, dana.state_reason = State.STOPPED, "wrong_person"
    db.commit()
    (t,) = run(db, date(2027, 5, 17))
    assert t.summary.startswith("Someone at Northlake, not Sam, told us")
    db.refresh(sam)
    assert (sam.sequence_no, sam.state_reason, sam.max_step) == (2, "comeback:contract_end", 2)


def test_after_a_firm_no_a_person_decides(db, item, ended):
    _, dana, _ = ended
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE))
    dana.state, dana.state_reason = State.STOPPED, "firm_no"
    db.commit()
    assert run(db, date(2027, 5, 17)) == []
    assert "worth a call" in db.scalars(select(Job)).one().payload["text"]


def test_something_they_never_told_us_stays_out_of_the_email(db, item, ended):
    remember(db, item("contract_end", "Contract ends in June.", event_date=JUNE, can_mention=False))
    (t,) = run(db, date(2027, 5, 17))
    assert t.summary == "We last wrote to Dana at Northlake in January 2027."
