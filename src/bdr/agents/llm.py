"""One structured model call, recorded with its cost. Models return data; only code acts on it."""

import logging
from datetime import UTC, datetime, time, timedelta
from typing import TypeVar
from zoneinfo import ZoneInfo

import anthropic
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from bdr.config import Settings
from bdr.jobs import Reschedule, ServiceDown
from bdr.models import AgentRun

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # request lines never reach the logs

T = TypeVar("T", bound=BaseModel)
PT = ZoneInfo("America/Los_Angeles")
MAX_TOKENS = 16000

# US dollars per million tokens (input, output), from the Claude pricing page on 2026-12-29.
PRICES = {
    "claude-opus-5-6": (4.0, 20.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
UNKNOWN_PRICE = (10.0, 50.0)  # an unpriced model is assumed to be the most expensive one
CACHE_WRITE, CACHE_READ = 1.25, 0.1


class ModelRefused(Exception):
    """The model declined or ran out of room, so there is no usable answer."""


class ModelError(Exception):
    """The request itself was wrong (a 4xx other than rate limits). Retrying will not help."""


class ModelCapReached(Reschedule):
    """Today's model budget is spent. Drafting waits for tomorrow; reading replies never does."""


class DraftFailed(Exception):
    """The writer could not produce copy that passes the rules. A person decides what to do."""

    def __init__(self, problems: list[str]):
        super().__init__(", ".join(problems))
        self.problems = problems


def cost_usd(model: str, usage) -> float:
    price_in, price_out = PRICES.get(model, UNKNOWN_PRICE)
    tokens_in = (
        usage.input_tokens
        + (usage.cache_creation_input_tokens or 0) * CACHE_WRITE
        + (usage.cache_read_input_tokens or 0) * CACHE_READ
    )
    return (tokens_in * price_in + usage.output_tokens * price_out) / 1_000_000


def next_pt_midnight(now: datetime) -> datetime:
    day = now.astimezone(PT).date() + timedelta(days=1)
    return datetime.combine(day, time(0), PT).astimezone(UTC)


class Llm:
    """Holds the client. `session_factory=None` skips recording, for one-off evals and previews only."""

    def __init__(
        self, session_factory: sessionmaker[Session] | None, settings: Settings, client=None, clock=None
    ):
        self.sf, self.settings = session_factory, settings
        self.client = client or anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
        self.now = clock or (lambda: datetime.now(UTC))
        self.spent_without_db = 0.0

    def spent_today(self) -> float:
        if self.sf is None:
            return self.spent_without_db
        start = datetime.combine(self.now().astimezone(PT).date(), time(0), PT).astimezone(UTC)
        with self.sf() as s:
            return s.scalar(
                select(func.coalesce(func.sum(AgentRun.cost_usd), 0)).where(AgentRun.created_at >= start)
            )

    def call_structured(
        self,
        model: str,
        system: str,
        user: str,
        schema: type[T],
        contact_id: int | None = None,
        *,
        agent: str = "",
        capped: bool = False,
        effort: str = "medium",
    ) -> T:
        """Asks for one `schema` object. `capped` calls stop once today's budget is spent."""
        if capped and self.spent_today() >= self.settings.model_max_usd_per_day:
            raise ModelCapReached(next_pt_midnight(self.now()), "daily model budget spent")
        try:
            resp = self.client.messages.parse(
                model=model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
                output_config={"effort": effort},
            )
        except (anthropic.APIConnectionError, anthropic.RateLimitError) as e:
            raise ServiceDown(f"model unavailable: {type(e).__name__}") from None
        except anthropic.APIStatusError as e:
            if e.status_code >= 500:
                raise ServiceDown(f"model unavailable: {e.status_code}") from None
            raise ModelError(f"model request rejected: {e.status_code}") from None

        cost = cost_usd(model, resp.usage)
        usable = resp.stop_reason not in ("refusal", "max_tokens") and resp.parsed_output is not None
        output = resp.parsed_output.model_dump(mode="json") if usable else {"stop_reason": resp.stop_reason}
        self._record(
            agent,
            model,
            {"system": system, "user": user, "schema": schema.__name__},
            output,
            cost,
            contact_id,
        )
        if not usable:
            raise ModelRefused(resp.stop_reason)
        return resp.parsed_output

    def _record(self, agent, model, input, output, cost, contact_id) -> None:
        if self.sf is None:
            self.spent_without_db += cost
            return
        with self.sf.begin() as s:
            s.add(
                AgentRun(
                    agent=agent,
                    model=model,
                    input=input,
                    output=output,
                    cost_usd=cost,
                    contact_id=contact_id,
                    created_at=self.now(),
                )
            )
