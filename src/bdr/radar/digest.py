"""The daily new-office digest (plan 2 Task 3): feeds, filter, merge, evidence, judge, one Slack post.

Read-only: nothing here makes a contact or an email. At most 15 items a day and 30 searches a run. A feed
that is down or looks stale is named in the post. A rerun on the same day searches and posts nothing."""

from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from bdr.adapters.tavily import SearchCapReached, SearchRefused, Source
from bdr.agents.llm import ModelError, ModelRefused
from bdr.clock import PT, is_business_day
from bdr.config import Settings
from bdr.jobs import Handler, Reschedule, ServiceDown, enqueue
from bdr.models import ExternalRef, RadarItem, RawRecord
from bdr.radar.evidence import search_evidence
from bdr.radar.feeds import Feed, OfficeSignal, default_since, ingest
from bdr.radar.filter import Candidate, _keys, is_candidate, merge, normal_city, normal_name
from bdr.radar.judge import Judge, Judged, judge

MAX_ITEMS = 15
KNOWN_FOR = timedelta(days=180)
RETRY_FOR = timedelta(days=30)  # an unchecked item is judged again this long, when search is on
LABEL = {
    "opening": "opening",
    "move": "moving",
    "expansion": "expanding",
    "renovation": "renovating",
    "downsizing": "downsizing",
    "closing": "closing",
    "registration_only": "registered only",
    "unknown": "not checked",
}


@dataclass
class DigestResult:
    text: str
    shown: int
    stored: int
    down: list[str] = field(default_factory=list)
    suspect: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def slack_safe(text: str | None) -> str:
    """Outside text in a Slack message: no mentions, no links, no formatting of its own."""
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _link(url: str) -> str:
    """A source link Slack can't be tricked by: https only, nothing that could end the link early."""
    return f"<{url}|source>" if url.startswith("https://") and not set(url) & set("<>| ") else ""


def _keys_of(c: Candidate) -> set[str]:
    return set().union(*(_keys(s) for s in c.signals))


def _found_key(c: Candidate, j: Judged) -> str | None:
    name = normal_name(j.company_name)
    return f"name:{name}|{normal_city(c.city)}" if name and j.checked else None


def _past(session: Session, today: date) -> tuple[set[str], list[set[str]]]:
    """What earlier digests did: keys judged on evidence (known for 180 days), and the key sets of items
    listed as not checked in the last 30 days, which may be judged again (relay 036)."""
    rows = session.execute(
        select(RadarItem.keys, RadarItem.checked, RadarItem.day).where(
            RadarItem.day >= today - KNOWN_FOR, RadarItem.day < today
        )
    ).all()
    checked = {k for keys, done, _ in rows if done for k in keys}
    waiting = [set(keys) for keys, done, day in rows if not done and day >= today - RETRY_FOR]
    return checked, [keys for keys in waiting if not keys & checked]


def _rebuilt(session: Session, key_sets: list[set[str]]) -> list[OfficeSignal]:
    """The stored city records behind earlier unchecked items, as signals again."""
    wanted = {tuple(k.split(":", 2)[1:]) for keys in key_sets for k in keys if k.startswith("id:")}
    if not wanted:
        return []
    rows = session.scalars(
        select(RawRecord).where(tuple_(RawRecord.source, RawRecord.external_id).in_(sorted(wanted)))
    )
    names = {f.name for f in fields(OfficeSignal)}
    out = []
    for r in rows:
        p = {k: v for k, v in (r.payload or {}).items() if k in names}
        for k in ("event_date", "person_started_on"):
            p[k] = date.fromisoformat(p[k]) if p.get(k) else None
        out.append(OfficeSignal(**p))
    return out


