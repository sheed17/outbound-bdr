import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))  # the workflow Harness lives in tests/test_workflow.py

from bdr.memory.store import MemoryItem  # noqa: E402
from bdr.models import Company, Contact  # noqa: E402

JAN = date(2027, 1, 12)


@pytest.fixture
def people(db):
    """Northlake, with Dana (main) and Sam (side)."""
    co = Company(name="Northlake", domain="northlake.test", city="San Francisco")
    db.add(co)
    db.flush()
    dana = Contact(company_id=co.id, first_name="Dana", email="dana@test.com", phone="+14155550100")
    sam = Contact(company_id=co.id, first_name="Sam", email="sam@test.com", role="side", max_step=2)
    db.add_all([dana, sam])
    db.commit()
    return co, dana, sam


@pytest.fixture
def item(people):
    co, dana, _ = people
    n = iter(range(1, 1000))

    def make(topic, text, **kw):
        base = dict(
            company_id=co.id,
            contact_id=dana.id,
            topic=topic,
            text=text,
            quote=text,
            source_type="reply",
            source_id=next(n),
            said_by="dana@test.com",
            said_on=JAN,
            can_mention=True,
        )
        return MemoryItem(**{**base, **kw})

    return make
