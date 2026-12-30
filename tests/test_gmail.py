"""The Gmail adapter against a fake Google (respx). Nothing here reaches the network."""

import base64
import json
import logging
from datetime import UTC, date, datetime
from email import message_from_bytes, policy
from types import SimpleNamespace

import httpx
import pytest
import respx

from bdr.adapters.gmail import API, SCOPES, TOKEN_URL, GmailMailer, GmailRefused, SignInFailed
from bdr.adapters.mailer import MailRejected
from bdr.company import SendingInbox, load_company
from bdr.config import Settings
from bdr.jobs import ServiceDown

A, B = "rasheed@deskpour.work", "rasheed@trydeskpour.work"
REFRESH = {A: "refresh-secret-a", B: "refresh-secret-b"}
NOW = datetime(2027, 2, 9, 18, tzinfo=UTC)


def settings(**kw):
    base = dict(
        gmail_client_id="client-id",
        gmail_client_secret="client-secret-value",
        gmail_refresh_tokens=json.dumps(REFRESH),
        allowed_recipients="dana@test.com,sam@test.com",
        gmail_trial_ends="2027-02-20",
    )
    return Settings(_env_file=None, **{**base, **kw})


@pytest.fixture
def google():
    with respx.mock(assert_all_called=False) as r:
        r.post(TOKEN_URL).mock(
            side_effect=lambda req: httpx.Response(
                200,
                json={
                    "access_token": "access-a" if b"refresh-secret-a" in req.content else "access-b",
                    "expires_in": 3599,
                },
            )
        )
        r.get(f"{API}/profile").mock(side_effect=_profile)
        yield r


def _profile(request):
    who = A if request.headers["Authorization"] == "Bearer access-a" else B
    return httpx.Response(200, json={"emailAddress": who, "historyId": "100"})


def mailer(**kw):
    return GmailMailer(settings(**kw), load_company("demo"), sleep=lambda _: None, clock=lambda: NOW)


def contact(email="dana@test.com"):
    return SimpleNamespace(email=email)


def message(**kw):
    base = dict(
        id=7,
        sender=A,
        cc=[],
        subject="New office on Howard St.",
        body="Hi Dana,\n\nCongrats on the new space.",
        rfc822_id="<bdr-" + "a" * 32 + "@deskpour.work>",
        provider_id=None,
        dispatched_at=NOW,
    )
    return SimpleNamespace(**{**base, **kw})


def sent_mail(route):
    raw = json.loads(route.calls.last.request.content)["raw"]
    return message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default), json.loads(
        route.calls.last.request.content
    )


def full(gmail_id, thread, frm, body, subject="Re: New office", extra=(), mime="text/plain"):
    headers = [
        {"name": "From", "value": frm},
        {"name": "To", "value": A},
        {"name": "Subject", "value": subject},
        {"name": "Message-ID", "value": f"<{gmail_id}@mail.test>"},
        *extra,
    ]
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    payload = {"mimeType": mime, "headers": headers, "body": {"data": data}}
    return {"id": gmail_id, "threadId": thread, "labelIds": ["INBOX"], "payload": payload}


# ------------------------------------------------------------------ refusing unsafe setups


def test_every_listed_inbox_needs_a_token(google):
    with pytest.raises(GmailRefused, match="trydeskpour"):
        mailer(gmail_refresh_tokens=json.dumps({A: "x"}))


def test_tokens_must_be_a_json_object(google):
    with pytest.raises(GmailRefused, match="JSON"):
        mailer(gmail_refresh_tokens="not json")


def test_a_token_for_another_account_is_refused(google):
    google.get(f"{API}/profile").mock(return_value=httpx.Response(200, json={"emailAddress": "me@gmail.com"}))
    with pytest.raises(GmailRefused, match="signs in as me@gmail.com"):
        mailer()


def test_a_protected_domain_is_never_used_in_proof_mode(google):
    company = load_company("demo")
    company = company.model_copy(
        update={
            "sending_inboxes": [SendingInbox(email="rep@brewbird.com")],
            "sender_domains": ["brewbird.com"],
        }
    )
    s = settings(gmail_refresh_tokens=json.dumps({"rep@brewbird.com": "x"}))
    with pytest.raises(GmailRefused, match="protected"):
        GmailMailer(s, company, check=False)


