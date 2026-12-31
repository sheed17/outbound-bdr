from datetime import timedelta

from test_metrics import FRIDAY, SINCE, seed
from test_workflow import START

from bdr import results_tools as tools
from bdr.models import Approval, Message


def test_how_are_we_doing_gives_counts_and_one_change(session_factory):
    seed(session_factory, 12, replied=2)
    with session_factory() as s:
        out = tools.how_are_we_doing(s, FRIDAY)
    assert "Last 7 days" in out and "Emailed: 12 (before that 0)" in out
    assert "Reply rate: 2 of 12, too early for a rate" in out
    assert "Change one thing:" in out and "see HubSpot" in out


def test_how_are_we_doing_keeps_days_sensible(session_factory):
    with session_factory() as s:
        assert "Last 1 day:" in tools.how_are_we_doing(s, FRIDAY, days=0)
        assert "Last 365 days:" in tools.how_are_we_doing(s, FRIDAY, days=10**9)


def test_whats_working_ranks_triggers_and_shows_repeated_edits(session_factory):
    seed(session_factory, 3, kind="funding")
    seed(session_factory, 3, replied=1)
    with session_factory.begin() as s:
        for m in s.query(Message).filter_by(direction="out").limit(3):
            m.body = "Hey Pat,\n\nNice office."
            s.add(
                Approval(
                    message_id=m.id, decision="approved", decided_by="U1", created_at=START,
                    original_body="Hey Pat,\n\nNice office. Who <else> decides?",
                )
            )  # fmt: skip
    with session_factory() as s:
        out = tools.whats_working(s, FRIDAY)
        assert "can be grouped by" in tools.whats_working(s, FRIDAY, by="colour")
    assert out.index("new office") < out.index("funding")
    assert "too early" in out and "Who \u2039else\u203a decides?" in out
    assert "Suggestions only" in out


def test_whats_working_with_no_history_says_so(session_factory):
    with session_factory() as s:
        assert "Nothing to compare yet" in tools.whats_working(s, SINCE - timedelta(days=400))


def test_weekly_report_text_is_the_weekly_report(session_factory):
    from bdr.metrics import weekly_report

    with session_factory() as s:
        assert tools.weekly_report_text(s, FRIDAY) == weekly_report(s, FRIDAY)
