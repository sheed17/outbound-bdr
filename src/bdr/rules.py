"""The send gate and copy rules. Code, not a model, decides whether an email may leave."""

import html
import re
from datetime import UTC, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from bdr.company import CompanyProfile, load_company
from bdr.config import Settings
from bdr.models import Company, Contact, Flag, Message, Suppression

OPT_OUT_LINE = 'Reply "stop" and I won\'t email you again.'
MAX_COLD_WORDS = 85

# A reply that is only an opt-out. It skips the model entirely.
PLAIN_UNSUBSCRIBE = re.compile(
    r"^\W*(stop|unsubscribe|remove me|remove|opt out|please stop|stop emailing me"
    r"|take me off( your list)?)\W*$",
    re.I,
)
# An opt-out inside a longer reply. When this matches, the reply is an unsubscribe whatever a model says.
UNSUBSCRIBE_HINT = re.compile(
    r"\bunsubscribe\b|\btake (?:me|us) off\b|\bremove (?:me|us) from\b|\bopt (?:me |us )?out\b"
    r"|\bstop (?:emailing|contacting|messaging|writing to) (?:me|us)\b"
    r"|\b(?:do not|don't|dont|never) (?:email|contact|message) (?:me|us)\b"
    r"|\bno me (?:escriban|escribas|contacten)\b|\bdar(?:me|nos)? de baja\b",
    re.I,
)

BANNED_PHRASES = (
    "hope this finds you well",
    "hope this email finds you",
    "hope you're doing well",
    "happy to answer any questions",
    "just checking in",
    "just following up",
    "circle back",
    "touch base",
    "quick question",
    "i wanted to reach out",
    # "last note" wording: we may come back later, so no email ever says it is the final one
    "last note",
    "final note",
    "last email",
    "final email",
    "last message",
    "final message",
    "one last",
    "my last outreach",
)

_LINK = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(?:com|net|org|io|co|ai|app|us|biz|info)\b", re.I)
_PRICING = re.compile(
    r"[$€£]\s?\d|\b\d[\d,.]*\s?(?:dollars|usd|bucks)\b|\b\d[\d,.]*\s?%\s?(?:off|savings?|cheaper|less)\b"
    r"|\b(?:per|a|/)\s?(?:month|mo|year|yr|cup)\b.*\d|\d.*\b(?:per|a)\s(?:month|year|cup)\b",
    re.I,
)
_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿⬀-⯿️]")


def _body_before_footer(body: str) -> str:
    """Text the prospect reads before the sign-off. The sign-off line sits just above OPT_OUT_LINE."""
    if OPT_OUT_LINE not in body:
        return body
    lines = body.split(OPT_OUT_LINE, 1)[0].rstrip("\n").split("\n")
    return "\n".join(lines[:-1])


def body_without_footer(body: str) -> str:
    """The part of an email a person may edit. The footer is added again on approval."""
    return _body_before_footer(body).rstrip()


def copy_problems(body: str, cold: bool = True) -> list[str]:
    text = _body_before_footer(body)
    low = text.lower()
    problems = []
    if _LINK.search(text):
        problems.append("link")
    if _PRICING.search(text):
        problems.append("pricing")
    if "—" in text:
        problems.append("em_dash")
    if _EMOJI.search(text):
        problems.append("emoji")
    if any(p in low for p in BANNED_PHRASES):
        problems.append("banned_phrase")
    if cold and len(text.split()) > MAX_COLD_WORDS:
        problems.append("too_long")
    return problems


def _footer(company: CompanyProfile) -> str:
    return f"{company.sender_name}, {company.name}\n{OPT_OUT_LINE}\n{company.postal_address}"


def with_footer(body: str, company: CompanyProfile) -> str:
    """Adds the sign-off, opt-out line and postal address. Safe to call again after a human edit."""
    return f"{_body_before_footer(body).rstrip()}\n\n{_footer(company)}"


