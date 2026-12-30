from pathlib import Path

import pytest
from pydantic import ValidationError

from bdr.company import load_company
from bdr.config import Settings


def test_proof_mode_is_default(monkeypatch):
    monkeypatch.delenv("MODE", raising=False)
    assert Settings(_env_file=None).mode == "proof"


def test_allowed_recipients_parses_and_lowercases():
    s = Settings(_env_file=None, allowed_recipients="Dana@Test.com, sam@test.com")
    assert s.allowed_recipient_set == {"dana@test.com", "sam@test.com"}


def test_proof_mode_refuses_the_real_company():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mode="proof", company="brewbird")


def test_live_mode_refuses_the_demo_company():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mode="live", company="demo")


def test_live_mode_refuses_demo_timings():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mode="live", company="brewbird", demo_mode=True)


def test_demo_profile_loads():
    assert load_company("demo").sender_domains


def test_quiet_day_ranges_expand():
    from datetime import date

    days = load_company("demo").quiet_dates
    assert date(2026, 12, 24) in days and date(2027, 1, 1) in days
    assert date(2026, 12, 23) not in days


def test_no_brand_name_in_source():
    assert not [p for p in Path("src").rglob("*.py") if "brewbird" in p.read_text().lower()]
