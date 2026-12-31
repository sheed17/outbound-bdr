"""Slack buttons, the edit window and /bdr. Each click is answered at once and only queues a
`chat_action` job; the worker runs it through the Workflow and updates the card. Bolt checks every
request's signature and answers 401 when it is wrong."""

import json
import logging
from datetime import UTC, datetime

from slack_bolt import App
from slack_bolt.authorization import AuthorizeResult
from slack_sdk import WebClient
from sqlalchemy.orm import Session, sessionmaker

from bdr.adapters.chat import note, plain, when_text
from bdr.company import load_company
from bdr.config import Settings
from bdr.jobs import enqueue
from bdr.models import Approval, Flag, Message
from bdr.radar.ratings import register_radar_actions
from bdr.rules import body_without_footer, copy_problems, ending, with_footer

log = logging.getLogger(__name__)

MESSAGE_BUTTONS = ("approve", "reject", "handle_myself")
CONTACT_BUTTONS = (
    "stop_contact",
    "call_no_answer",
    "call_booked",
    "call_stop",
    "take_call",
    "hand_back",
    "close",
)
HELP = "Usage: `/bdr pause` stops all sending at once. `/bdr resume` (admins only) starts it again."


def _ids(value: str) -> set[str]:
    return {x.strip() for x in (value or "").split(",") if x.strip()}