_QUOTE_HEADERS = re.compile(
    r"^(?:On .+(?:\n.*)?wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+|_{5,}|Sent from my .+)\s*$",
    re.I | re.M,
)
_SIGNATURE = re.compile(r"^(?:--|—|__)\s*$", re.M)


def new_text(raw: str) -> str:
    """The part of an inbound email the person just wrote: no quoted history, signature or HTML."""
    text = raw
    if re.search(r"<[a-z][^>]*>", text, re.I):
        text = re.sub(r"<(?:br|/p|/div|/li)\s*/?>", "\n", text, flags=re.I)
        text = re.sub(r"<(?:style|script)[^>]*>.*?</(?:style|script)>", "", text, flags=re.I | re.S)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    for pattern in (_QUOTE_HEADERS, _SIGNATURE):
        m = pattern.search(text)
        if m:
            text = text[: m.start()]
    lines = [ln.rstrip() for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines).strip()


def strip_ours(text: str, company: CompanyProfile) -> str:
    """Removes our own sign-off, opt-out line and address, so our words never count as theirs."""
    ours = {
        f"{company.sender_name}, {company.name}".lower(),
        OPT_OUT_LINE.lower(),
        company.postal_address.lower(),
    }
    lines = [ln for ln in text.splitlines() if ln.strip().lstrip("> ").lower() not in ours]
    return "\n".join(lines).strip()


def recipient_problems(session: Session, email: str, settings: Settings) -> list[str]:
    """Why this one address may not receive mail: not on the proof allowlist, or suppressed."""
    out = []
    if settings.mode == "proof" and email.strip().lower() not in settings.allowed_recipient_set:
        out.append("recipient_not_allowed")
    if _is_suppressed(session, email):
        out.append("suppressed")
    return out


def _is_suppressed(session: Session, email: str) -> bool:
    email = email.strip().lower()
    domain = email.rsplit("@", 1)[-1]
    return session.scalar(
        select(
            exists().where(
                ((Suppression.scope == "email") & (func.lower(Suppression.value) == email))
                | ((Suppression.scope == "domain") & (func.lower(Suppression.value) == domain))
            )
        )
    )


def _superseded(session: Session, contact: Contact, message: Message) -> bool:
    if message.answers_message_id is None:
        return message.step is not None and message.step != contact.step + 1
    newer = select(Message.id).where(
        Message.contact_id == contact.id, Message.direction == "in", Message.id > message.answers_message_id
    )
    return session.scalar(select(exists(newer)))


def send_blockers(
    session: Session,
    contact: Contact,
    message: Message,
    settings: Settings,
    *,
    company: CompanyProfile | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Every reason this message may not go out now. Empty means allowed."""
    now = now or datetime.now(UTC)
    company = company or load_company(settings.company)
    recipients = [contact.email, *(message.cc or [])]
    out: list[str] = []

    flag = session.get(Flag, "sending_paused")
    if flag and flag.value == "true":
        out.append("sending_paused")
    problems = {p for r in recipients for p in recipient_problems(session, r, settings)}
    out.extend(p for p in ("recipient_not_allowed", "suppressed") if p in problems)
    if session.get(Company, contact.company_id).do_not_contact:
        out.append("do_not_contact")
    if message.status != "approved":
        out.append("not_approved")
    unread = select(Message.id).where(
        Message.contact_id == contact.id,
        Message.direction == "in",
        Message.status == "received",
        Message.category.is_(None),
    )
    if session.scalar(select(exists(unread))):
        out.append("unprocessed_reply")
    if message.expires_at is not None and message.expires_at <= now:
        out.append("expired")
    if _superseded(session, contact, message):
        out.append("superseded")

    body = message.body or ""
    if not body.rstrip().endswith(_footer(company)):
        out.append("footer_missing")
    out.extend(copy_problems(body, cold=message.answers_message_id is None))
    return out
