"""Settings from the environment. One field per line of .env.example."""

from datetime import date
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROOF_COMPANY = "demo"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mode: Literal["proof", "live"] = "proof"
    company: str = PROOF_COMPANY
    demo_mode: bool = False
    database_url: str = "postgresql+psycopg://bdr:bdr@localhost:5433/bdr"
    allowed_recipients: str = ""
    autonomy: str = ""  # rule 1: e.g. "first_email=auto,follow_up=auto"; unlisted actions are `approve`

    anthropic_api_key: SecretStr = SecretStr("")
    writer_model: str = "claude-opus-5-6"
    reader_model: str = "claude-haiku-5-5"
    model_max_usd_per_day: float = 5

    slack_bot_token: SecretStr = SecretStr("")
    slack_signing_secret: SecretStr = SecretStr("")
    slack_channel_id: str = ""
    # "cards" posts every draft in full. "pings" is for teams working in Claude: Slack only says who needs
    # a person and why, with the few buttons that matter.
    slack_style: Literal["cards", "pings"] = "cards"
    team_slack_channel_id: str = ""  # one post per deal ALF makes; empty means off; never posts in live mode
    approver_slack_ids: str = ""
    admin_slack_ids: str = ""
    calls_per_day: int = 50
    call_first_minutes: int = 30  # a "not now" waits this long (working time) for a BDR to call; 0 is off
    weekly_report: Literal["on", "off"] = "off"  # the Friday 16:00 Pacific results post
    reply_owner_slack_id: str = ""
    reply_backup_slack_id: str = ""
    # ALF's MCP server: people sign in with Slack (the same Slack app). Empty means the server is off.
    public_url: str = ""  # e.g. https://outbound-bdr-production.up.railway.app
    slack_client_id: str = ""
    slack_client_secret: SecretStr = SecretStr("")
    slack_team_id: str = ""  # only members of this workspace may sign in
    # The only addresses a sign-in may be sent back to: Claude's own. Anything else could be an attacker's.
    mcp_redirect_uris: str = (
        "https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback"
    )

    hubspot_token: SecretStr = SecretStr("")
    hubspot_portal_id: str = ""

    gmail_client_id: str = ""
    gmail_client_secret: SecretStr = SecretStr("")
    gmail_refresh_tokens: SecretStr = SecretStr("")  # JSON: {"inbox@domain": "refresh token"}
    gmail_trial_ends: date | None = None

    socrata_app_token: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    radar_channel_id: str = ""  # the digest's channel; empty means ALF's own channel
    radar_digest: Literal["on", "off"] = "off"  # the new-office digest at 7:00 PT on business days

    outbound_day: Literal["on", "off"] = "off"  # ALF runs its own workday: 8:00 start, 17:00 recap
    max_new_companies_per_day: int = 12  # a ceiling, never a target
    apify_token: SecretStr = SecretStr("")
    apify_max_usd_per_run: float = 1
    apify_max_usd_per_day: float = 3
    apify_max_usd_per_month: float = 60
    sec_user_agent: str = ""

    operator_name: str = "ALF"
    operator_max_usd_per_day: float = 2

    google_service_account_json: SecretStr = SecretStr("")
    sentry_dsn: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _mode_matches_company(self):
        if self.mode == "proof" and self.company != PROOF_COMPANY:
            raise ValueError(f"proof mode runs only as COMPANY={PROOF_COMPANY}")
        if self.mode == "live":
            if self.company == PROOF_COMPANY:
                raise ValueError("live mode cannot run as the made-up company")
            if self.demo_mode:
                raise ValueError("DEMO_MODE is refused in live mode")
        from bdr.autonomy import parse_levels

        levels = parse_levels(self.autonomy)
        if self.mode == "live" and "auto" in levels.values():
            raise ValueError("live mode starts every action on approve until John agrees in writing")
        return self

    @property
    def allowed_recipient_set(self) -> set[str]:
        return {a.strip().lower() for a in self.allowed_recipients.split(",") if a.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