def run_radar(
    session: Session,
    settings: Settings,
    do_not_pitch: list[str],
    feeds: list[Feed],
    search,
    model: Judge,
    today: date,
) -> DigestResult | None:
    """Runs the day in the caller's transaction. None when today's digest was already made."""
    done_key = f"radar_digest:{today}"
    if session.scalar(select(ExternalRef).where(ExternalRef.key == done_key)):
        return None
    since = default_since(today)
    signals, down, suspect, notes, shared = [], [], [], [], []
    for feed in feeds:
        try:
            with session.begin_nested():  # one feed failing never loses another's records
                signals += ingest(session, feed, since)
        except Exception as e:  # noqa: BLE001: the digest still goes out and names the feed
            down.append(f"{feed.source} ({type(e).__name__}: {str(e)[:80]})")
            continue
        if feed.suspect:
            suspect.append(f"{feed.source}: {feed.suspect}")
        if hasattr(feed, "crowded_addresses"):
            shared += feed.crowded_addresses()  # mail drops and coworking

    def worth_judging(found: list[OfficeSignal]) -> list[Candidate]:
        kept = [s for s in found if is_candidate(s, do_not_pitch)[0]]
        return [
            c for c in merge(kept, shared_addresses=shared)
            if not c.registration_only and not (_keys_of(c) & checked)
        ]  # fmt: skip

    checked, waiting = _past(session, today)
    fresh = worth_judging(signals)
    if search is not None:  # earlier unchecked items, after today's own, while searches last
        have = set().union(*map(_keys_of, fresh)) if fresh else set()
        fresh += worth_judging(_rebuilt(session, [keys for keys in waiting if not keys & have]))
    seen_before = set().union(*waiting) if waiting else set()

    searching, judging = search is not None, True
    if not searching:
        notes.append("Evidence search is off (no TAVILY_API_KEY): items come from city records only.")
    judged: list[tuple[Candidate, Judged]] = []
    for c in fresh:
        web: list[Source] = []
        if searching:
            try:
                web = search_evidence(search, c, today)
            except SearchCapReached:
                searching = False
                notes.append(f"Search stopped at the {search.cap}-search cap; the rest are not checked.")
            except SearchRefused:
                searching = False
                notes.append("Tavily refused the search: a person should check the key or the plan.")
            except ServiceDown:
                searching = False
                notes.append("Tavily was unreachable; the rest are not checked.")
        try:
            j = judge(c, web if judging else [], model, today)
        except (ModelError, ModelRefused, ServiceDown, Reschedule) as e:
            judging = False  # the model is unavailable or capped: the rest are listed as not checked
            notes.append(f"The judge stopped ({type(e).__name__}); the rest are not checked.")
            j = judge(c, [], model, today)
        if not j.checked and _keys_of(c) & seen_before:
            continue  # listed as not checked before: never posted or stored twice
        judged.append((c, j))

    ids: dict[int, int] = {}
    named: set[str] = set()
    for c, j in judged:
        found = _found_key(c, j)  # the tenant the judge found joins the merge keys
        keys = sorted(_keys_of(c) | ({found} if found else set()))
        if found and found in named:  # a second permit for the same company today: stored, posted once
            j.shown = j.actionable = False
            j.problems.append("same company as another item today")
        named |= {found} if found else set()
        ids[id(c)] = session.scalar(
            insert(RadarItem)
            .values(
                created_at=datetime.now(UTC),
                day=today,
                key=keys[0],
                keys=keys,
                sources=sorted({s.source for s in c.signals}),
                company_name=j.company_name,
                address=c.address,
                city=c.city,
                score=c.score,
                event_type=j.verdict.event_type,
                checked=j.checked,
                shown=j.shown,
                actionable=j.actionable,
                confidence=j.verdict.confidence,
                wake_on=j.wake_on,
                expires_on=j.expires_on,
                source_urls=sorted({s.source_url for s in c.signals} | set(j.verdict.source_urls)),
                verdict=j.verdict.model_dump(mode="json"),
                problems=j.problems,
            )
            .on_conflict_do_nothing(constraint="uq_radar_items_day_key")
            .returning(RadarItem.id)
        )

    shown = sorted(
        (x for x in judged if x[1].shown),
        key=lambda x: (not x[1].actionable, x[1].wake_on is not None, -x[0].score),
    )[:MAX_ITEMS]
    text = _text(today, shown, down, suspect, notes)
    items = [{"id": ids[id(c)], "line": _line(c, j)} for c, j in shown if ids.get(id(c))]
    session.add(ExternalRef(key=done_key, external_id=str(len(shown)), created_at=datetime.now(UTC)))
    payload = {"text": text, "items": items, "day": today.isoformat()}
    enqueue(session, "radar_post", payload, dedupe_key=f"radar_post:{today}")
    return DigestResult(text, len(shown), len(judged), down, suspect, notes)


