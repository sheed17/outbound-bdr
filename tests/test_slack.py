"""Slack: cards, buttons, the edit window and /bdr pause | resume. No test touches the network:
the Slack client is a fake and requests are signed locally with a test secret."""

import json
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.signature import SignatureVerifier
from slack_sdk.web import SlackResponse
from sqlalchemy import select
from test_workflow import Harness, read

from bdr.adapters.chat import SlackChat
from bdr.models import Flag, Job, Message, Trigger
from bdr.slack import build_bolt_app, chat_action_handlers
from bdr.states import State
from bdr.web import app

SECRET = "test-signing-secret"
SIGNOFF = "Rasheed Samady, BDR | Deskpour"
APPROVER, OWNER, ADMIN, STRANGER = "UAPP", "UOWN", "UADM", "USTRANGER"


class FakeSlack(WebClient):
    """Records every Web API call instead of sending it."""

    def __init__(self):
        super().__init__(token="xoxb-test")
        self.calls: list[tuple[str, dict]] = []
        self.fail_next: str | None = None  # an API method that fails once

    def api_call(self, api_method, *, http_verb="POST", json=None, data=None, params=None, **kw):
        args = {**(params or {}), **(data or {}), **(json or {})}
        self.calls.append((api_method, args))
        ok = self.fail_next != api_method
        if not ok:
            self.fail_next = None
        body = {"ok": ok, "ts": f"{len(self.calls)}.0001", "channel": args.get("channel", "C1")}
        if api_method == "auth.test":
            body.update(user_id="UBOT", bot_id="B1", team_id="T1")
        if not ok:
            body["error"] = "ratelimited"
        resp = SlackResponse(
            client=self,
            http_verb=http_verb,
            api_url=api_method,
            req_args={},
            data=body,
            headers={},
            status_code=200,
        )
        if not ok:
            raise SlackApiError("failed", resp)
        return resp

    def of(self, method):
        return [a for m, a in self.calls if m == method]


