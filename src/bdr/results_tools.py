"""Results in words, for the Claude side. Plain functions over the database; they only read."""

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from bdr import metrics
from bdr.config import Settings
from bdr.learning import edits_and_rejections, suggest_lessons
from bdr.mcp_tools import _clean

MAX_ROWS = 10
MAX_LESSONS = 5


def how_are_we_doing(session: Session, now: datetime, days: int = 7, settings: Settings | None = None) -> str:
    """The last `days` days against the same stretch before: funnel, calls, speed, spend, one change."""
    days = min(max(int(days), 1), 365)
    since = now - timedelta(days=days)
    (row,), (last,) = (
        metrics.funnel(session, since, now),
        metrics.funnel(session, since - timedelta(days=days), since),
    )
    speed = metrics.speed_to_human(session, since, now)
    lines = [f"Last {days} day{'' if days == 1 else 's'}:", metrics.proof_note(settings)]
    for stage in metrics.STAGES:
        label = {"meetings": "Meetings booked", "deals": "Deals made"}.get(
            stage, metrics.words(stage).capitalize()
        )
        lines.append(f"{label}: {getattr(row, stage)} (before that {getattr(last, stage)})")
    lines += [
        f"Reply rate: {row.rate('replied')}",
        f"Interested rate: {row.rate('interested')}",
        f"Meeting rate: {row.rate('meetings')}",
    ]
    lines += [metrics.calls_line(c) for c in metrics.calls(session, since, now)]
    lines += [
        metrics.speed_line(speed),
        metrics.spend_line(metrics.spend(session, since, now)),
        f"Change one thing: {_clean(metrics.one_change(session, since, now, row, speed))}",
        "Pipeline value and meetings held: see HubSpot.",
    ]
    return "\n".join(x for x in lines if x)


def whats_working(
    session: Session, now: datetime, by: metrics.By = "trigger", settings: Settings | None = None
) -> str:
    """The last 90 days by trigger, title, template or inbox, best first, then edits people keep making."""
    if by not in metrics.GROUPINGS:
        return f"Results can be grouped by {', '.join(metrics.GROUPINGS)}."
    since = now - metrics.LOOK_BACK
    rows = metrics.funnel(session, since, now, by)
    if not rows:
        return "Nothing to compare yet: nobody was emailed in the last 90 days."
    lines = [f"Last 90 days by {by}, best first:", metrics.proof_note(settings)]
    for r in rows[:MAX_ROWS]:
        lines.append(
            f"- {_clean(metrics.words(r.key))}: {metrics.meetings(r.meetings)}, {r.interested} interested, "
            f"{metrics.people(r.emailed)} emailed. Interested rate: {r.rate('interested')}. "
            f"Opted out: {r.opted_out}, bounced: {r.bounced}"
        )
    if len(rows) > MAX_ROWS:
        lines.append(f"...and {len(rows) - MAX_ROWS} more.")
    if lessons := suggest_lessons(edits_and_rejections(session, since))[:MAX_LESSONS]:
        lines.append("What people keep changing in drafts (Suggestions only; nothing changes itself):")
        lines += [f"- {_clean(x.text)}" for x in lessons]
    return "\n".join(x for x in lines if x)


def weekly_report_text(session: Session, now: datetime, settings: Settings | None = None) -> str:
    """The same report Slack gets on Fridays. Lines may quote drafts, so each one is cleaned."""
    return "\n".join(_clean(x) for x in metrics.weekly_report(session, now, settings).splitlines())
