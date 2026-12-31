"""Turns the date words in a sentence into a date and says how exact it is, counted from the day it was
said. Plain code: a model's date is only believed when this agrees with it."""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {m.lower(): n for n, m in enumerate(calendar.month_name) if m}
MONTHS |= {m.lower(): n for n, m in enumerate(calendar.month_abbr) if m} | {"sept": 9}
NUMBERS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten".split())}
NUMBERS |= {"eleven": 11, "twelve": 12, "a": 1}
_MON = r"(?P<mon>" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\b\.?"
_YEAR = r"(?:,?\s*(?:of\s+)?(?P<year>20\d\d|next year))?"
_LATE = r"(?P<late>(?:the\s+)?(?:end of|late)\s+)?"
_PAST = r"(?P<past>\b(?:last|since|this past)\s+)?"
_TH = r"(?:st|nd|rd|th)?"

PATTERNS = [
    ("iso", r"\b(?P<iso>20\d\d-\d\d-\d\d)\b"),
    ("day", rf"{_PAST}\b{_MON}\s+(?P<d>\d{{1,2}}){_TH}\b(?!\d){_YEAR}"),
    ("day", rf"{_PAST}\b(?P<d>\d{{1,2}}){_TH}\s+(?:of\s+)?{_MON}{_YEAR}"),
    ("slash", r"(?<![\d/])(?P<m>\d{1,2})/(?P<d>\d{1,2})(?:/(?P<year>20\d\d|\d\d))?(?![\d/])"),
    ("month", rf"{_PAST}{_LATE}\b{_MON}{_YEAR}"),
    ("quarter", rf"{_LATE}\bq(?P<q>[1-4])\b{_YEAR}"),
    ("near", rf"{_LATE}\b(?P<which>next|this|the)\s+(?P<unit>quarter|month)\b"),
    (
        "in",
        r"\b(?:in|for|another)\s+(?P<n>\d{1,2}|" + "|".join(NUMBERS) + r")\s+(?P<unit>day|week|month)s?\b"
        r"(?!\s+ago)",
    ),
    ("year_end", r"\b(?:end of (?:the|this) year|year[- ]end|eoy)\b"),
    (
        "nth",
        r"\b(?:after|until|till|by|on|before)\s+the\s+(?P<d>\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:floor|st))",
    ),
    ("season", r"\b(?P<season>spring|summer|fall|autumn|winter)\b"),
    ("year", r"\b(?:(?P<next>next year|(?:the )?new year)|(?:in|until|till|by)\s+(?P<year>20\d\d))\b"),
]
RULES = [(name, re.compile(p, re.I)) for name, p in PATTERNS]
SEASONS = {"spring": 3, "summer": 6, "fall": 9, "autumn": 9, "winter": 12}


