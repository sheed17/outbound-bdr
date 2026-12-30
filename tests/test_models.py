import pytest
from sqlalchemy.exc import IntegrityError

from bdr.models import Company, Contact, Message, Suppression
from bdr.states import State


def _contact(db):
    co = Company(name="Northlake", domain="northlake.test", city="San Francisco")
    db.add(co)
    db.flush()
    c = Contact(company_id=co.id, first_name="Dana", last_name="Lee", email="dana@test.com")
    db.add(c)
    db.flush()
    return c


def test_contact_defaults(db):
    c = _contact(db)
    assert (c.state, c.step, c.max_step, c.role, c.sequence_no) == (State.READY, 0, 4, "main", 1)


def test_idempotency_key_is_unique_among_live_messages(db):
    c = _contact(db)
    db.add(Message(contact_id=c.id, direction="out", step=1, status="draft", idempotency_key="k"))
    db.flush()
    db.add(Message(contact_id=c.id, direction="out", step=1, status="draft", idempotency_key="k"))
    with pytest.raises(IntegrityError):
        db.flush()


def test_cancelled_step_can_be_drafted_again(db):
    c = _contact(db)
    db.add(Message(contact_id=c.id, direction="out", step=1, status="cancelled", idempotency_key="k"))
    db.add(Message(contact_id=c.id, direction="out", step=1, status="draft", idempotency_key="k"))
    db.flush()


def test_suppression_value_is_unique(db):
    db.add_all(
        [Suppression(value="a@test.com", scope="email"), Suppression(value="a@test.com", scope="email")]
    )
    with pytest.raises(IntegrityError):
        db.flush()