def test_the_company_profile_refuses_an_inbox_off_its_domains():
    with pytest.raises(ValueError, match="not on sender_domains"):
        load_company("demo").model_validate(
            {**load_company("demo").model_dump(), "sending_inboxes": [{"email": "x@gmail.com"}]}
        )


# ------------------------------------------------------------------ sending


def test_send_first_builds_one_email_from_the_contacts_inbox(google):
    route = google.post(f"{API}/messages/send").mock(
        return_value=httpx.Response(200, json={"id": "gm-1", "threadId": "th-1", "labelIds": ["SENT"]})
    )
    assert mailer().send_first(contact(), message()) == "gm-1"
    mail, body = sent_mail(route)
    assert mail["From"] == f"Rasheed Samady <{A}>"
    assert mail["To"] == "dana@test.com" and mail["Message-ID"] == message().rfc822_id
    assert mail["In-Reply-To"] is None and "threadId" not in body
    assert "Congrats on the new space." in mail.get_content()
    assert route.calls.last.request.headers["Authorization"] == "Bearer access-a"


def test_the_second_inbox_sends_with_its_own_token(google):
    route = google.post(f"{API}/messages/send").mock(return_value=httpx.Response(200, json={"id": "gm-2"}))
    mailer().send_first(contact(), message(sender=B))
    mail, _ = sent_mail(route)
    assert mail["From"].endswith(f"<{B}>")
    assert route.calls.last.request.headers["Authorization"] == "Bearer access-b"


def test_a_follow_up_goes_into_the_thread(google):
    route = google.post(f"{API}/messages/send").mock(return_value=httpx.Response(200, json={"id": "gm-3"}))
    refs = ["<first@deskpour.work>", "<reply@mail.test>"]
    mailer().send_in_thread(contact(), message(subject="Re: New office on Howard St."), "th-1", refs)
    mail, body = sent_mail(route)
    assert body["threadId"] == "th-1"
    assert mail["In-Reply-To"] == "<reply@mail.test>" and mail["References"] == " ".join(refs)


def test_recipients_off_the_allowed_list_are_refused_before_any_call(google):
    route = google.post(f"{API}/messages/send")
    m = mailer()
    with pytest.raises(MailRejected, match="ALLOWED_RECIPIENTS"):
        m.send_first(contact("stranger@test.com"), message())
    with pytest.raises(MailRejected, match="boss@test.com"):
        m.send_first(contact(), message(cc=["boss@test.com"]))
    assert not route.called


def test_an_inbox_that_is_not_configured_is_refused(google):
    with pytest.raises(MailRejected, match="not a configured"):
        mailer().send_first(contact(), message(sender="other@deskpour.work"))


def test_a_timeout_is_left_for_the_workflow_to_check_sent(google):
    google.post(f"{API}/messages/send").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(httpx.ReadTimeout):
        mailer().send_first(contact(), message())


def test_never_reaching_google_is_safe_to_retry(google):
    google.post(f"{API}/messages/send").mock(side_effect=httpx.ConnectError("no route"))
    with pytest.raises(MailRejected):
        mailer().send_first(contact(), message())


def test_a_server_error_on_send_is_unclear(google):
    google.post(f"{API}/messages/send").mock(return_value=httpx.Response(503))
    with pytest.raises(RuntimeError, match="may or may not"):
        mailer().send_first(contact(), message())


def test_a_refused_send_is_safe_to_retry(google):
    google.post(f"{API}/messages/send").mock(
        return_value=httpx.Response(429, json={"error": {"message": "User-rate limit exceeded"}})
    )
    with pytest.raises(MailRejected, match="rate limit"):
        mailer().send_first(contact(), message())


def test_a_dead_token_says_to_sign_in_again(google):
    m = mailer()
    google.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
    m._access.clear()
    with pytest.raises(SignInFailed, match="gmail-login"):
        m.send_first(contact(), message())


def test_google_sign_in_down_is_an_outage_before_anything_is_sent(google):
    m = mailer()
    google.post(TOKEN_URL).mock(return_value=httpx.Response(503))
    m._access.clear()
    with pytest.raises(ServiceDown):
        m.send_first(contact(), message())


# ------------------------------------------------------------------ confirming


def _metadata(gmail_id, labels):
    return {
        "id": gmail_id,
        "threadId": "th-1",
        "labelIds": labels,
        "internalDate": str(int(NOW.timestamp() * 1000)),
        "payload": {"headers": [{"name": "Message-ID", "value": "<real@mail.gmail.com>"}]},
    }


