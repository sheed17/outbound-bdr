"""Apify actors with hard spending caps (plan 3 Task 1).

Every run sends `maxTotalChargeUsd` (never more than APIFY_MAX_USD_PER_RUN). Before a run starts, its cap
is reserved in `api_calls` under a lock, so the day's and month's spend can never pass their caps, even
with two workers. After the run, the reservation becomes the real `usageTotalUsd`. A run is started once:
a timeout polls the same run, a retry after a crash resumes it, and a start we can't confirm is never
started again until a person checks. The token goes only in the Authorization header."""

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from bdr.clock import PT
from bdr.config import Settings
from bdr.jobs import ServiceDown, enqueue
from bdr.models import ApiCache, ApiCall

log = logging.getLogger(__name__)

API = "https://api.apify.com/v2"
DONE = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
MAX_POLLS = 30  # 60 s each: half an hour, then the run is left for the next try to resume
POLL_ERRORS = 3
RESUME_WITHIN = timedelta(days=1)
PAGE = 1000
LIMITED = "LIMITED_PERMISSIONS"


class BudgetExceeded(Exception):
    """The run would pass the daily or monthly cap, or Apify says the account is out of credit."""


class ApifyFailed(Exception):
    """The run ended FAILED, ABORTED or TIMED-OUT. Its cost is counted; it is not retried by itself."""


class ApifyRefused(Exception):
    """Apify refused the token or the actor. A person fixes it."""


class ApifyUnsure(Exception):
    """We can't tell whether a run started. It is not started again until a person checks."""


def _hash(actor: str, input: dict) -> str:
    return hashlib.sha256(f"{actor}\n{json.dumps(input, sort_keys=True)}".encode()).hexdigest()


def _local(now: datetime) -> date:
    return now.astimezone(PT).date()


def _since(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), PT).astimezone(UTC)


def spend_today(session, now: datetime | None = None) -> float:
    """Spent and reserved today (Pacific), in dollars."""
    start = _since(_local(now or datetime.now(UTC)))
    return float(
        session.scalar(
            select(func.coalesce(func.sum(ApiCall.cost_usd), 0)).where(ApiCall.created_at >= start)
        )
    )


def spend_month(session, now: datetime | None = None) -> float:
    start = _since(_local(now or datetime.now(UTC)).replace(day=1))
    return float(
        session.scalar(
            select(func.coalesce(func.sum(ApiCall.cost_usd), 0)).where(ApiCall.created_at >= start)
        )
    )


