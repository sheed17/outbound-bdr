"""The database session is always UTC, so a server default can't shift a stored date."""

from sqlalchemy import text


def test_every_session_runs_in_utc(session_factory):
    with session_factory() as s:
        assert s.scalar(text("show timezone")).upper() == "UTC"