class SlackHarness(Harness):
    def __init__(self, session_factory, calendar=False):
        super().__init__(
            session_factory,
            calendar=calendar,
            slack_bot_token="xoxb-test",
            slack_signing_secret=SECRET,
            slack_channel_id="C1",
            approver_slack_ids=f"{APPROVER},{OWNER}",
            admin_slack_ids=ADMIN,
            reply_owner_slack_id=OWNER,
        )
        self.slack = FakeSlack()
        self.wf.chat = SlackChat(self.slack, self.settings)
        base = self.wf.handlers
        extra = chat_action_handlers(self.wf, self.wf.chat)
        self.wf.handlers = lambda: {**base(), **extra}
        app.state.slack = build_bolt_app(self.settings, session_factory, client=self.slack)
        self.http = TestClient(app)

    def _signed(self, body: str, secret=SECRET):
        ts = str(int(time.time()))
        sig = SignatureVerifier(secret).generate_signature(timestamp=ts, body=body)
        headers = {
            "X-Slack-Request-Timestamp": ts,
            "X-Slack-Signature": sig,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        return self.http.post("/slack/events", content=body, headers=headers)

    def interact(self, payload: dict, secret=SECRET):
        return self._signed(urlencode({"payload": json.dumps(payload)}), secret)

    def card(self, text_contains: str) -> dict:
        posts = [p for p in self.slack.of("chat.postMessage") if text_contains in json.dumps(p)]
        assert posts, f"no card containing {text_contains!r}"
        return posts[-1]

    def click(self, action_id: str, value, user=APPROVER, card: dict | None = None):
        blocks = (card or {}).get("blocks", [])
        payload = {
            "type": "block_actions",
            "user": {"id": user},
            "team": {"id": "T1"},
            "api_app_id": "A1",
            "trigger_id": "trig-1",
            "container": {"type": "message", "channel_id": "C1", "message_ts": "9.0001"},
            "channel": {"id": "C1"},
            "message": {"ts": "9.0001", "blocks": blocks},
            "actions": [
                {"action_id": action_id, "block_id": "actions", "value": str(value), "type": "button"}
            ],
        }
        return self.interact(payload)

    def submit_edit(self, message_id: int, text: str, user=APPROVER):
        meta = json.dumps({"message_id": message_id, "channel": "C1", "ts": "9.0001"})
        payload = {
            "type": "view_submission",
            "user": {"id": user},
            "team": {"id": "T1"},
            "api_app_id": "A1",
            "view": {
                "id": "V1",
                "type": "modal",
                "callback_id": "edit_draft",
                "private_metadata": meta,
                "state": {"values": {"body": {"text": {"type": "plain_text_input", "value": text}}}},
            },
        }
        return self.interact(payload)

    def command(self, text: str, user=STRANGER):
        form = {
            "command": "/bdr",
            "text": text,
            "user_id": user,
            "channel_id": "C1",
            "team_id": "T1",
            "trigger_id": "trig-2",
            "response_url": "https://hooks.slack.invalid/x",
        }
        return self._signed(urlencode(form))

    def updates(self) -> list[str]:
        return [json.dumps(a) for a in self.slack.of("chat.update")]


@pytest.fixture
def sh(session_factory):
    h = SlackHarness(session_factory)
    yield h
    app.state.slack = None
    assert h.wf.forgotten_contacts() == [], "an active contact has no next step"


def with_source(h, cid):
    with h.sf.begin() as s:
        t = s.scalars(select(Trigger)).first()
        t.source_url = "https://sfyimby.example/northlake-howard"


def first_card(sh):
    cid = sh.started()
    return cid, sh.draft(cid), sh.card("Approve")


# ------------------------------------------------------------------ the approval card


def test_approval_card_shows_trigger_source_and_full_email(sh):
    cid = sh.contact()
    with_source(sh, cid)
    sh.wf.start(cid)
    sh.run()
    m = sh.draft(cid)
    card = json.dumps(sh.card("Approve"))
    assert "Northlake is opening on Howard St." in card
    assert "https://sfyimby.example/northlake-howard" in card
    for line in m.body.splitlines():
        assert json.dumps(line)[1:-1] in card  # the whole email, footer included
    assert m.subject in card
    for action in ("approve", "edit", "reject"):
        assert f'"action_id": "{action}"' in card
    assert sh.card("Approve")["channel"] == "C1"


def test_bad_signature_gets_401(sh):
    _, m, card = first_card(sh)
    payload = {"type": "block_actions", "user": {"id": APPROVER}, "actions": []}
    assert sh.interact(payload, secret="wrong").status_code == 401
    assert sh.draft(m.contact_id).status == "draft"  # nothing happened


def test_approve_click_records_the_slack_user_and_sends_once(sh):
    cid, m, card = first_card(sh)
    r = sh.click("approve", m.id, card=card)
    assert r.status_code == 200
    assert sh.mailer.sends == []  # the click only queues the work
    sh.run()
    assert len(sh.mailer.sends) == 1
    with sh.sf() as s:
        from bdr.models import Approval

        (a,) = s.scalars(select(Approval)).all()
    assert a.decided_by == APPROVER
    assert any(f"Approved by <@{APPROVER}>" in u for u in sh.updates())
    assert all('"type": "actions"' not in u for u in sh.updates())  # the buttons are gone


def test_second_click_says_who_already_approved(sh):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.click("approve", m.id, user=OWNER, card=card)
    sh.run()
    assert len(sh.mailer.sends) == 1
    assert any(f"Already approved by <@{APPROVER}>" in u for u in sh.updates())


def test_only_approvers_can_click(sh):
    cid, m, card = first_card(sh)
    for action in ("approve", "reject", "edit"):
        assert sh.click(action, m.id, user=STRANGER, card=card).status_code == 200
    sh.run()
    assert sh.mailer.sends == [] and sh.draft(cid).status == "draft"
    assert sh.slack.of("views.open") == []
    assert len(sh.slack.of("chat.postEphemeral")) == 3


def test_reject_click_ends_the_sequence(sh):
    cid, m, card = first_card(sh)
    sh.click("reject", m.id, card=card)
    sh.run()
    assert sh.mailer.sends == []
    assert sh.get(cid).state is State.STOPPED  # a rejected first draft stops the contact
    assert any(f"Rejected by <@{APPROVER}>" in u for u in sh.updates())


# ------------------------------------------------------------------ the edit window


def test_edit_opens_a_window_holding_the_draft_with_a_read_only_footer(sh):
    cid, m, card = first_card(sh)
    sh.click("edit", m.id, card=card)
    (opened,) = sh.slack.of("views.open")
    view = opened["view"] if isinstance(opened["view"], dict) else json.loads(opened["view"])
    assert opened["trigger_id"] == "trig-1"
    (field,) = [b for b in view["blocks"] if b["type"] == "input"]
    editable = field["element"]["initial_value"]
    assert SIGNOFF not in editable and editable.strip() in m.body
    footer = json.dumps([b for b in view["blocks"] if b["type"] == "context"])
    assert SIGNOFF in footer


def test_edit_with_a_copy_problem_names_it_and_sends_nothing(sh):
    cid, m, _ = first_card(sh)
    r = sh.submit_edit(m.id, "Hey Dana,\n\nIt is only $99 a month. Open to a quick chat?")
    assert r.status_code == 200
    body = r.json()
    assert body["response_action"] == "errors" and "pricing" in body["errors"]["body"]
    sh.run()
    assert sh.mailer.sends == [] and sh.draft(cid).status == "draft"


def test_edit_is_sent_with_the_footer_and_the_original_kept(sh):
    cid, m, _ = first_card(sh)
    r = sh.submit_edit(m.id, "Hey Dana,\n\nCongrats on the new space. Open to a quick chat?")
    assert r.status_code == 200 and not r.content.strip(b"{}")
    sh.run()
    (sent,) = sh.mailer.sends
    assert "Congrats on the new space." in sent["body"] and sent["body"].endswith(SIGNOFF)
    assert any(f"Approved with edits by <@{APPROVER}>" in u for u in sh.updates())


def test_stranger_cannot_submit_an_edit(sh):
    cid, m, _ = first_card(sh)
    sh.submit_edit(m.id, "Hey Dana,\n\nOpen to a quick chat?", user=STRANGER)
    sh.run()
    assert sh.mailer.sends == []


# ------------------------------------------------------------------ the reply card


def replied(sh, text="Sounds interesting. How does the tasting work?"):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    sh.reply(cid, text, read("question"))
    return cid, sh.draft(cid)


def thread_under(sh, card) -> list[dict]:
    """Every post in the Slack thread under `card`."""
    posts = sh.slack.of("chat.postMessage")
    i = posts.index(card)
    card_ts = f"{[a for m, a in sh.slack.calls].index(card) + 1}.0001"
    return [p for p in posts[i + 1 :] if p.get("thread_ts") == card_ts]


def test_reply_card_is_one_tidy_card_with_the_rest_in_its_thread(sh):
    cid, draft = replied(sh, "How does the tasting work?\n\nOn Wed, Dec 30, 2026 Rasheed wrote:\n> Hey Dana,")
    card = sh.card("handle_myself")
    text = json.dumps(card, ensure_ascii=False)
    assert "thread_ts" not in card
    assert "*Dana* \u00b7 Northlake (dana@test.com)" in text
    assert "Has a question" in text
    assert "How does the tasting work?" in text and "Hey Dana" not in text  # quoted history stripped
    assert json.dumps(draft.body.splitlines()[0])[1:-1] in text  # the suggested answer
    for action in ("approve", "edit", "handle_myself", "stop_contact"):
        assert f'"action_id": "{action}"' in text
    assert "booking_time" not in text  # only meeting replies get Set the time
    under = json.dumps(thread_under(sh, card))
    assert f"<@{OWNER}>" in under
    assert "Northlake is opening on Howard St." in under  # why we contacted them
    first = sh.messages(cid, direction="out", status="sent")[0]
    assert json.dumps(first.body.splitlines()[0])[1:-1] in under  # the emails so far
    assert "Sends from" in under


def test_a_meeting_reply_gets_set_the_time_prefilled_and_its_call_task_in_the_thread(sh):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    sh.reply(
        cid,
        "Sounds interesting. Can we talk Tuesday at 10am?",
        read("meeting", time_constraints="Tuesday at 10am", suggested_time=WHEN),
    )
    card = sh.card("handle_myself")
    text = json.dumps(card, ensure_ascii=False)
    assert "Wants to meet \u00b7 Tuesday at 10am" in text
    assert f'"value": "{cid}|{int(WHEN.timestamp())}"' in text
    channel_posts = [p for p in sh.slack.of("chat.postMessage") if "thread_ts" not in p]
    assert not [p for p in channel_posts if p["text"].startswith("Call ")]  # no separate call card
    under = thread_under(sh, card)
    call = [p for p in under if p["text"].startswith("Call ")]
    assert call and "interested reply: Dana at Northlake" in json.dumps(call)
    assert '"action_id": "call_booked"' in json.dumps(call)
    assert len(sh.crm.tasks) == 1  # the call task is still made, in HubSpot too

    before = len(sh.updates())
    sh.click("booking_time", f"{cid}|{int(WHEN.timestamp())}", card=card)
    (view,) = sh.slack.of("views.open")
    picker = view["view"]["blocks"][0]["element"]
    assert picker["initial_date_time"] == int(WHEN.timestamp())
    meta = json.loads(view["view"]["private_metadata"])
    assert meta["in_thread"] is True
    submit_time(sh, cid, WHEN, meta=meta)
    sh.run()
    assert len(sh.crm.deals) == 1
    assert len(sh.updates()) == before  # the reply card keeps its Send button
    told = [p for p in sh.slack.of("chat.postMessage") if p.get("thread_ts") == meta["ts"]]
    assert any("Booked for Wed Feb 17, 10:00 AM PT" in json.dumps(p) for p in told)


def test_a_reply_draft_that_fails_still_posts_its_call_card(sh):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    from bdr.agents.llm import DraftFailed

    sh.writer.fail_next = DraftFailed(["model_refused:test"])
    sh.reply(cid, "Can we talk?", read("meeting"))
    assert [p for p in sh.slack.of("chat.postMessage") if p["text"].startswith("Call ")]


def _texts(blocks, kind):
    """Every string Slack would parse as `kind` (mrkdwn) or show literally (rich_text `text`)."""
    out = []
    for b in blocks:
        if kind == "mrkdwn":
            for t in [b.get("text"), *b.get("elements", [])]:
                if isinstance(t, dict) and t.get("type") == "mrkdwn":
                    out.append(t["text"])
        elif b["type"] == "rich_text":
            out += [e["text"] for s in b["elements"] for e in s["elements"] if e["type"] == "text"]
    return out


def test_prospect_text_cannot_ping_the_channel(sh):
    replied(sh, "<!channel> please call me <@UAPP>")
    blocks = sh.card("handle_myself")["blocks"]
    assert not [t for t in _texts(blocks, "mrkdwn") if "<!channel>" in t or "<@UAPP> please" in t]
    assert any(
        "<!channel> please call me <@UAPP>" in t for t in _texts(blocks, "rich_text")
    )  # shown literally


def test_email_on_the_card_keeps_its_subject_line_and_line_breaks(sh):
    cid, m, card = first_card(sh)
    (email,) = [t for t in _texts(card["blocks"], "rich_text") if t.startswith("Subject:")]
    assert email == f"Subject: {m.subject}\n\n{m.body}"
    assert "\n\n" in m.body and m.body.startswith("Hey Dana,\n\n") and m.body.endswith("\n\n" + SIGNOFF)


def test_send_on_a_reply_card_sends_the_answer(sh):
    cid, draft = replied(sh)
    sh.click("approve", draft.id, user=OWNER, card=sh.card("handle_myself"))
    sh.run()
    assert len(sh.mailer.sends) == 2


def test_ill_handle_it_stops_drafts_until_handed_back(sh):
    cid, draft = replied(sh)
    sh.click("handle_myself", draft.id, user=OWNER, card=sh.card("handle_myself"))
    sh.run()
    assert sh.messages(cid, direction="out", status="draft") == []
    assert sh.get(cid).open_decision == "owner_handling"
    assert any(f"<@{OWNER}> is handling this reply" in u for u in sh.updates())
    sh.reply(cid, "Also, do you need a water line?", read("question"))
    assert sh.messages(cid, direction="out", status="draft") == []  # still nothing drafted

    sh.business_days(2)  # the reminder card offers Hand back and Close
    reminder = sh.card("hand_back")
    assert '"action_id": "close"' in json.dumps(reminder)
    sh.click("hand_back", cid, user=OWNER, card=reminder)
    sh.run()
    assert sh.get(cid).open_decision is None


def test_stop_on_a_reply_card_stops_the_contact(sh):
    cid, draft = replied(sh)
    sh.click("stop_contact", cid, user=OWNER, card=sh.card("handle_myself"))
    sh.run()
    assert sh.get(cid).state is State.STOPPED
    assert sh.messages(cid, direction="out", status="draft") == []


# ------------------------------------------------------------------ the call card


def test_call_card_has_no_answer_booked_and_stop(sh):
    cid = sh.started()
    sh.wf.chat.post_call_card(sh.get(cid), "Interested reply: asked about the tasting.")
    card = json.dumps(sh.card("call_booked"))
    for action in ("call_no_answer", "call_booked", "call_stop"):
        assert f'"action_id": "{action}"' in card
    assert "+14155550100" in card


@pytest.mark.parametrize("action,state", [("call_booked", State.BOOKED), ("call_stop", State.STOPPED)])
def test_call_buttons_change_the_contact(sh, action, state):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    sh.click(action, cid)
    sh.run()
    assert sh.get(cid).state is state


def test_call_no_answer_changes_nothing(sh):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    before = sh.get(cid).state
    sh.click("call_no_answer", cid)
    sh.run()
    assert sh.get(cid).state is before
    assert any("No answer" in u for u in sh.updates())


# ------------------------------------------------------------------ /bdr pause | resume


def paused(sh) -> bool:
    with sh.sf() as s:
        f = s.get(Flag, "sending_paused")
        return bool(f and f.value == "true")


def test_anyone_can_pause_and_it_takes_effect_before_any_job_runs(sh):
    r = sh.command("pause", user=STRANGER)
    assert r.status_code == 200 and "paused" in r.text.lower()
    assert paused(sh)


def test_only_an_admin_can_resume(sh):
    sh.command("pause")
    r = sh.command("resume", user=APPROVER)
    sh.run()
    assert "admin" in r.text.lower() and paused(sh)
    sh.command("resume", user=ADMIN)
    sh.run()
    assert not paused(sh)


def test_paused_approval_sends_nothing(sh):
    cid, m, card = first_card(sh)
    sh.command("pause")
    sh.click("approve", m.id, card=card)
    sh.run()
    assert sh.mailer.sends == []


def test_unknown_command_shows_help(sh):
    assert "pause" in sh.command("dance").text


# ------------------------------------------------------------------ delivery


def test_a_card_that_failed_to_post_is_posted_again(sh):
    sh.slack.fail_next = "chat.postMessage"
    cid = sh.started()
    with sh.sf() as s:
        job = s.scalars(select(Job).where(Job.kind == "card_approval")).one()
    assert job.status == "pending" and job.attempts == 1
    sh.advance(minutes=2)
    assert sh.card("Approve")
    with sh.sf() as s:
        assert s.get(Job, job.id).status == "done"
        assert s.get(Message, sh.draft(cid).id).status == "draft"


# ------------------------------------------------------------------ the booking card

WHEN = datetime(2027, 2, 17, 10, tzinfo=ZoneInfo("America/Los_Angeles"))


def booking_card(sh, chosen=WHEN):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    sh.reply(cid, "Wednesday at 10 works", read("meeting", chosen_time=chosen))
    return cid, sh.card("booking_")


def submit_time(sh, cid, when, user=APPROVER, meta=None):
    meta = json.dumps(meta or {"contact_id": cid, "channel": "C1", "ts": "9.0001"})
    picked = {"type": "datetimepicker", "selected_date_time": int(when.timestamp())} if when else {}
    payload = {
        "type": "view_submission",
        "user": {"id": user},
        "team": {"id": "T1"},
        "api_app_id": "A1",
        "view": {
            "id": "V2",
            "type": "modal",
            "callback_id": "booking_time",
            "private_metadata": meta,
            "state": {"values": {"when": {"at": picked}}},
        },
    }
    return sh.interact(payload)


def test_a_booking_card_with_a_time_offers_confirm_and_change_time(sh):
    cid, card = booking_card(sh)
    text = json.dumps(card)
    assert "Wed Feb 17, 10:00 AM PT" in text and "Wednesday at 10 works" in text
    assert '"action_id": "booking_confirm"' in text and '"action_id": "booking_time"' in text


def test_confirm_books_one_meeting_and_one_deal_even_when_clicked_twice(sh):
    cid, card = booking_card(sh)
    value = f"{cid}|{int(WHEN.timestamp())}"
    sh.click("booking_confirm", value, card=card)
    sh.click("booking_confirm", value, user=OWNER, card=card)  # a double click, or a second person
    sh.run()
    assert sh.get(cid).state is State.BOOKED
    assert len(sh.crm.deals) == 1 and sh.crm.deals[0]["starts_at"] == WHEN
    updates = sh.updates()
    assert any(f"Booked for Wed Feb 17, 10:00 AM PT by <@{APPROVER}>" in u for u in updates)
    assert any(f"Already booked for Wed Feb 17, 10:00 AM PT by <@{APPROVER}>" in u for u in updates)


def test_only_approvers_can_book(sh):
    cid, card = booking_card(sh)
    sh.click("booking_confirm", f"{cid}|{int(WHEN.timestamp())}", user=STRANGER, card=card)
    sh.click("booking_time", cid, user=STRANGER, card=card)
    assert submit_time(sh, cid, WHEN, user=STRANGER).json()["response_action"] == "errors"
    sh.run()
    assert not sh.crm.deals and sh.get(cid).state is State.CONVERSING
    assert not sh.slack.of("views.open")


def test_change_time_opens_a_picker_and_books_the_new_time(sh):
    cid, card = booking_card(sh)
    sh.click("booking_time", cid, card=card)
    (view,) = sh.slack.of("views.open")
    assert '"datetimepicker"' in json.dumps(view)
    later = WHEN + timedelta(days=1, hours=4)
    assert submit_time(sh, cid, later).status_code == 200
    sh.run()
    assert len(sh.crm.deals) == 1 and sh.crm.deals[0]["starts_at"] == later


def test_the_picker_refuses_no_time_or_a_past_time(sh):
    cid, _ = booking_card(sh)
    for when in (None, datetime(2020, 1, 1, tzinfo=UTC)):
        r = submit_time(sh, cid, when)
        assert r.json()["response_action"] == "errors"
    sh.run()
    assert not sh.crm.deals


def test_booked_on_the_call_card_asks_for_a_time_and_never_guesses(sh):
    cid, m, card = first_card(sh)
    sh.click("approve", m.id, card=card)
    sh.run()
    sh.click("call_booked", cid)
    sh.run()
    assert sh.get(cid).state is State.BOOKED and not sh.crm.deals
    text = json.dumps(sh.card("No time yet"))
    assert '"action_id": "booking_time"' in text and "booking_confirm" not in text
    submit_time(sh, cid, WHEN)
    sh.run()
    assert len(sh.crm.deals) == 1 and sh.crm.deals[0]["starts_at"] == WHEN


def test_change_time_after_booking_does_not_move_it_or_make_a_second_one(sh):
    cid, card = booking_card(sh)
    sh.click("booking_confirm", f"{cid}|{int(WHEN.timestamp())}", card=card)
    sh.run()
    submit_time(sh, cid, WHEN + timedelta(days=2), user=OWNER)
    sh.run()
    assert len(sh.crm.deals) == 1 and sh.crm.deals[0]["starts_at"] == WHEN
    assert any(f"Already booked for Wed Feb 17, 10:00 AM PT by <@{APPROVER}>" in u for u in sh.updates())


def test_a_free_time_shows_send_and_book_and_one_click_books_it(session_factory):
    sh = SlackHarness(session_factory, calendar=True)
    try:
        cid, m, card = first_card(sh)
        sh.click("approve", m.id, card=card)
        sh.run()
        sh.reply(cid, "Wednesday at 10 works", read("meeting", chosen_time=WHEN))
        card = sh.card("Send and book")
        text = json.dumps(card, ensure_ascii=False)
        assert "Free on the calendar:* Wed Feb 17, 10:00 AM PT" in text
        assert "Set the time" not in text and "Change time" in text
        reply = [x for x in sh.messages(cid, direction="out", status="draft")][0]
        sh.click("approve", reply.id, card=card)
        sh.run()
        assert len(sh.calendar.events) == 1 and len(sh.crm.deals) == 1
        assert len(sh.sends_to("dana@test.com")) == 2
    finally:
        app.state.slack = None