def _meta(google, gmail_id, labels):
    google.get(f"{API}/messages/{gmail_id}").mock(
        return_value=httpx.Response(200, json=_metadata(gmail_id, labels))
    )


def test_sent_means_it_is_in_the_sent_folder(google):
    google.get(f"{API}/messages/gm-1").mock(
        return_value=httpx.Response(200, json=_metadata("gm-1", ["SENT"]))
    )
    event = mailer().check_sent(contact(), message(provider_id="gm-1"))
    assert (event.kind, event.provider_id, event.thread_ref) == ("sent", "gm-1", "th-1")
    assert event.rfc822_id == "<real@mail.gmail.com>" and event.at == NOW


def test_not_in_sent_is_not_sent(google):
    google.get(f"{API}/messages/gm-1").mock(
        return_value=httpx.Response(200, json=_metadata("gm-1", ["DRAFT"]))
    )
    google.get(f"{API}/messages/gm-404").mock(return_value=httpx.Response(404))
    m = mailer()
    assert m.check_sent(contact(), message(provider_id="gm-1")) is None
    assert m.check_sent(contact(), message(provider_id="gm-404")) is None
    assert m.check_sent(contact(), message(provider_id="fake-1", sender=None)) is None


def test_find_sent_by_our_message_id(google):
    search = google.get(f"{API}/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "gm-9"}]})
    )
    google.get(f"{API}/messages/gm-9").mock(
        return_value=httpx.Response(200, json=_metadata("gm-9", ["SENT"]))
    )
    event = mailer().find_sent(contact(), message())
    assert event.provider_id == "gm-9"
    params = search.calls.last.request.url.params
    assert params["q"] == f"rfc822msgid:{message().rfc822_id}" and params["labelIds"] == "SENT"


def test_find_sent_falls_back_to_recipient_and_subject(google):
    def search(request):
        q = request.url.params["q"]
        hits = [] if q.startswith("rfc822msgid:") else [{"id": "gm-9"}]
        return httpx.Response(200, json={"messages": hits})

    route = google.get(f"{API}/messages").mock(side_effect=search)
    google.get(f"{API}/messages/gm-9").mock(
        return_value=httpx.Response(200, json=_metadata("gm-9", ["SENT"]))
    )
    assert mailer().find_sent(contact(), message()).provider_id == "gm-9"
    assert 'to:dana@test.com subject:"New office on Howard St."' in route.calls.last.request.url.params["q"]


def test_find_sent_is_unsure_with_two_matches_or_none(google):
    route = google.get(f"{API}/messages")
    route.mock(return_value=httpx.Response(200, json={"messages": [{"id": "x"}, {"id": "y"}]}))
    m = mailer()
    assert m.find_sent(contact(), message()) is None
    route.mock(return_value=httpx.Response(200, json={}))
    assert m.find_sent(contact(), message()) is None


# ------------------------------------------------------------------ polling


def _inbox(google, by_inbox: dict, history=None):
    """messages.list answers with by_inbox[inbox]; history.list with `history` (or 404)."""

    def listing(request):
        who = A if request.headers["Authorization"] == "Bearer access-a" else B
        return httpx.Response(200, json={"messages": [{"id": i} for i in by_inbox.get(who, [])]})

    google.get(f"{API}/messages").mock(side_effect=listing)

    def changes(request):
        if history is None:
            return httpx.Response(404)
        mine = request.headers["Authorization"] == "Bearer access-a"
        return httpx.Response(200, json=history if mine else {"historyId": "100"})

    google.get(f"{API}/history").mock(side_effect=changes)


def test_the_first_poll_searches_the_inbox_by_date_and_reads_replies(google):
    _inbox(google, {A: ["r1", "own"]})
    google.get(f"{API}/messages/r1").mock(
        return_value=httpx.Response(200, json=full("r1", "th-1", "Dana <Dana@Test.com>", "Sounds good."))
    )
    google.get(f"{API}/messages/own").mock(
        return_value=httpx.Response(200, json=full("own", "th-1", f"Rasheed <{A}>", "ours"))
    )
    (event,) = mailer().fetch_events(NOW)
    inbound = event.inbound
    assert (event.kind, inbound.provider_id, inbound.thread_ref) == ("reply", "r1", "th-1")
    assert inbound.from_email == "dana@test.com" and inbound.new_text == "Sounds good."
    assert inbound.rfc822_id == "<r1@mail.test>" and inbound.to == [A]
    assert google.routes  # the date search ran
    q = [c.request.url.params.get("q") for c in google.calls if c.request.url.path.endswith("/messages")]
    assert q[0] == f"in:inbox after:{int(NOW.timestamp())}"


