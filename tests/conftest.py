import os

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://bdr:bdr@localhost:5433/bdr_test")
# Environment beats .env, so tests never inherit a developer's local settings.
os.environ.update(MODE="proof", COMPANY="demo", DEMO_MODE="false", DATABASE_URL=TEST_DB)
os.environ.pop("ALLOWED_RECIPIENTS", None)

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


def _ensure_database(url: str) -> None:
    u = make_url(url)
    admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        if not c.execute(text("select 1 from pg_database where datname=:n"), {"n": u.database}).scalar():
            c.execute(text(f'create database "{u.database}"'))
    admin.dispose()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never call the network: any connection except the local database fails loudly."""
    import socket

    real = socket.socket.connect

    def guarded(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("localhost", "127.0.0.1", "::1") and not str(host).startswith("/"):
            raise RuntimeError(f"test tried to reach the network: {address}")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture(scope="session")
def engine():
    from alembic.config import Config

    from alembic import command

    _ensure_database(TEST_DB)
    command.upgrade(Config("alembic.ini"), "head")
    from bdr.db import make_engine

    eng = make_engine(TEST_DB)
    yield eng
    eng.dispose()


class _TrackingFactory(sessionmaker):
    """A sessionmaker that remembers its sessions, so teardown can close any a test left open."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.opened = []

    def __call__(self, **kw):
        s = super().__call__(**kw)
        self.opened.append(s)
        return s


@pytest.fixture
def session_factory(engine):
    from bdr.db import Base

    tables = [t.name for t in Base.metadata.sorted_tables]
    if tables:
        with engine.begin() as c:
            c.execute(text("set local lock_timeout = '5s'"))
            c.execute(text(f"truncate {', '.join(tables)} restart identity cascade"))
    factory = _TrackingFactory(engine, expire_on_commit=False)
    yield factory
    for s in factory.opened:
        s.close()


@pytest.fixture
def db(session_factory):
    s = session_factory()
    yield s
    s.close()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from bdr.web import app

    return TestClient(app)
