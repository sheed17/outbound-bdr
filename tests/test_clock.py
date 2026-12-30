from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from bdr.clock import follow_up_at, is_business_day, next_send_slot, offer_slots
from bdr.config import Settings

PT = ZoneInfo("America/Los_Angeles")
S = Settings(_env_file=None)
DEMO = Settings(_env_file=None, demo_mode=True)


def pt(*a):
    return datetime(*a, tzinfo=PT)


def test_three_business_days_skips_weekend():
    assert follow_up_at(pt(2027, 2, 4, 10), S) == pt(2027, 2, 9, 10)


def test_results_are_utc():
    assert follow_up_at(pt(2027, 2, 4, 10), S).tzinfo is UTC


def test_demo_mode_is_sixty_seconds():
    now = pt(2027, 2, 6, 23)  # a Saturday night: demo mode ignores the calendar
    assert follow_up_at(now, DEMO) == now + timedelta(seconds=60)
    assert next_send_slot(now, DEMO) == now


def test_send_slot_after_hours_is_next_morning():
    assert next_send_slot(pt(2027, 2, 5, 18), S) == pt(2027, 2, 8, 9)


def test_send_slot_early_morning_is_nine_today():
    assert next_send_slot(pt(2027, 2, 9, 7, 30), S) == pt(2027, 2, 9, 9)


def test_send_slot_inside_window_is_now():
    assert next_send_slot(pt(2027, 2, 9, 11), S) == pt(2027, 2, 9, 11)


def test_offer_slots_are_two_future_weekdays():
    assert offer_slots(pt(2027, 2, 9, 11)) == (pt(2027, 2, 11, 10), pt(2027, 2, 12, 14))


def test_holidays_are_not_business_days():
    assert follow_up_at(pt(2026, 12, 23, 10), S) == pt(2027, 1, 6, 10)
    assert not is_business_day(pt(2027, 1, 18).date(), S)


def test_offer_slots_skip_holidays():
    assert offer_slots(pt(2027, 2, 12, 11)) == (pt(2027, 2, 17, 10), pt(2027, 2, 18, 14))


def test_send_slot_skips_holidays():
    assert next_send_slot(pt(2026, 12, 23, 18), S) == pt(2027, 1, 4, 9)


def test_working_hours_roll_to_next_morning():
    from bdr.clock import add_working_hours

    assert add_working_hours(pt(2027, 2, 9, 16), 2, S) == pt(2027, 2, 10, 10)


def test_working_hours_skip_weekends_and_quiet_days():
    from bdr.clock import add_working_hours

    assert add_working_hours(pt(2027, 2, 12, 16, 30), 2, S) == pt(2027, 2, 16, 10, 30)  # Feb 15 is quiet


def test_working_hours_before_the_window_start_at_nine():
    from bdr.clock import add_working_hours

    assert add_working_hours(pt(2027, 2, 9, 7), 2, S) == pt(2027, 2, 9, 11)


def test_working_hours_in_demo_mode_are_clock_hours():
    from bdr.clock import add_working_hours

    assert add_working_hours(pt(2027, 2, 6, 23), 2, DEMO) == pt(2027, 2, 7, 1)
