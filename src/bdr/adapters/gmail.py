"""Sending and reading mail through the Gmail API, one Google Workspace inbox per sender.

- Sent means Gmail shows the email in the Sent folder, not just that the send call answered.
- An unclear send (a timeout, a 5xx) is looked for in Sent; nothing is ever resent from here.
- Follow-ups carry the thread's `threadId`, `In-Reply-To` and `References`.
- Replies and bounces are polled with `history.list`, falling back to a dated inbox search.
- In proof mode every recipient must be on ALLOWED_RECIPIENTS, and no inbox may be on a protected domain.

Tokens are refresh tokens from `bdr.cli gmail-login`, in GMAIL_REFRESH_TOKENS. They travel only in the
form body to Google's token endpoint; access tokens only in a header. Neither is ever logged."""

import base64
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, getaddresses, parseaddr
from html import unescape

import httpx
import yaml

from bdr.adapters.hubspot import PROTECTED_FILE
from bdr.adapters.mailer import InboundEmail, MailEvent, MailRejected
from bdr.company import CompanyProfile
from bdr.config import Settings
from bdr.jobs import ServiceDown

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # request lines never reach the logs

API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = ("https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly")
RETRY_WAITS = (1, 2, 4)  # seconds; reads only, never a send
BOUNCE_SENDERS = ("mailer-daemon", "postmaster")
# Gmail replaces our Message-ID with its own, so a bounce quotes Gmail's; we stored that one once sent.
QUOTED_MESSAGE_ID = re.compile(r"^\s*Message-ID:\s*(<[^>\s]+>)", re.I | re.M)


class GmailRefused(RuntimeError):
    """The Gmail setup is unsafe or incomplete; the worker refuses to start."""


class SignInFailed(MailRejected):
    """Google refused an inbox's token, so nothing was sent. Run `bdr.cli gmail-login` for it again."""


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _headers(msg: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}


def _parts(part: dict):
    yield part
    for p in part.get("parts") or []:
        yield from _parts(p)


def _text(msg: dict) -> tuple[str, bool]:
    """The plain text of a message (HTML stripped if that is all there is), and whether it has files."""
    plain, html, files = [], [], False
    for p in _parts(msg.get("payload", {})):
        if p.get("filename"):
            files = True
            continue
        data = (p.get("body") or {}).get("data")
        if not data:
            continue
        text = _b64(data).decode("utf-8", "replace")
        mime = p.get("mimeType", "")
        if mime == "text/plain":
            plain.append(text)
        elif mime == "text/html":
            html.append(text)
        elif mime in ("message/delivery-status", "text/rfc822-headers", "message/rfc822"):
            plain.append(text)
    if plain:
        return "\n".join(plain).strip(), files
    stripped = re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", "\n".join(html), flags=re.S | re.I)
    return re.sub(r"[ \t]+", " ", unescape(stripped)).strip(), files


def _is_auto(h: dict[str, str]) -> bool:
    return (
        h.get("auto-submitted", "no").lower() != "no"
        or "x-autoreply" in h
        or "x-autorespond" in h
        or h.get("precedence", "").lower() in ("auto_reply", "bulk", "junk")
    )