def build_bolt_app(settings: Settings, session_factory: sessionmaker[Session], client=None) -> App:
    approvers = _ids(settings.approver_slack_ids)
    admins = _ids(settings.admin_slack_ids)
    company = load_company(settings.company)
    token = settings.slack_bot_token.get_secret_value()
    slack = client or WebClient(token=token)  # every listener uses this one client, never a per-request copy

    def authorize(**kw) -> AuthorizeResult:  # one workspace and a static token: no auth.test call
        return AuthorizeResult(enterprise_id=None, team_id=kw.get("team_id"), bot_token=token)

    bolt = App(
        signing_secret=settings.slack_signing_secret.get_secret_value(),
        authorize=authorize,
        client=slack,
        process_before_response=True,  # every listener is quick: it only queues a job
    )

    def queue(**payload) -> None:
        with session_factory.begin() as s:
            enqueue(s, "chat_action", payload)

    def refuse(body, why: str) -> None:
        channel = (body.get("channel") or {}).get("id") or settings.slack_channel_id
        slack.chat_postEphemeral(channel=channel, user=body["user"]["id"], text=why)

    def card_of(body) -> dict:
        return {
            "channel": body["container"]["channel_id"],
            "ts": body["container"]["message_ts"],
            "blocks": (body.get("message") or {}).get("blocks", []),
        }

    def clicked(action_id: str):
        def on_click(ack, body, action):
            ack()
            user = body["user"]["id"]
            if user not in approvers:
                refuse(body, "Only approvers can use these buttons.")
                return
            key = "message_id" if action_id in MESSAGE_BUTTONS else "contact_id"
            queue(action=action_id, by=user, **{key: int(action["value"])}, **card_of(body))

        return on_click

    for action_id in MESSAGE_BUTTONS + CONTACT_BUTTONS:
        bolt.action(action_id)(clicked(action_id))
    register_radar_actions(bolt, session_factory, slack)  # the radar's rating buttons (plan 2 Task 4)

    @bolt.action(
        "open_deal"
    )  # a link button on the team post: the browser opens it; Slack still wants an ack
    def on_open_deal(ack):
        ack()

    @bolt.action("edit")
    def on_edit(ack, body, action):
        ack()
        user = body["user"]["id"]
        if user not in approvers:
            refuse(body, "Only approvers can edit a draft.")
            return
        with session_factory() as s:
            m = s.get(Message, int(action["value"]))
            subject, text, status = m.subject, body_without_footer(m.body or "", company), m.status
        if status != "draft":
            refuse(body, f"This draft is no longer open ({status}).")
            return
        card = card_of(body)
        meta = {"message_id": int(action["value"]), "channel": card["channel"], "ts": card["ts"]}
        footer = ending(company)
        slack.views_open(
            trigger_id=body["trigger_id"],
            view={
                "type": "modal",
                "callback_id": "edit_draft",
                "private_metadata": json.dumps(meta),
                "title": {"type": "plain_text", "text": "Edit draft"},
                "submit": {"type": "plain_text", "text": "Approve and send"},
                "close": {"type": "plain_text", "text": "Cancel"},
                "blocks": [
                    plain(f"Subject: {subject}"),
                    {
                        "type": "input",
                        "block_id": "body",
                        "label": {"type": "plain_text", "text": "Email"},
                        "element": {
                            "type": "plain_text_input",
                            "action_id": "text",
                            "multiline": True,
                            "max_length": 2900,
                            "initial_value": text,
                        },
                    },
                    note("Added automatically and can't be edited:\n" + footer),
                ],
            },
        )

    @bolt.view("edit_draft")
    def on_edit_submit(ack, body, view):
        user = body["user"]["id"]
        meta = json.loads(view["private_metadata"])
        text = view["state"]["values"]["body"]["text"]["value"] or ""
        if user not in approvers:
            ack(response_action="errors", errors={"body": "Only approvers can approve a draft."})
            return
        with session_factory() as s:
            cold = s.get(Message, meta["message_id"]).answers_message_id is None
        if problems := copy_problems(with_footer(text, company), cold=cold, company=company):
            why = ", ".join(p.replace("_", " ") for p in problems)
            ack(response_action="errors", errors={"body": f"This breaks the email rules: {why}."})
            return
        ack()
        queue(action="approve", by=user, edited_body=text, **meta)

    @bolt.action("booking_confirm")
    def on_booking_confirm(ack, body, action):
        ack()
        user = body["user"]["id"]
        if user not in approvers:
            refuse(body, "Only approvers can book a meeting.")
            return
        cid, stamp = action["value"].split("|")
        when = datetime.fromtimestamp(int(stamp), UTC).isoformat()
        queue(action="booking_confirm", by=user, contact_id=int(cid), starts_at=when, **card_of(body))

    @bolt.action("booking_time")
    def on_booking_time(ack, body, action):
        ack()
        user = body["user"]["id"]
        if user not in approvers:
            refuse(body, "Only approvers can book a meeting.")
            return
        card = card_of(body)
        cid, _, stamp = action["value"].partition("|")
        meta = {"contact_id": int(cid), "channel": card["channel"], "ts": card["ts"]}
        on_reply_card = any(
            e.get("action_id") == "approve"
            for b in card["blocks"]
            if b.get("type") == "actions"
            for e in b.get("elements", [])
        )
        if on_reply_card:
            meta["in_thread"] = True  # the reply card keeps its Send button; the booking is told below it
        picker = {"type": "datetimepicker", "action_id": "at"}
        if stamp.isdigit():
            picker["initial_date_time"] = int(stamp)  # our reading of what they said; a person checks it
        slack.views_open(
            trigger_id=body["trigger_id"],
            view={
                "type": "modal",
                "callback_id": "booking_time",
                "private_metadata": json.dumps(meta),
                "title": {"type": "plain_text", "text": "Meeting time"},
                "submit": {"type": "plain_text", "text": "Book it"},
                "close": {"type": "plain_text", "text": "Cancel"},
                "blocks": [
                    {
                        "type": "input",
                        "block_id": "when",
                        "label": {"type": "plain_text", "text": "When is the meeting?"},
                        "element": picker,
                        "hint": {
                            "type": "plain_text",
                            "text": "In your own time zone. The card shows Pacific.",
                        },
                    }
                ],
            },
        )

    @bolt.view("booking_time")
    def on_booking_time_submit(ack, body, view):
        user = body["user"]["id"]
        meta = json.loads(view["private_metadata"])
        if user not in approvers:
            ack(response_action="errors", errors={"when": "Only approvers can book a meeting."})
            return
        stamp = (view["state"]["values"].get("when", {}).get("at") or {}).get("selected_date_time")
        if not stamp:
            ack(response_action="errors", errors={"when": "Pick the meeting's date and time."})
            return
        when = datetime.fromtimestamp(int(stamp), UTC)
        if when <= datetime.now(UTC):
            ack(
                response_action="errors", errors={"when": "That time has passed. Pick the real meeting time."}
            )
            return
        ack()
        queue(action="booking_confirm", by=user, starts_at=when.isoformat(), **meta)

    @bolt.command("/bdr")
    def on_command(ack, command):
        user, word = command["user_id"], (command.get("text") or "").strip().lower()
        if word == "pause":  # anyone, and at once: the flag is set here, not in a job
            with session_factory.begin() as s:
                s.merge(Flag(name="sending_paused", value="true"))
                enqueue(s, "chat_action", {"action": "pause", "by": user})
            ack("Sending is paused. Nothing goes out until an admin runs `/bdr resume`.")
        elif word == "resume":
            if user not in admins:
                ack("Only an admin can resume sending.")
                return
            queue(action="resume", by=user)
            ack("Resuming. Every waiting email is checked again before it goes out.")
        else:
            ack(HELP)

    return bolt