class ApifyClient:
    def __init__(self, settings: Settings, session_factory, http: httpx.Client | None = None, clock=None):
        self.settings, self.sf = settings, session_factory
        self.http = http or httpx.Client(timeout=90)
        self.clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._headers = {"Authorization": f"Bearer {settings.apify_token.get_secret_value()}"}

    # ------------------------------------------------------------------ budget and bookkeeping

    def _reserve(self, actor: str, key: str, cap: float) -> tuple[int, str | None]:
        """A row for this run, holding its cap. Returns (row id, run id to resume or None)."""
        try:
            return self._reserve_or_refuse(actor, key, cap)
        except BudgetExceeded as e:
            self._cap_alert(e)
            raise

    def _cap_alert(self, e: BudgetExceeded) -> None:
        """One alert per cap and period, in its own transaction so the refusal can't roll it back."""
        name, period, words = e.args[1:]
        with self.sf.begin() as s:
            enqueue(s, "alert", {"text": words}, run_at=self.clock(), dedupe_key=f"apify_cap:{name}:{period}")

    def _reserve_or_refuse(self, actor: str, key: str, cap: float) -> tuple[int, str | None]:
        now = self.clock()
        with self.sf.begin() as s:
            s.execute(text("select pg_advisory_xact_lock(hashtext('apify_budget'))"))
            earlier = s.scalars(
                select(ApiCall)
                .where(ApiCall.input_hash == key, ApiCall.status.in_(["running", "unsure"]))
                .where(ApiCall.created_at >= now - RESUME_WITHIN)
                .order_by(ApiCall.id.desc())
            ).first()
            if earlier is not None and earlier.status == "unsure":
                raise ApifyUnsure(f"call {earlier.id}: we can't tell if that {actor} run started")
            if earlier is not None and earlier.run_id:
                return earlier.id, earlier.run_id
            for name, spent, limit, period in (
                ("daily", spend_today(s, now), self.settings.apify_max_usd_per_day, f"{_local(now)}"),
                (
                    "monthly",
                    spend_month(s, now),
                    self.settings.apify_max_usd_per_month,
                    f"{_local(now):%Y-%m}",
                ),
            ):
                if spent + cap > limit + 1e-9:
                    text_ = (
                        f"Apify {name} cap reached: ${spent:.2f} of ${limit:.2f} used. "
                        "LinkedIn research stops until it resets."
                    )
                    why = f"{name} cap: ${spent:.2f} spent, ${limit:.2f} allowed"
                    raise BudgetExceeded(why, name, period, text_)
            row = ApiCall(
                actor=actor, input_hash=key, status="running", items=0, cost_usd=cap, created_at=now
            )
            s.add(row)
            s.flush()
            return row.id, None

    def _finish(self, row_id: int, **values) -> None:
        with self.sf.begin() as s:
            row = s.get(ApiCall, row_id)
            for k, v in values.items():
                setattr(row, k, v)

    def _unsure(self, row_id: int, actor: str) -> None:
        with self.sf.begin() as s:
            s.get(ApiCall, row_id).status = "unsure"
            enqueue(
                s,
                "alert",
                {"text": f"Apify: can't tell if a {actor} run started (call {row_id}). A person checks it."},
                run_at=self.clock(),
                dedupe_key=f"apify_unsure:{row_id}",
            )

    # ------------------------------------------------------------------ HTTP

    def _check(self, r: httpx.Response) -> dict:
        if r.status_code == 402:
            raise BudgetExceeded(
                "Apify: the account is out of credit or over its limit",
                "account",
                f"{_local(self.clock())}",
                "Apify says the account is out of credit or over its limit. LinkedIn research stops.",
            )
        if r.status_code in (401, 403):
            raise ApifyRefused(f"Apify answered {r.status_code}")
        if r.status_code == 429 or r.status_code >= 500:
            raise ServiceDown(f"Apify answered {r.status_code}")
        if r.status_code >= 400:
            raise ApifyRefused(f"Apify answered {r.status_code}")
        return r.json()

    def _poll(self, run_id: str) -> dict:
        errors = 0
        for _ in range(MAX_POLLS + POLL_ERRORS):
            try:
                r = self.http.get(
                    f"{API}/actor-runs/{run_id}", params={"waitForFinish": 60}, headers=self._headers
                )
            except httpx.TransportError as e:
                errors += 1
                if errors >= POLL_ERRORS:
                    raise ServiceDown(f"Apify unreachable while polling: {type(e).__name__}") from e
                continue
            errors = 0
            run = self._check(r)["data"]
            if run.get("status") in DONE:
                return run
        raise ServiceDown(f"Apify run {run_id} still running; the next try resumes it")

    def _items(self, dataset_id: str) -> list[dict]:
        out: list[dict] = []
        while True:
            params = {"format": "json", "clean": 1, "limit": PAGE, "offset": len(out)}
            page = self._check(
                self.http.get(f"{API}/datasets/{dataset_id}/items", params=params, headers=self._headers)
            )
            out += page
            if len(page) < PAGE:
                return out

    # ------------------------------------------------------------------ the one entry point

    def run(self, actor: str, input: dict, max_usd: float, cache_days: int = 0) -> list[dict]:
        cap = round(min(float(max_usd), float(self.settings.apify_max_usd_per_run)), 4)
        key = _hash(actor, input)
        now = self.clock()
        if cache_days:
            with self.sf() as s:
                hit = s.scalar(select(ApiCache.payload).where(ApiCache.key == key, ApiCache.expires_at > now))
            if hit:
                return hit
        row_id, run_id = self._reserve(actor, key, cap)
        if run_id is None:
            try:
                r = self.http.post(
                    f"{API}/actors/{actor}/runs",
                    # outside actors never get full access to our Apify account
                    params={"maxTotalChargeUsd": cap, "waitForFinish": 60, "forcePermissionLevel": LIMITED},
                    json=input,
                    headers=self._headers,
                )
            except httpx.TimeoutException as e:
                self._unsure(row_id, actor)
                raise ApifyUnsure(f"starting {actor} timed out; not started again") from e
            except httpx.TransportError as e:  # never reached Apify: nothing started
                self._finish(row_id, status="error", cost_usd=0)
                raise ServiceDown(f"Apify unreachable: {type(e).__name__}") from e
            try:
                run = self._check(r)["data"]
            except (BudgetExceeded, ApifyRefused) as e:
                self._finish(row_id, status="refused", cost_usd=0)
                if isinstance(e, BudgetExceeded):
                    self._cap_alert(e)
                raise
            except ServiceDown:
                # 429 starts nothing; a 5xx might have, so it stays counted at its cap
                self._finish(row_id, status="error", **({"cost_usd": 0} if r.status_code == 429 else {}))
                raise
            run_id = run["id"]
            self._finish(row_id, run_id=run_id)
            if run.get("status") not in DONE:
                run = self._poll(run_id)
        else:
            run = self._poll(run_id)

        cost = float(run.get("usageTotalUsd") or 0)
        if run.get("status") != "SUCCEEDED":
            ended = {"ABORTED": "aborted", "TIMED-OUT": "timed_out"}.get(run.get("status"), "failed")
            self._finish(row_id, status=ended, cost_usd=cost)
            raise ApifyFailed(f"{actor} run {run_id} ended {run.get('status')}")
        items = self._items(run["defaultDatasetId"])
        self._finish(row_id, status="succeeded", items=len(items), cost_usd=cost)
        log.info("apify %s: %d items, $%.4f", actor, len(items), cost)
        if items and cache_days:
            with self.sf.begin() as s:
                expires = self.clock() + timedelta(days=cache_days)
                s.execute(
                    insert(ApiCache)
                    .values(key=key, payload=items, expires_at=expires, created_at=self.clock())
                    .on_conflict_do_update(
                        index_elements=["key"], set_={"payload": items, "expires_at": expires}
                    )
                )
        return items


@dataclass
class FakeApify:
    """Answers by actor. `calls` keeps (actor, input, max_usd)."""

    responses: dict[str, list[dict]] = field(default_factory=dict)
    calls: list[tuple[str, dict, float]] = field(default_factory=list)

    def run(self, actor: str, input: dict, max_usd: float, cache_days: int = 0) -> list[dict]:
        self.calls.append((actor, input, max_usd))
        return list(self.responses.get(actor, []))


def apify_for(settings: Settings, session_factory) -> ApifyClient | None:
    return ApifyClient(settings, session_factory) if settings.apify_token.get_secret_value() else None