def _line(c: Candidate, j: Judged) -> str:
    name = slack_safe(j.company_name) or "Tenant unknown"
    where = ", ".join(slack_safe(x) for x in (c.address, c.city) if x)
    cost = max((s.cost or 0 for s in c.signals), default=0)
    money = f", ${cost:,}" if cost else ""
    mark = "🟢" if j.actionable else "⏸️" if j.wake_on else "⚪"
    what = LABEL[j.verdict.event_type]
    held = f", held until {j.wake_on:%b %d}" if j.wake_on else ""
    why = f" {slack_safe(j.verdict.why_now)}" if j.verdict.why_now else ""
    urls = list(dict.fromkeys([*j.verdict.source_urls, *(s.source_url for s in c.signals)]))[:2]
    links = " ".join(x for x in map(_link, urls) if x)
    return f"{mark} *{name}*, {where}{money}: {what}{held}.{why} {links}".rstrip()


def _text(today: date, shown, down, suspect, notes) -> str:
    head = f"🏢 New-office radar, {today:%A, %B} {today.day}"
    if not shown and not down and not suspect:
        return "\n".join([f"{head}: Nothing new today.", *notes])
    lines = [f"{head}: {len(shown)} to look at." if shown else f"{head}: no new offices found."]
    lines += [_line(c, j) for c, j in shown]
    if down:
        lines.append("Feeds down: " + slack_safe("; ".join(down)))
    if suspect:
        lines.append("Feeds that look wrong: " + slack_safe("; ".join(suspect)))
    lines += notes
    return "\n".join(lines)


# ------------------------------------------------------------------ the 7:00 schedule

RUN_AT = time(7)


def _schedule(sf, settings: Settings, first: date, now: datetime) -> None:
    day = first
    while not is_business_day(day, settings):
        day += timedelta(days=1)
    at = datetime.combine(day, RUN_AT, PT).astimezone(UTC)
    with sf.begin() as s:
        enqueue(
            s, "radar_digest", {"day": day.isoformat()}, run_at=max(at, now), dedupe_key=f"radar_digest:{day}"
        )


def ensure_radar_schedule(sf, settings: Settings, now: datetime | None = None) -> None:
    """At startup: today's digest (at once when it's past 7:00 on a weekday), else the next weekday's."""
    if settings.radar_digest != "on":
        return
    from bdr.radar.ratings import ensure_ratings_schedule

    now = now or datetime.now(UTC)
    _schedule(sf, settings, now.astimezone(PT).date(), now)
    ensure_ratings_schedule(sf, settings, now)


def radar_handlers(sf, chat, settings: Settings, make_parts, clock=None) -> dict[str, Handler]:
    """No handlers when RADAR_DIGEST is off, so its jobs just wait. `make_parts(today)` gives the feeds,
    the search client (None without a key), the judge and the do-not-pitch list."""
    if settings.radar_digest != "on":
        return {}
    clock = clock or (lambda: datetime.now(UTC))

    def digest(p: dict) -> None:
        now = clock()
        today = now.astimezone(PT).date()
        day = date.fromisoformat(p["day"])
        _schedule(sf, settings, max(day, today) + timedelta(days=1), now)  # tomorrow's first
        if day != today:
            return  # a stale day's job: a digest of old news helps nobody
        feeds, search, model, do_not_pitch = make_parts(today)
        with sf.begin() as s:
            run_radar(s, settings, do_not_pitch, feeds, search, model, today)

    from bdr.radar.ratings import week_handler

    return {
        "radar_digest": digest,
        "radar_post": lambda p: chat.post_radar(p["text"], p.get("items", [])),
        "radar_week": week_handler(sf, settings, clock),
    }


def real_parts(llm, settings: Settings, company):
    """The live parts: the city feeds, lease news and evidence search when TAVILY_API_KEY is set, the
    Claude judge. A fresh search client each run, so the 30-search cap counts per run."""
    from bdr.adapters.tavily import search_for
    from bdr.radar.feeds import FEEDS
    from bdr.radar.judge import ClaudeJudge
    from bdr.radar.lease_news import ClaudeLeaseReader, LeaseNewsFeed

    def make(today: date):
        search = search_for(settings)
        feeds = [F(today=today) for F in FEEDS]
        if search is not None:
            feeds.append(LeaseNewsFeed(search, ClaudeLeaseReader(llm, settings), today))
        return feeds, search, ClaudeJudge(llm, settings), list(company.do_not_pitch)

    return make
