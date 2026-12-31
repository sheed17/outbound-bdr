from datetime import UTC, date, datetime

from bdr.memory.recall import MAX_WORDS, dossier
from bdr.memory.store import forget_memory, remember
from bdr.models import Message

TODAY = date(2027, 2, 9)


def test_the_dossier_opens_with_last_time_and_gives_the_next_date(db, item, people):
    co, dana, _ = people
    at = datetime(2027, 1, 12, 20, tzinfo=UTC)
    db.add(Message(contact_id=dana.id, direction="in", status="received", category="soft_no", created_at=at))
    remember(db, item("contract_end", "Contract ends in June.", event_date=date(2027, 6, 30)))
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("decision_maker", "Sam approves spending."))
    remember(db, item("objection", "No room for a machine."))
    d = dossier(db, co.id, dana.id, TODAY)
    assert d.as_text().splitlines()[:2] == [
        "Last time, Jan 12, 2027: Dana replied (soft no)",
        "Next date: Jun 30, 2027",
    ]
    assert d.facts == ["Aramark supplies the coffee. (Dana, Jan 12, 2027)"]
    assert (len(d.timeline), len(d.people), len(d.objections)) == (1, 1, 1)


def test_only_stated_things_they_told_us_are_sayable(db, item, people):
    co, dana, _ = people
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("setup", "They have a drip machine.", can_mention=False))
    remember(db, item("team_size", "Eighty people.", certainty="uncertain"))
    d = dossier(db, co.id, dana.id, TODAY)
    assert d.sayable() == ["They told us: Aramark supplies the coffee."]
    assert "Not certain: Eighty people." in d.as_text() and "drip machine" in d.as_text()


def test_a_colleague_gets_the_account_history_but_not_private_remarks(db, item, people):
    co, dana, sam = people
    remember(db, item("vendor", "Aramark supplies the coffee."))
    remember(db, item("contact_preference", "Prefers a text."))
    assert "Prefers a text." in dossier(db, co.id, dana.id, TODAY).as_text()
    d = dossier(db, co.id, sam.id, TODAY)
    assert "Prefers a text." not in d.as_text()
    assert d.sayable() == ["Someone else there told us: Aramark supplies the coffee."]


def test_a_date_that_has_passed_is_not_sayable(db, item, people):
    co, dana, _ = people
    remember(db, item("contract_end", "Contract ends in June.", event_date=date(2027, 6, 30)))
    assert dossier(db, co.id, dana.id, date(2027, 6, 30)).sayable()
    late = dossier(db, co.id, dana.id, date(2027, 7, 1))
    assert late.sayable() == [] and late.next_date is None


def test_the_dossier_keeps_the_newest_and_surest_within_the_word_limit(db, item, people):
    co, dana, _ = people
    for n in range(60):
        said = date(2027, 1, 1 + n % 28)
        sure = "uncertain" if n == 27 else "stated"
        remember(db, item("other", f"Fact {n} " + "word " * 10, said_on=said, certainty=sure))
    d = dossier(db, co.id, dana.id, TODAY)
    assert len(d.as_text().split()) <= MAX_WORDS
    assert "Fact 55 " in d.facts[0] and "Fact 27 " not in d.as_text()


def test_forgotten_memories_and_unknown_companies_give_nothing(db, item, people):
    m = remember(db, item("vendor", "Aramark supplies the coffee."))
    forget_memory(db, m.id, "U1")
    assert dossier(db, people[0].id, None, TODAY).as_text() == ""
    assert dossier(db, 999).as_text() == ""