def _already(wf, message_id: int, result: str) -> str:
    with wf.sf() as s:
        a = s.query(Approval).filter(Approval.message_id == message_id).order_by(Approval.id.desc()).first()
    if a is None:
        return f"This draft is no longer open ({result.removeprefix('already_')})."
    verbs = {"approved": "approved", "rejected": "rejected", "handling": "taken over"}
    verb = verbs.get(a.decision, a.decision)
    return f"Already {verb} by <@{a.decided_by}>."


def chat_action_handlers(wf, chat) -> dict:
    """The job that runs a click through the Workflow, then shows on the card what happened."""

    def run(p: dict) -> None:
        action, by = p["action"], p["by"]
        mid, cid = p.get("message_id"), p.get("contact_id")
        if action == "pause":
            wf.pause_all(by)
            return
        if action == "resume":
            wf.resume_all(by)
            return
        if action == "approve":
            result = wf.approve(mid, by, edited_body=p.get("edited_body"))
            if result.startswith("copy_problems:"):
                chat.tell(by, f"Not sent. The edit breaks the email rules: {result.split(':', 1)[1]}.")
                return
            edited = " with edits" if p.get("edited_body") is not None else ""
            text = {
                "approved": f"Approved{edited} by <@{by}>. Sending.",
                "expired": "This draft expired, so it was not sent. A new draft is on its way.",
            }.get(result) or _already(wf, mid, result)
        elif action == "reject":
            result = wf.reject(mid, by)
            text = f"Rejected by <@{by}>." if result == "rejected" else _already(wf, mid, result)
        elif action == "handle_myself":
            result = wf.handle_myself(mid, by)
            text = (
                f"<@{by}> is handling this reply. Nothing is drafted for this person until it is handed back."
                if result == "handling"
                else _already(wf, mid, result)
            )
        elif action == "stop_contact":
            wf.decide(cid, "stop", by)
            text = f"Stopped by <@{by}>. Nothing more goes to this person."
        elif action in ("hand_back", "close"):
            wf.decide(cid, action, by)
            text = f"Handed back by <@{by}>." if action == "hand_back" else f"Closed by <@{by}>."
        elif action == "booking_confirm":
            when = datetime.fromisoformat(p["starts_at"])
            result = wf.confirm_booking(cid, when, by)
            if result == "booked":
                text = f"Booked for {when_text(when)} by <@{by}>. The meeting and deal go to HubSpot."
                if wf.calendar is not None:
                    text += " The calendar invite goes out first."
            elif result == "already_booked":
                who, at = wf.booking_of(cid)
                text = f"Already booked for {when_text(at)} by {f'<@{who}>' if who else 'someone else'}."
            else:
                text = "Not booked: this person is suppressed."
        elif action == "take_call":
            text = {
                "taken": f"<@{by}> has this one. ALF writes nothing until it is handed back.",
                "already_answered": "ALF already answered by email. A call is still welcome.",
                "already_taken": "Someone already has this one.",
            }.get(wf.take_call(cid, by), "This conversation is already closed.")
        elif action.startswith("call_"):
            outcome = {"call_no_answer": "no_answer", "call_booked": "booked", "call_stop": "stop"}[action]
            wf.on_call_outcome(cid, outcome)
            text = {
                "no_answer": f"No answer, logged by <@{by}>. The emails carry on.",
                "booked": f"Booked by <@{by}>. A card asks for the meeting time; HubSpot waits for it.",
                "stop": f"Stopped by phone, logged by <@{by}>.",
            }[outcome]
        else:
            raise ValueError(f"unknown chat action {action}")
        if p.get("channel") and p.get("ts"):
            if p.get("in_thread"):
                chat.post_in_thread(p["channel"], p["ts"], text)
            else:
                chat.finish_card(p["channel"], p["ts"], text, p.get("blocks"))

    return {"chat_action": run}
