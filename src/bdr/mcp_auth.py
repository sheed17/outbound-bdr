"""Sign-in for ALF's MCP server. People sign in with Slack, as themselves.

The MCP server is its own OAuth authorization server (the MCP SDK's routes). Its /authorize sends the
person to Sign in with Slack; Slack returns them to /slack/oauth/callback, where we exchange Slack's code,
ask Slack who they are, check the workspace, and only then hand the MCP client our own code. Our access
and refresh tokens are random, stored only as SHA-256 hashes, and carry the Slack user id as `subject`.

Anyone can register a client, and a person already signed in to Slack is sent straight back. So a code only
ever goes to `mcp_redirect_uris` (Claude's own callbacks): checked at registration, at /authorize and again
before the code is handed over. Without that, a link could send a rep's access to someone else.

Slack tokens are never stored: we use the one we get only to ask who signed in."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.config import Settings
from bdr.models import McpGrant

SLACK_AUTHORIZE = "https://slack.com/openid/connect/authorize"
SLACK_TOKEN = "https://slack.com/api/openid.connect.token"
SLACK_USERINFO = "https://slack.com/api/openid.connect.userInfo"
CALLBACK_PATH = "/slack/oauth/callback"
SCOPE = "alf"
PENDING_FOR = timedelta(minutes=10)
CODE_FOR = timedelta(minutes=5)
ACCESS_FOR = timedelta(hours=8)
REFRESH_FOR = timedelta(days=30)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _epoch(when: datetime) -> int:
    return int(when.timestamp())


class SignInRefused(Exception):
    """Slack said no, or the person is not in our workspace. Shown to them in plain words."""


class SlackSignIn(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, settings: Settings, session_factory: sessionmaker[Session], http=None, clock=None):
        self.settings, self.sf = settings, session_factory
        self.http = http or httpx.Client(timeout=20)
        self.now = clock or (lambda: datetime.now(UTC))
        self.callback = settings.public_url.rstrip("/") + CALLBACK_PATH
        self.allowed_redirects = {u.strip() for u in settings.mcp_redirect_uris.split(",") if u.strip()}

    def _redirect_allowed(self, uri) -> bool:
        return str(uri) in self.allowed_redirects  # exact match: no prefixes, no wildcards

    # ------------------------------------------------------------------ storage

    def _put(self, s: Session, kind: str, key: str, expires: datetime | None, **fields) -> None:
        s.add(McpGrant(kind=kind, key=key, expires_at=expires, created_at=self.now(), **fields))

    def _get(self, s: Session, kind: str, key: str) -> McpGrant | None:
        g = s.scalar(select(McpGrant).where(McpGrant.kind == kind, McpGrant.key == key))
        if g is None or (g.expires_at is not None and g.expires_at <= self.now()):
            return None
        return g

    # ------------------------------------------------------------------ clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.sf() as s:
            g = self._get(s, "client", client_id)
            return OAuthClientInformationFull.model_validate(g.data) if g else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = client_info.redirect_uris or []
        if not uris or not all(self._redirect_allowed(u) for u in uris):
            raise RegistrationError(
                error="invalid_redirect_uri", error_description="Only Claude can connect to ALF."
            )
        client_info.scope = SCOPE  # the only scope there is; what a person may do is checked per tool
        with self.sf.begin() as s:
            self._put(s, "client", client_info.client_id, None, data=client_info.model_dump(mode="json"))

    # ------------------------------------------------------------------ the Slack round trip

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self._redirect_allowed(params.redirect_uri):
            raise AuthorizeError(error="invalid_request", error_description="Only Claude can connect to ALF.")
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(16)
        pending = {
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "code_challenge": params.code_challenge,
            "client_state": params.state,
            "scopes": params.scopes or [SCOPE],
            "resource": params.resource,
            "nonce": nonce,
        }
        with self.sf.begin() as s:
            self._put(s, "pending", state, self.now() + PENDING_FOR, client_id=client.client_id, data=pending)
        query = {
            "response_type": "code",
            "scope": "openid profile",
            "client_id": self.settings.slack_client_id,
            "state": state,
            "nonce": nonce,
            "redirect_uri": self.callback,
        }
        if self.settings.slack_team_id:
            query["team"] = self.settings.slack_team_id
        return f"{SLACK_AUTHORIZE}?{urlencode(query)}"

    def finish(self, state: str, slack_code: str | None, error: str | None = None) -> str:
        """Slack sent the person back. Returns where to send them next: the MCP client, with our code."""
        with self.sf.begin() as s:
            g = self._get(s, "pending", state)
            if g is None:
                raise SignInRefused("This sign-in expired or was already used. Start again from Claude.")
            pending, client_id = dict(g.data), g.client_id
            s.delete(g)  # one use only
        if not self._redirect_allowed(pending["redirect_uri"]):  # the list may have changed since
            raise SignInRefused("Only Claude can connect to ALF.")
        if error or not slack_code:
            raise SignInRefused(f"Slack did not sign you in ({error or 'no code'}).")
        user = self._who_signed_in(slack_code)
        code = secrets.token_urlsafe(32)
        data = {**pending, "user_name": user["name"]}
        with self.sf.begin() as s:
            self._put(
                s,
                "code",
                _hash(code),
                self.now() + CODE_FOR,
                client_id=client_id,
                user_id=user["id"],
                data=data,
            )
        return construct_redirect_uri(pending["redirect_uri"], code=code, state=pending["client_state"])

    def _who_signed_in(self, slack_code: str) -> dict:
        form = {
            "client_id": self.settings.slack_client_id,
            "client_secret": self.settings.slack_client_secret.get_secret_value(),
            "code": slack_code,
            "redirect_uri": self.callback,
            "grant_type": "authorization_code",
        }
        try:
            tok = self.http.post(SLACK_TOKEN, data=form).json()
            if not tok.get("ok"):
                raise SignInRefused(f"Slack refused the sign-in ({tok.get('error', 'unknown')}).")
            info = self.http.get(
                SLACK_USERINFO, headers={"Authorization": f"Bearer {tok['access_token']}"}
            ).json()
        except httpx.HTTPError as e:
            raise SignInRefused(f"Slack could not be reached ({type(e).__name__}). Try again.") from e
        if not info.get("ok"):
            raise SignInRefused(f"Slack would not say who you are ({info.get('error', 'unknown')}).")
        team, user = info.get("https://slack.com/team_id"), info.get("https://slack.com/user_id")
        if not user or (self.settings.slack_team_id and team != self.settings.slack_team_id):
            raise SignInRefused("Only people in our Slack workspace can use ALF.")
        return {"id": user, "name": info.get("name") or user}

    # ------------------------------------------------------------------ codes and tokens

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        with self.sf() as s:
            g = self._get(s, "code", _hash(authorization_code))
            if g is None or g.client_id != client.client_id:
                return None
            d = g.data
            return AuthorizationCode(
                code=authorization_code,
                scopes=d["scopes"],
                expires_at=float(_epoch(g.expires_at)),
                client_id=g.client_id,
                code_challenge=d["code_challenge"],
                redirect_uri=d["redirect_uri"],
                redirect_uri_provided_explicitly=d["redirect_uri_provided_explicitly"],
                resource=d.get("resource"),
                subject=g.user_id,
            )

    def _issue(self, s: Session, client_id: str, user_id: str, scopes: list[str], resource) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        resource = resource or self.settings.public_url.rstrip("/") + "/mcp"  # tokens are only for us
        data = {"scopes": scopes, "resource": resource}
        self._put(
            s,
            "access",
            _hash(access),
            self.now() + ACCESS_FOR,
            client_id=client_id,
            user_id=user_id,
            data=data,
        )
        self._put(
            s,
            "refresh",
            _hash(refresh),
            self.now() + REFRESH_FOR,
            client_id=client_id,
            user_id=user_id,
            data=data,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=int(ACCESS_FOR.total_seconds()),
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        with self.sf.begin() as s:
            g = self._get(s, "code", _hash(authorization_code.code))
            if g is None:
                raise TokenError(error="invalid_grant", error_description="code already used or expired")
            s.delete(g)
            return self._issue(
                s, client.client_id, g.user_id, authorization_code.scopes, authorization_code.resource
            )

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        with self.sf() as s:
            g = self._get(s, "refresh", _hash(refresh_token))
            if g is None or g.client_id != client.client_id:
                return None
            return RefreshToken(
                token=refresh_token,
                client_id=g.client_id,
                scopes=g.data["scopes"],
                expires_at=_epoch(g.expires_at),
                resource=g.data.get("resource"),
                subject=g.user_id,
            )

    async def exchange_refresh_token(
        self, client, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        with self.sf.begin() as s:  # rotate both
            g = self._get(s, "refresh", _hash(refresh_token.token))
            if g is None:
                raise TokenError(error="invalid_grant", error_description="refresh token expired or revoked")
            s.delete(g)
            return self._issue(
                s, client.client_id, g.user_id, scopes or refresh_token.scopes, refresh_token.resource
            )

    async def load_access_token(self, token: str) -> AccessToken | None:
        with self.sf() as s:
            g = self._get(s, "access", _hash(token))
            if g is None:
                return None
            return AccessToken(
                token=token,
                client_id=g.client_id,
                scopes=g.data["scopes"],
                expires_at=_epoch(g.expires_at),
                resource=g.data.get("resource"),
                subject=g.user_id,
            )

    async def revoke_token(self, token) -> None:
        """Signs this person's client out entirely: every access and refresh token it holds."""
        with self.sf.begin() as s:
            g = s.scalar(select(McpGrant).where(McpGrant.key == _hash(token.token)))
            if g is None:
                return
            s.execute(
                delete(McpGrant).where(
                    McpGrant.kind.in_(("access", "refresh")),
                    McpGrant.client_id == g.client_id,
                    McpGrant.user_id == g.user_id,
                )
            )

    def sweep(self) -> None:
        """Drops expired sign-ins, codes and tokens."""
        with self.sf.begin() as s:
            s.execute(
                delete(McpGrant).where(McpGrant.expires_at.is_not(None), McpGrant.expires_at <= self.now())
            )