class GmailMailer:
    polls = True

    def __init__(
        self,
        settings: Settings,
        company: CompanyProfile,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] | None = None,
        check: bool = True,
    ):
        self.settings, self.company = settings, company
        self.sleep, self.now = sleep, clock or (lambda: datetime.now(UTC))
        self.http = client or httpx.Client(timeout=30)
        self._tokens = self._refresh_tokens()
        self._access: dict[str, tuple[str, datetime]] = {}
        self._history: dict[str, str] = {}  # inbox -> last history ID seen
        self.inbox_problems: dict[str, str] = {}  # inbox -> why it can't sign in; the others carry on
        self._check_inboxes()
        if check:
            for inbox in self._tokens:
                try:
                    self.check_inbox(inbox)
                except SignInFailed:  # recorded in inbox_problems; a wrong account still refuses
                    pass

    # ------------------------------------------------------------------ setup checks

    def _refresh_tokens(self) -> dict[str, str]:
        raw = self.settings.gmail_refresh_tokens.get_secret_value()
        if not self.settings.gmail_client_id or not self.settings.gmail_client_secret.get_secret_value():
            raise GmailRefused("GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET must be set.")
        try:
            tokens = {k.strip().lower(): v for k, v in json.loads(raw or "{}").items() if v}
        except (ValueError, AttributeError) as e:
            raise GmailRefused("GMAIL_REFRESH_TOKENS is not a JSON object of inbox to token.") from e
        missing = [i.email for i in self.company.sending_inboxes if i.email.lower() not in tokens]
        if missing:
            raise GmailRefused(f"No Gmail token for {', '.join(missing)}. Run bdr.cli gmail-login for each.")
        return {i.email.lower(): tokens[i.email.lower()] for i in self.company.sending_inboxes}

    def _check_inboxes(self) -> None:
        if not self.company.sending_inboxes:
            raise GmailRefused("The company profile lists no sending_inboxes.")
        if self.settings.mode != "proof":
            return
        try:
            protected = {d.lower() for d in yaml.safe_load(PROTECTED_FILE.read_text())["sender_domains"]}
        except Exception as e:
            raise GmailRefused(f"The protected domain list could not be read ({e}). Refusing.") from e
        for inbox in self._tokens:
            if inbox.rpartition("@")[2] in protected:
                raise GmailRefused(f"{inbox} is on a protected domain and is never used in proof mode.")

    def check_inbox(self, inbox: str) -> str:
        """The token signs in as this inbox, not some other account. Returns the address Google reports."""
        address = (self._get(inbox, "/profile").get("emailAddress") or "").lower()
        if address != inbox.lower():
            raise GmailRefused(f"The token for {inbox} signs in as {address or 'nobody'}. Refusing.")
        return address

    # ------------------------------------------------------------------ plumbing

    def _token(self, inbox: str) -> str:
        inbox = inbox.lower()
        cached = self._access.get(inbox)
        if cached and cached[1] > self.now() + timedelta(minutes=2):
            return cached[0]
        if inbox not in self._tokens:
            raise SignInFailed(f"{inbox} is not a configured sending inbox.")
        form = {
            "client_id": self.settings.gmail_client_id,
            "client_secret": self.settings.gmail_client_secret.get_secret_value(),
            "refresh_token": self._tokens[inbox],
            "grant_type": "refresh_token",
        }
        try:
            r = self.http.post(TOKEN_URL, data=form)
        except httpx.TransportError as e:
            raise ServiceDown(f"Google sign-in unreachable: {type(e).__name__}") from e
        if r.status_code >= 500 or r.status_code == 429:
            raise ServiceDown(f"Google sign-in {r.status_code}")
        if r.status_code >= 400:
            error = r.json().get("error", "") if r.content else ""
            self.inbox_problems[inbox] = f"Google refused its token ({error})"
            raise SignInFailed(f"Google refused the token for {inbox} ({error}). Run bdr.cli gmail-login.")
        self.inbox_problems.pop(inbox, None)
        body = r.json()
        self._access[inbox] = (
            body["access_token"],
            self.now() + timedelta(seconds=body.get("expires_in", 3600)),
        )
        return body["access_token"]

    def _get(self, inbox: str, path: str, params=None, missing_ok: bool = False):
        for attempt in range(len(RETRY_WAITS) + 1):
            headers = {"Authorization": f"Bearer {self._token(inbox)}"}
            try:
                r = self.http.get(API + path, params=params, headers=headers)
            except httpx.TransportError as e:
                raise ServiceDown(f"Gmail unreachable: {type(e).__name__}") from e
            if r.status_code == 401 and attempt == 0:
                self._access.pop(inbox.lower(), None)
                continue
            if r.status_code == 429 or r.status_code >= 500 or _rate_limited(r):
                if attempt < len(RETRY_WAITS):
                    self.sleep(RETRY_WAITS[attempt])
                    continue
                raise ServiceDown(f"Gmail {r.status_code} on {path.split('/')[1]}")
            if r.status_code == 404 and missing_ok:
                return None
            if r.status_code >= 400:
                raise RuntimeError(f"Gmail {r.status_code} on {path.split('/')[1]}: {_error(r)}")
            return r.json()
        raise ServiceDown(f"Gmail kept refusing {path.split('/')[1]}")

    # ------------------------------------------------------------------ sending

    def _inbox_of(self, message) -> str:
        sender = (message.sender or "").lower()
        if sender not in self._tokens:
            raise MailRejected(f"{sender or 'no inbox'} is not a configured sending inbox.")
        return sender

    def _check_recipients(self, contact, message) -> None:
        if self.settings.mode != "proof":
            return
        allowed = self.settings.allowed_recipient_set
        bad = [a for a in [contact.email, *(message.cc or [])] if a.strip().lower() not in allowed]
        if bad:
            raise MailRejected(f"refused: {', '.join(bad)} not on ALLOWED_RECIPIENTS")

    def _build(self, contact, message, references: list[str]) -> str:
        sender = self._inbox_of(message)
        mail = EmailMessage()
        mail["From"] = formataddr((self.company.signoff.name, sender))  # the full name, as signed
        mail["To"] = contact.email
        if message.cc:
            mail["Cc"] = ", ".join(message.cc)
        mail["Subject"] = message.subject or ""
        mail["Date"] = format_datetime(self.now())
        mail["Message-ID"] = message.rfc822_id
        if references:
            mail["In-Reply-To"] = references[-1]
            mail["References"] = " ".join(references)
        mail.set_content(message.body or "")
        return base64.urlsafe_b64encode(mail.as_bytes()).decode()

    def _send(self, contact, message, thread_ref: str | None, references: list[str]) -> str:
        self._check_recipients(contact, message)
        if not message.rfc822_id:
            raise MailRejected("an email needs its Message-ID before sending, so it can be found later")
        inbox = self._inbox_of(message)
        body = {"raw": self._build(contact, message, references)}
        if thread_ref:
            body["threadId"] = thread_ref
        headers = {"Authorization": f"Bearer {self._token(inbox)}"}  # sign-in fails before anything is sent
        try:
            r = self.http.post(API + "/messages/send", json=body, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:  # never reached Google: nothing was sent
            raise MailRejected(f"Gmail unreachable: {type(e).__name__}") from e
        # Any other transport error (a timeout mid-request) propagates: the workflow looks in Sent.
        if r.status_code >= 500:
            raise RuntimeError(f"Gmail {r.status_code} on send: it may or may not have gone out")
        if r.status_code >= 400:  # refused: a bad request, a rate limit or a lost permission
            raise MailRejected(f"Gmail refused the send ({r.status_code}): {_error(r)}")
        return r.json()["id"]

    def send_first(self, contact, message) -> str:
        return self._send(contact, message, None, [])

    def send_in_thread(self, contact, message, thread_ref: str, references=()) -> str:
        return self._send(contact, message, thread_ref, list(references))

    def pause_contact(self, contact) -> None:
        """Gmail sends at once, so nothing waits at the provider to be recalled."""

    def _sent_event(self, inbox: str, gmail_id: str) -> MailEvent | None:
        msg = self._get(
            inbox,
            f"/messages/{gmail_id}",
            params={"format": "metadata", "metadataHeaders": ["Message-ID"]},
            missing_ok=True,
        )
        if not msg or "SENT" not in (msg.get("labelIds") or []):
            return None
        at = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, UTC) if msg.get("internalDate") else None
        return MailEvent(
            kind="sent",
            provider_id=msg["id"],
            thread_ref=msg.get("threadId"),
            rfc822_id=_headers(msg).get("message-id"),
            at=at,
        )

    def check_sent(self, contact, message) -> MailEvent | None:
        if not message.provider_id or (message.sender or "").lower() not in self._tokens:
            return None
        return self._sent_event(message.sender.lower(), message.provider_id)

    def find_sent(self, contact, message) -> MailEvent | None:
        """After an unclear send: is it in this inbox's Sent folder? Only an exact single match counts."""
        inbox = (message.sender or "").lower()
        if inbox not in self._tokens:
            return None
        searches = []
        if message.rfc822_id:
            searches.append(f"rfc822msgid:{message.rfc822_id}")
        if message.dispatched_at and message.subject:
            after = int((message.dispatched_at - timedelta(minutes=5)).timestamp())
            subject = message.subject.replace('"', "")
            searches.append(f'to:{contact.email} subject:"{subject}" after:{after}')
        for q in searches:
            found = self._get(inbox, "/messages", params={"q": q, "labelIds": "SENT", "maxResults": 5})
            ids = [m["id"] for m in (found or {}).get("messages") or []]
            if len(ids) == 1:
                return self._sent_event(inbox, ids[0])
            if len(ids) > 1:
                return None  # more than one match is not certain: a person decides
        return None

    # ------------------------------------------------------------------ reading

    def _new_ids(self, inbox: str, since: datetime | None) -> list[str]:
        start = self._history.get(inbox)
        if start:
            ids, page = [], None
            while True:
                params = {"startHistoryId": start, "historyTypes": "messageAdded", "labelId": "INBOX"}
                if page:
                    params["pageToken"] = page
                r = self._get(inbox, "/history", params=params, missing_ok=True)
                if r is None:  # the history ID expired: search by date instead
                    break
                for h in r.get("history") or []:
                    ids += [a["message"]["id"] for a in h.get("messagesAdded") or []]
                self._history[inbox] = r.get("historyId", self._history[inbox])
                page = r.get("nextPageToken")
                if not page:
                    return ids
        self._history[inbox] = self._get(inbox, "/profile")["historyId"]  # before listing: no gap
        after = int((since or self.now() - timedelta(days=1)).timestamp())
        ids, page = [], None
        while True:
            params = {"q": f"in:inbox after:{after}", "maxResults": 100}
            if page:
                params["pageToken"] = page
            r = self._get(inbox, "/messages", params=params)
            ids += [m["id"] for m in r.get("messages") or []]
            page = r.get("nextPageToken")
            if not page:
                return ids

    def _event(self, inbox: str, msg: dict) -> MailEvent | None:
        h = _headers(msg)
        sender = parseaddr(h.get("from", ""))[1].lower()
        if not sender or sender == inbox:
            return None
        text, files = _text(msg)
        local = sender.partition("@")[0]
        report = "report-type=delivery-status" in h.get("content-type", "").replace(" ", "").lower()
        if local in BOUNCE_SENDERS or report:
            ours = QUOTED_MESSAGE_ID.findall(text)  # the original's headers, quoted in the bounce
            return MailEvent(
                kind="bounce",
                thread_ref=msg.get("threadId"),
                rfc822_id=ours[0] if ours else None,
                email=(h.get("x-failed-recipients") or "").split(",")[0].strip().lower() or None,
            )
        inbound = InboundEmail(
            provider_id=msg["id"],
            thread_ref=msg.get("threadId"),
            rfc822_id=h.get("message-id"),
            from_email=sender,
            to=[a for _, a in getaddresses([h.get("to", "")]) if a],
            cc=[a for _, a in getaddresses([h.get("cc", "")]) if a],
            new_text=text,
            raw=text,
            has_attachments=files,
            is_auto=_is_auto(h),
        )
        return MailEvent(kind="reply", provider_id=msg["id"], thread_ref=msg.get("threadId"), inbound=inbound)

    def fetch_events(self, since) -> list[MailEvent]:
        """New replies and bounces in every inbox. An inbox that can't sign in is skipped (and listed in
        inbox_problems); the others are still read."""
        events = []
        for inbox in self._tokens:
            try:
                ids = self._new_ids(inbox, since)
            except SignInFailed:
                continue
            for gmail_id in dict.fromkeys(ids):
                msg = self._get(inbox, f"/messages/{gmail_id}", params={"format": "full"}, missing_ok=True)
                if msg and (event := self._event(inbox, msg)):
                    events.append(event)
        return events

    def trial_ends_on(self):
        return self.settings.gmail_trial_ends


def _rate_limited(r: httpx.Response) -> bool:
    return r.status_code == 403 and "ratelimitexceeded" in r.text.lower().replace(" ", "")


def _error(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("message", ""))[:300]
    except (ValueError, AttributeError):
        return r.text[:300]
