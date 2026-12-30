"""One-time Gmail sign-in for a sending inbox, run on a laptop: `bdr.cli gmail-login <inbox>`.

Google's loopback flow for desktop apps, with PKCE: a browser opens, you sign in as the inbox and allow
send and read (and, for the account executive's inbox, its calendar), and Google redirects to a
one-shot listener on 127.0.0.1. The refresh token is merged into GMAIL_REFRESH_TOKENS in .env and never
printed."""

import base64
import hashlib
import json
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from bdr.adapters.calendar import CALENDAR_SCOPES
from bdr.adapters.gmail import API, SCOPES, TOKEN_URL
from bdr.config import Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
ENV_KEY = "GMAIL_REFRESH_TOKENS"


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def scopes_for(inbox: str, account_executive: str) -> tuple[str, ...]:
    """Every inbox allows send and read; the account executive's also allows its calendar."""
    if account_executive and inbox.lower() == account_executive.lower():
        return SCOPES + CALENDAR_SCOPES
    return SCOPES


def auth_url(client_id: str, redirect_uri: str, inbox: str, challenge: str, state: str, scopes=SCOPES) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",  # a refresh token
        "prompt": "consent",  # always issue one, even if allowed before
        "login_hint": inbox,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange(
    settings: Settings, code: str, redirect_uri: str, verifier: str, inbox: str, http=None, scopes=SCOPES
) -> str:
    """Trades the code for a refresh token, then checks it signs in as `inbox`. Returns the token."""
    http = http or httpx.Client(timeout=30)
    r = http.post(
        TOKEN_URL,
        data={
            "client_id": settings.gmail_client_id,
            "client_secret": settings.gmail_client_secret.get_secret_value(),
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    if r.status_code >= 400:
        raise RuntimeError(f"Google refused the sign-in ({r.json().get('error', r.status_code)}).")
    body = r.json()
    if not body.get("refresh_token"):
        raise RuntimeError(
            "Google returned no refresh token. Remove the app's access in the account and retry."
        )
    granted = set(body.get("scope", "").split())
    if missing := set(scopes) - granted:
        raise RuntimeError(f"Every permission is needed; missing {', '.join(sorted(missing))}. Retry.")
    profile = http.get(f"{API}/profile", headers={"Authorization": f"Bearer {body['access_token']}"}).json()
    if (profile.get("emailAddress") or "").lower() != inbox.lower():
        raise RuntimeError(f"You signed in as {profile.get('emailAddress')}, not {inbox}. Retry as {inbox}.")
    return body["refresh_token"]


def save_token(env_path: Path, inbox: str, token: str) -> None:
    """Merges {inbox: token} into GMAIL_REFRESH_TOKENS in .env, keeping every other line as it was."""
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    tokens: dict[str, str] = {}
    for line in lines:
        if line.startswith(f"{ENV_KEY}="):
            value = line.split("=", 1)[1].strip().strip("'")
            tokens = json.loads(value) if value else {}
    tokens[inbox.lower()] = token
    new = f"{ENV_KEY}='{json.dumps(tokens, separators=(',', ':'))}'"
    if any(line.startswith(f"{ENV_KEY}=") for line in lines):
        lines = [new if line.startswith(f"{ENV_KEY}=") else line for line in lines]
    else:
        lines.append(new)
    env_path.write_text("\n".join(lines) + "\n")


def login(settings: Settings, inbox: str, env_path: Path = Path(".env"), account_executive: str = "") -> str:
    if not settings.gmail_client_id or not settings.gmail_client_secret.get_secret_value():
        raise RuntimeError("Set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env first.")
    verifier, challenge = pkce()
    state = secrets.token_urlsafe(16)
    got: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if query.get("state") == state:
                got.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and go back to the terminal.")

        def log_message(self, format, *args):  # the redirect URL holds the code: never log it
            pass

    server = HTTPServer(("127.0.0.1", 0), Callback)
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    scopes = scopes_for(inbox, account_executive)
    url = auth_url(settings.gmail_client_id, redirect_uri, inbox, challenge, state, scopes)
    allow = "send, read and calendar" if scopes != SCOPES else "send and read"
    print(f"Opening the browser. Sign in as {inbox} and allow {allow}.\nIf it doesn't open: {url}")
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        server.handle_request()
    server.server_close()
    if "error" in got:
        raise RuntimeError(f"Sign-in was cancelled or refused ({got['error']}).")
    token = exchange(settings, got["code"], redirect_uri, verifier, inbox, scopes=scopes)
    save_token(env_path, inbox, token)
    return f"Saved the token for {inbox} in {env_path} ({ENV_KEY}). It was not printed."
