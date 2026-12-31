from datetime import date

import pytest
from sqlalchemy import select

from bdr.memory.store import Memory, correct, forget_memory, live, remember

MARCH = date(2027, 3, 3)


def believed(db):
    return [m.text for m in db.scalars(select(Memory).where(live()).order_by(Memory.id))]


def test_a_newer_statement_replaces_the_older_and_keeps_history(db, item):
    old = remember(db, item("contract_end", "Contract ends in June.", event_date=date(2027, 6, 30)))
    new = remember(
        db, item("contract_end", "Contract ends in August.", event_date=date(2027, 8, 31), said_on=MARCH)
    )
    assert believed(db) == ["Contract ends in August."]
    assert old.replaced_by == new.id and db.get(Memory, old.id).text == "Contract ends in June."


def test_an_old_message_read_late_never_replaces_what_was_said_after_it(db, item):
    new = remember(db, item("vendor", "Aramark supplies the coffee.", said_on=MARCH))
    old = remember(db, item("vendor", "Canteen supplies the coffee."))
    assert believed(db) == ["Aramark supplies the coffee."] and old.replaced_by == new.id


def test_the_same_fact_twice_is_stored_once(db, item):
    a = remember(db, item("vendor", "Aramark supplies the coffee."))
    b = remember(db, item("vendor", "aramark supplies the  coffee", said_on=MARCH))
    assert a.id == b.id and len(db.scalars(select(Memory)).all()) == 1


def test_switching_vendors_ends_the_old_contract_and_vendor(db, item):
    remember(db, item("contract_end", "Contract ends in June.", event_date=date(2027, 6, 30)))
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("team_size", "Eighty people work there."))
    remember(db, item("just_switched", "They switched vendors.", said_on=MARCH))
    assert believed(db) == ["Eighty people work there.", "They switched vendors."]


def test_a_rumoured_switch_ends_nothing(db, item):
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("just_switched", "They switched.", said_on=MARCH, certainty="uncertain"))
    assert "Aramark supplies the coffee." in believed(db)


def test_a_new_contract_told_with_the_switch_is_kept(db, item):
    for topic, text in (("contract_end", "New contract ends in 2029."), ("just_switched", "They switched.")):
        remember(db, item(topic, text, source_id=500, said_on=MARCH))
    assert len(believed(db)) == 2


def test_objections_add_up(db, item):
    remember(db, item("objection", "No room for a second machine."))
    remember(db, item("objection", "No budget.", said_on=MARCH))
    assert len(believed(db)) == 2


def test_what_a_person_told_us_beats_research(db, item):
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("vendor", "Canteen is their vendor.", source_type="research", said_on=MARCH))
    assert believed(db) == ["Aramark supplies the coffee."]


def test_each_person_has_their_own_check_back_and_a_company_note_covers_both(db, item, people):
    _, _, sam = people
    remember(db, item("check_back", "Check back in March."))
    remember(db, item("check_back", "Try me in April.", contact_id=sam.id))
    assert len(believed(db)) == 2
    remember(db, item("check_back", "Come back in May.", contact_id=None, said_on=MARCH))
    assert believed(db) == ["Come back in May."]


def test_a_correction_wins_keeps_the_date_and_is_not_their_words(db, item):
    m = remember(db, item("contract_end", "Aramark contract ends in June.", event_date=date(2027, 6, 30)))
    fixed = correct(db, m.id, "The contract is with Canteen.", "U1", MARCH)
    assert believed(db) == ["The contract is with Canteen."]
    assert (fixed.event_date, fixed.can_mention, fixed.said_by) == (date(2027, 6, 30), False, "U1")
    again = correct(db, m.id, "The contract ends August 31.", "U1", MARCH)  # an old id finds the current one
    assert (again.event_date, again.date_precision) == (date(2027, 8, 31), "day")
    assert len(believed(db)) == 1


def test_forgetting_removes_the_history_and_a_retry_does_not_bring_it_back(db, item):
    first = item("contract_end", "Contract ends in June.")
    m = remember(db, first)
    new = remember(db, item("contract_end", "Contract ends in July.", said_on=MARCH))
    forget_memory(db, new.id, "U1")
    assert m.deleted_at and new.deleted_at and new.deleted_by == "U1"
    remember(db, first)
    assert believed(db) == []
    with pytest.raises(ValueError):
        correct(db, new.id, "x", "U1")


def test_deleting_a_contact_deletes_what_they_told_us(db, item, people):
    remember(db, item("vendor", "Aramark supplies the coffee."))
    db.delete(people[1])
    db.commit()
    assert db.scalars(select(Memory)).all() == []
