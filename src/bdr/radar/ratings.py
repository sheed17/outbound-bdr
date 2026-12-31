"""People rate each radar item (plan 2 Task 4). Friday's summary gives the go or no-go number: over 5
working days and at least 30 rated items, 70% or more marked worth contacting. Below that, the reasons
say what to fix in the filter before another source is added."""

from collections import Counter
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from bdr.clock import PT, is_business_day
from bdr.config import Settings
from bdr.jobs import enqueue
from bdr.models import RadarItem, RadarRating

REASONS = {
    "too_small": "Too small",
    "not_office": "Not an office",
    "already_known": "Already known",
    "wrong_area": "Wrong area",
    "old_news": "Old news",
}
GO_ITEMS, GO_DAYS, GO_SHARE = 30, 5, 0.70
SUMMARY_AT = time(15)


def _button(text: str, action_id: str, value: str, style: str | None = None) -> dict:
    b = {
        "type": "button",
        "text": {"type": "plain_text", "text": text},
        "action_id": action_id,
        "value": value,
    }
    return {**b, "style": style} if style else b


def item_blocks(item_id: int, line: str) -> list[dict]:
    """The item's line (already made safe for Slack) and its two buttons."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": line[:2900]}},
        {
            "type": "actions",
            "block_id": f"radar_{item_id}",
            "elements": [
                _button("Worth contacting", "radar_good", str(item_id), "primary"),
                _button("Not worth it", "radar_bad", str(item_id)),
            ],
        },
    ]


def why_blocks(item_id: int) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": "Why not worth it?"}},
        {
            "type": "actions",
            "elements": [_button(label, "radar_why", f"{item_id}:{key}") for key, label in REASONS.items()],
        },
    ]


def rate(session: Session, item_id: int, rater: str, good: bool, reason: str | None, now: datetime) -> None:
    """One rating per person per item; the latest click wins."""
    if reason is not None and reason not in REASONS:
        raise ValueError("unknown reason")
    values = {"item_id": item_id, "rater": rater[:32], "good": good, "reason": None if good else reason}
    session.execute(
        insert(RadarRating)
        .values(**values, rated_at=now, created_at=now)
        .on_conflict_do_update(
            constraint="uq_radar_ratings_item_rater",
            set_={"good": good, "reason": values["reason"], "rated_at": now},
        )
    )


def on_click(session_factory, slack, action_id: str, body: dict, action: dict, now: datetime) -> None:
    """Writes the rating, then answers the person alone. Anyone in the channel may rate."""
    user = body["user"]["id"]
    channel = (body.get("channel") or {}).get("id")
    raw, _, reason = str(action.get("value", "")).partition(":")
    if not raw.isdigit() or (action_id == "radar_why" and reason not in REASONS):
        return
    item_id = int(raw)
    with session_factory.begin() as s:
        if s.get(RadarItem, item_id) is None:
            answer, blocks = "That item is no longer stored.", None
        elif action_id == "radar_good":
            rate(s, item_id, user, True, None, now)
            answer, blocks = "Marked worth contacting.", None
        elif action_id == "radar_bad":
            rate(s, item_id, user, False, None, now)
            answer, blocks = "Marked not worth it. Why?", why_blocks(item_id)
        else:
            rate(s, item_id, user, False, reason, now)
            answer, blocks = f"Thanks: {REASONS[reason].lower()}.", None
    if channel:
        extra = {"blocks": blocks} if blocks else {}
        slack.chat_postEphemeral(channel=channel, user=user, text=answer, **extra)


def register_radar_actions(bolt, session_factory, slack) -> None:
    """The one hook in slack.py. A click writes one small row, so it is done before the answer goes."""

    def listener_for(action_id: str):
        def listener(ack, body, action):  # Bolt fills arguments by name, so no defaults here
            ack()
            on_click(session_factory, slack, action_id, body, action, datetime.now(UTC))

        return listener

    for action_id in ("radar_good", "radar_bad", "radar_why"):
        bolt.action(action_id)(listener_for(action_id))


# ------------------------------------------------------------------ the Friday summary


def _pct(good: int, total: int) -> str:
    return f"{round(100 * good / total)}% ({good} of {total})" if total else "nothing rated"


def _rated(session: Session, since: date | None, until: date):
    q = select(RadarRating, RadarItem).join(RadarItem, RadarItem.id == RadarRating.item_id)
    q = q.where(RadarItem.day <= until)
    if since is not None:
        q = q.where(RadarItem.day >= since)
    return session.execute(q).all()


def _go_line(session: Session, until: date) -> str:
    rows = _rated(session, None, until)
    items = {i.id for _, i in rows}
    days = {i.day for _, i in rows}
    share = sum(r.good for r, _ in rows) / len(rows) if rows else 0.0
    n, d = len(items), len(days)
    if n < GO_ITEMS or d < GO_DAYS:
        return (
            f"Not yet: {n} rated item{'s' * (n != 1)} over {d} working day{'s' * (d != 1)} "
            f"(needs {GO_ITEMS} over {GO_DAYS})."
        )
    if share >= GO_SHARE:
        return f"Go: {round(100 * share)}% of {n} rated items over {d} working days marked worth contacting."
    return (
        f"No-go: {round(100 * share)}% (needs {round(100 * GO_SHARE)}%). "
        "Fix the filter using the reasons before adding another source."
    )


def week_summary(session: Session, friday: date) -> str:
    rows = _rated(session, friday - timedelta(days=6), friday)
    good = sum(r.good for r, _ in rows)
    lines = [f"📊 Radar ratings, week of {friday - timedelta(days=4):%b} {(friday - timedelta(days=4)).day}"]
    share = f"{round(100 * good / len(rows))}% worth contacting ({good} of {len(rows)})" if rows else ""
    lines.append(f"This week: {share}." if rows else "This week: nothing rated.")
    by_source: dict[str, list[bool]] = {}
    for r, i in rows:
        for src in i.sources or ["unknown"]:
            by_source.setdefault(src, []).append(r.good)
    if by_source:
        lines.append(
            "By source: " + ", ".join(f"{src} {_pct(sum(v), len(v))}" for src, v in sorted(by_source.items()))
        )
    reasons = Counter(r.reason or "none" for r, _ in rows if not r.good)
    if reasons:
        named = {**REASONS, "none": "No reason given"}
        lines.append("Not worth it: " + ", ".join(f"{named[k]}: {v}" for k, v in reasons.most_common()))
    lines.append(_go_line(session, friday))
    return "\n".join(lines)


def _friday_from(day: date) -> date:
    return day + timedelta(days=(4 - day.weekday()) % 7)


def _schedule(sf, settings: Settings, friday: date, now: datetime) -> None:
    day = friday
    while not is_business_day(day, settings):
        day += timedelta(days=1)
    at = datetime.combine(day, SUMMARY_AT, PT).astimezone(UTC)
    with sf.begin() as s:
        payload = {"friday": friday.isoformat()}
        enqueue(s, "radar_week", payload, run_at=max(at, now), dedupe_key=f"radar_week:{friday}")


def ensure_ratings_schedule(sf, settings: Settings, now: datetime | None = None) -> None:
    """This week's summary, Friday at 15:00 PT (the next business day when Friday is quiet)."""
    if settings.radar_digest != "on":
        return
    now = now or datetime.now(UTC)
    _schedule(sf, settings, _friday_from(now.astimezone(PT).date()), now)


def week_handler(sf, settings: Settings, clock):
    def run(p: dict) -> None:
        friday = date.fromisoformat(p["friday"])
        _schedule(sf, settings, friday + timedelta(days=7), clock())  # next week's first
        with sf.begin() as s:
            text = week_summary(s, friday)
            enqueue(s, "radar_post", {"text": text}, dedupe_key=f"radar_week_post:{friday}")

    return run