def test_later_polls_use_history_and_fall_back_when_it_expires(google):
    m = mailer()
    _inbox(google, {})
    m.fetch_events(NOW)  # sets the history ID from the profile
    history = {"history": [{"messagesAdded": [{"message": {"id": "r2"}}]}], "historyId": "120"}
    _inbox(google, {}, history=history)
    google.get(f"{API}/messages/r2").mock(
        return_value=httpx.Response(200, json=full("r2", "th-2", "sam@test.com", "Call me."))
    )
    (event,) = m.fetch_events(NOW)
    assert event.inbound.provider_id == "r2"
    assert m._history[A] == "120"
    _inbox(google, {A: []})  # history now answers 404: a dated search instead, no error
    assert m.fetch_events(NOW) == []


def test_a_bounce_names_the_thread_and_our_message_id(google):
    ours = "<CADi7h5Da@mail.gmail.com>"  # Gmail's own ID: it replaces ours on send
    dsn = f"Address not found.\n\nMessage-ID: {ours}\nTo: dana@test.com"
    bounce = full(
        "b1",
        "th-1",
        "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        dsn,
        subject="Delivery Status Notification (Failure)",
        extra=[{"name": "X-Failed-Recipients", "value": "dana@test.com"}],
    )
    _inbox(google, {A: ["b1"]})
    google.get(f"{API}/messages/b1").mock(return_value=httpx.Response(200, json=bounce))
    (event,) = mailer().fetch_events(NOW)
    assert (event.kind, event.thread_ref, event.rfc822_id, event.email) == (
        "bounce",
        "th-1",
        ours,
        "dana@test.com",
    )


def test_auto_replies_are_marked(google):
    auto = full(
        "r3", "th-1", "dana@test.com", "I'm away", extra=[{"name": "Auto-Submitted", "value": "auto-replied"}]
    )
    _inbox(google, {A: ["r3"]})
    google.get(f"{API}/messages/r3").mock(return_value=httpx.Response(200, json=auto))
    (event,) = mailer().fetch_events(NOW)
    assert event.inbound.is_auto


def test_html_only_replies_become_text(google):
    html = full("r4", "th-1", "dana@test.com", "<p>Yes&nbsp;please</p><style>x{}</style>", mime="text/html")
    _inbox(google, {A: ["r4"]})
    google.get(f"{API}/messages/r4").mock(return_value=httpx.Response(200, json=html))
    (event,) = mailer().fetch_events(NOW)
    assert event.inbound.new_text.replace("\xa0", " ") == "Yes please"


def test_reads_are_retried_on_rate_limits(google):
    route = google.get(f"{API}/messages/gm-1")
    route.side_effect = [httpx.Response(429), httpx.Response(200, json=_metadata("gm-1", ["SENT"]))]
    assert mailer().check_sent(contact(), message(provider_id="gm-1")).provider_id == "gm-1"


def test_a_lasting_outage_is_service_down(google):
    google.get(f"{API}/messages/gm-1").mock(return_value=httpx.Response(503))
    with pytest.raises(ServiceDown):
        mailer().check_sent(contact(), message(provider_id="gm-1"))


def test_the_trial_end_comes_from_settings(google):
    assert mailer().trial_ends_on() == date(2027, 2, 20)


def test_tokens_never_reach_the_logs(google, caplog):
    caplog.set_level(logging.DEBUG)
    google.post(f"{API}/messages/send").mock(return_value=httpx.Response(200, json={"id": "gm-1"}))
    google.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
    m = GmailMailer(settings(), load_company("demo"), check=False)
    with pytest.raises(SignInFailed) as e:
        m.send_first(contact(), message())
    text = caplog.text + str(e.value)
    for secret in [*REFRESH.values(), "client-secret-value", "access-a"]:
        assert secret not in text


# ------------------------------------------------------------------ setup commands


def test_the_sign_in_link_asks_for_send_and_read_with_a_refresh_token():
    from urllib.parse import parse_qs, urlparse

    from bdr.gmail_login import auth_url, pkce

    verifier, challenge = pkce()
    q = {
        k: v[0]
        for k, v in parse_qs(
            urlparse(auth_url("cid", "http://127.0.0.1:5000", A, challenge, "st")).query
        ).items()
    }
    assert q["scope"].split() == [
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.readonly",
    ]
    assert (q["access_type"], q["prompt"], q["code_challenge_method"], q["login_hint"]) == (
        "offline",
        "consent",
        "S256",
        A,
    )
    assert verifier not in q.values()