@dataclass(frozen=True)
class When:
    day: date
    precision: str  # "day" | "month" | "quarter" | "none"
    vague: bool = False  # not safe to act on without asking


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def add_months(d: date, n: int) -> date:
    first = date(d.year + (d.month - 1 + n) // 12, (d.month - 1 + n) % 12 + 1, 1)
    return first.replace(day=min(d.day, month_end(first).day))


def quarter_start(d: date) -> date:
    return date(d.year, (d.month - 1) // 3 * 3 + 1, 1)


def _is_verb(m: re.Match, text: str) -> bool:
    """ "we may switch" is not the month; "in May" and "ends May 30" are."""
    if m["mon"].lower() != "may":
        return False
    if re.search(
        r"\b(?:in|by|of|until|till|late|early|mid|since|before|after)[\s-]+$", text[: m.start("mon")]
    ):
        return False
    return not m["mon"][0].isupper() or bool(re.match(r"\s+(?:i|we|you)\b", text[m.end("mon") :], re.I))


def _year(said: date, m: re.Match, first: date, last: date, past: bool) -> int:
    """The year they gave; otherwise the next time it comes round, or the last for what already happened."""
    given = m.groupdict().get("year")
    if given:
        return said.year + 1 if given.lower() == "next year" else int(given) % 2000 + 2000
    if past or m.groupdict().get("past"):
        return said.year if first <= said else said.year - 1
    return said.year if last >= said else said.year + 1


def _one(name: str, m: re.Match, said: date, ends: bool, past: bool) -> When | None:
    g = m.groupdict()
    late = ends or bool(g.get("late"))
    if name == "iso":
        return When(date.fromisoformat(g["iso"]), "day")
    if name in ("day", "slash"):
        month = MONTHS[g["mon"].lower()] if name == "day" else int(g["m"])
        day = date(said.year, month, int(g["d"]))
        return When(day.replace(year=_year(said, m, day, day, past)), "day")
    if name == "month":
        first = date(said.year, MONTHS[g["mon"].lower()], 1)
        first = first.replace(year=_year(said, m, first, month_end(first), past))
        return When(month_end(first) if late else first, "month")
    if name in ("quarter", "near") and g.get("unit") != "month":
        if name == "quarter":
            first = date(said.year, int(g["q"]) * 3 - 2, 1)
            first = first.replace(year=_year(said, m, first, month_end(add_months(first, 2)), past))
        else:
            first = add_months(quarter_start(said), 3 if g["which"].lower() == "next" else 0)
        return When(month_end(add_months(first, 2)) if late else first, "quarter")
    if name == "near":
        first = add_months(said.replace(day=1), 1 if g["which"].lower() == "next" else 0)
        return When(month_end(first) if late else first, "month")
    if name == "in":
        n = int(g["n"]) if g["n"].isdigit() else NUMBERS[g["n"].lower()]
        if g["unit"].lower() == "month":
            return When(add_months(said, n), "month")
        return When(said + timedelta(days=n * (7 if g["unit"].lower() == "week" else 1)), "day")
    if name == "year_end":
        return When(date(said.year, 12, 31), "month")
    if name == "nth":
        day = said.replace(day=1)
        for _ in range(3):  # the next month that has that day
            if int(g["d"]) <= month_end(day).day and day.replace(day=int(g["d"])) >= said:
                return When(day.replace(day=int(g["d"])), "day")
            day = add_months(day, 1)
        return None
    if name == "season":
        first = date(said.year, SEASONS[g["season"].lower()], 1)
        return When(first if add_months(first, 3) > said else add_months(first, 12), "quarter", vague=True)
    return When(date(said.year + 1 if g["next"] else int(g["year"]), 1, 1), "none", vague=True)


def find_dates(text: str, said_on: date, *, ends: bool = False, past: bool = False) -> list[When]:
    """Every date in the text. `ends`: a month means its last day. `past`: it already happened."""
    out: list[When] = []
    for name, rx in RULES:
        for m in list(rx.finditer(text)):
            if "mon" in rx.groupindex and _is_verb(m, text):
                continue
            try:
                when = _one(name, m, said_on, ends, past)
            except ValueError:  # 2/30, or 24/7
                continue
            if when:
                out.append(when)
                text = text[: m.start()] + " " * (m.end() - m.start()) + text[m.end() :]
    return list(dict.fromkeys(out))


def _agree(w: When, guess: date) -> bool:
    if w.precision == "day":
        return w.day == guess
    if w.precision == "month":
        return (w.day.year, w.day.month) == (guess.year, guess.month)
    return quarter_start(w.day) == quarter_start(guess)


def resolve(text: str, said_on: date, topic: str, guess: date | None = None) -> When | None:
    """The date a memory is about. With two dates, or a model's `guess` that differs, it is vague."""
    found = find_dates(text, said_on, ends=topic == "contract_end", past=topic == "just_switched")
    if topic == "new_budget":  # budgets start with a quarter, so "next year" is exact enough
        found = [When(w.day, "quarter") if w.precision == "none" else w for w in found]
    if not found:
        return None
    if guess is not None:
        agreed = [w for w in found if _agree(w, guess)]
        if len(agreed) == 1:
            return agreed[0]
    w = found[0]
    return When(w.day, w.precision, w.vague or len(found) > 1 or guess is not None)
