def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "mode": "proof"}


def test_db_fixture_gives_a_working_session(db):
    from sqlalchemy import text

    assert db.execute(text("select 1")).scalar() == 1