def test_exchange_refuses_a_sign_in_as_someone_else(google):
    from bdr.gmail_login import exchange

    google.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "access-b",
                "refresh_token": "new-refresh",
                "scope": "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly",
            },
        )
    )
    with pytest.raises(RuntimeError, match="not rasheed@deskpour.work"):
        exchange(settings(), "code", "http://127.0.0.1:5000", "v", A, http=httpx.Client())
    assert exchange(settings(), "code", "http://127.0.0.1:5000", "v", B, http=httpx.Client()) == "new-refresh"


def test_the_account_executive_also_allows_its_calendar():
    from urllib.parse import parse_qs, urlparse

    from bdr.adapters.calendar import CALENDAR_SCOPES
    from bdr.gmail_login import auth_url, scopes_for

    assert scopes_for(A, "") == SCOPES
    assert scopes_for(A, A.upper()) == SCOPES + CALENDAR_SCOPES
    url = auth_url("cid", "http://127.0.0.1:5000", A, "ch", "st", scopes_for(A, A))
    assert parse_qs(urlparse(url).query)["scope"][0].split()[-2:] == [
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.freebusy",
    ]


def test_exchange_refuses_a_calendar_sign_in_without_the_calendar(google):
    from bdr.adapters.calendar import CALENDAR_SCOPES
    from bdr.gmail_login import exchange

    google.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": "a", "refresh_token": "r", "scope": " ".join(SCOPES)}
        )
    )
    with pytest.raises(RuntimeError, match="calendar.events"):
        exchange(
            settings(),
            "code",
            "http://127.0.0.1:5000",
            "v",
            A,
            http=httpx.Client(),
            scopes=SCOPES + CALENDAR_SCOPES,
        )


def test_exchange_needs_both_permissions(google):
    from bdr.gmail_login import exchange

    google.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "scope": "https://www.googleapis.com/auth/gmail.send",
            },
        )
    )
    with pytest.raises(RuntimeError, match="readonly"):
        exchange(settings(), "code", "http://127.0.0.1:5000", "v", A, http=httpx.Client())


def test_save_token_merges_into_env_and_keeps_other_lines(tmp_path):
    from bdr.gmail_login import save_token

    env = tmp_path / ".env"
    env.write_text("MODE=proof\nGMAIL_REFRESH_TOKENS=\nSLACK_CHANNEL_ID=C1\n")
    save_token(env, A, "tok-a")
    save_token(env, B.upper(), "tok-b")
    save_token(env, A, "tok-a2")
    lines = env.read_text().splitlines()
    assert lines[0] == "MODE=proof" and lines[2] == "SLACK_CHANNEL_ID=C1"
    loaded = Settings(_env_file=env)
    assert json.loads(loaded.gmail_refresh_tokens.get_secret_value()) == {A: "tok-a2", B: "tok-b"}


def test_gmail_check_lists_each_inbox(google, monkeypatch):
    from bdr import cli

    monkeypatch.setattr(cli, "get_settings", lambda: settings())
    out = cli.gmail_check(http=httpx.Client())
    assert out.splitlines() == [f"ok  {A}  (up to 20 emails a day)", f"ok  {B}  (up to 20 emails a day)"]


def test_one_revoked_token_leaves_the_other_inbox_working(google):
    def token(request):
        if b"refresh-secret-b" in request.content:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "access-a", "expires_in": 3599})

    google.post(TOKEN_URL).mock(side_effect=token)
    m = mailer()  # starts: the dead inbox is listed, not fatal
    assert list(m.inbox_problems) == [B]
    _inbox(google, {A: ["r1"]})
    google.get(f"{API}/messages/r1").mock(
        return_value=httpx.Response(200, json=full("r1", "th-1", "dana@test.com", "Yes"))
    )
    assert [e.inbound.provider_id for e in m.fetch_events(NOW)] == ["r1"]
    google.post(f"{API}/messages/send").mock(return_value=httpx.Response(200, json={"id": "gm-1"}))
    assert m.send_first(contact(), message()) == "gm-1"
    with pytest.raises(SignInFailed):
        m.send_first(contact(), message(sender=B))
