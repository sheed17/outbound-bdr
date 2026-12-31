"""Cheap rules that drop most city records before anything is searched or judged, then merge what is left.

Every drop has a reason, so the Friday ratings can show which rule is wrong."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from bdr.radar.feeds import OfficeSignal

MIN_COST = 50_000
OFFICE_NAICS = ("51", "52", "54", "55")

# The nine Bay Area counties: every city, plus the larger places with their own mailing name.
BAY_AREA = frozenset(
    (
        "alameda|albany|american canyon|antioch|atherton|belmont|belvedere|benicia|berkeley|brentwood|"
        "brisbane|burlingame|calistoga|campbell|castro valley|clayton|cloverdale|colma|concord|"
        "corte madera|cotati|cupertino|daly city|danville|dixon|dublin|east palo alto|el cerrito|"
        "emeryville|fairfax|fairfield|foster city|fremont|gilroy|half moon bay|hayward|healdsburg|"
        "hercules|hillsborough|lafayette|larkspur|livermore|los altos|los altos hills|los gatos|martinez|"
        "menlo park|mill valley|millbrae|milpitas|monte sereno|moraga|morgan hill|mountain view|napa|"
        "newark|novato|oakland|oakley|orinda|pacifica|palo alto|petaluma|piedmont|pinole|pittsburg|"
        "pleasant hill|pleasanton|portola valley|redwood city|richmond|rio vista|rohnert park|ross|"
        "san anselmo|san bruno|san carlos|san francisco|san jose|san leandro|san lorenzo|san mateo|"
        "san pablo|san rafael|san ramon|santa clara|santa rosa|saratoga|sausalito|sebastopol|sonoma|"
        "south san francisco|st helena|stanford|suisun city|sunnyvale|tiburon|union city|vacaville|"
        "vallejo|walnut creek|windsor|woodside|yountville|"
        # unincorporated places people write as their city
        "alamo|bay point|blackhawk|crockett|diablo|discovery bay|el granada|el sobrante|emerald hills|"
        "glen ellen|greenbrae|kensington|kentfield|kenwood|ladera|marin city|montara|moffett field|"
        "moss beach|north fair oaks|point reyes station|rodeo|stinson beach|sunol"
    ).split("|")
)
_CITY_SHORT = {
    "mt view": "mountain view",
    "so san francisco": "south san francisco",
    "s san francisco": "south san francisco",
    "ssf": "south san francisco",
    "e palo alto": "east palo alto",
    "saint helena": "st helena",
    "sf": "san francisco",
}


def normal_city(city: str | None) -> str:
    """ "St. Helena", "Mt View" and "So. San Francisco" are the cities they abbreviate."""
    words = " ".join(re.sub(r"[^a-z ]", " ", (city or "").lower().replace(".", "")).split())
    return _CITY_SHORT.get(words, words)


_OFFICE = re.compile(r"\boffices?\b", re.I)
_BUILD_OUT = re.compile(
    r"tenant\s+improv|\bt\.?\s?i\.?\b|\boffices?\b|\bworkplace\b|conference\s+room|combine suites", re.I
)
# An explicit new office in the description beats a non-office existing use (relay 029).
_NEW_OFFICE = re.compile(
    r"(?<!home )\bnew\s+offices?\b|tenant\s+improvements?\s+for\s+(?:an?\s+)?(?:new\s+)?offices?\b|"
    r"\bconver\w*\s+(?:\w+\s+){0,3}to\s+offices?\b|\boffice\s+(?:build[- ]?out|fit[- ]?out)\b",
    re.I,
)
_HOME = re.compile(r"\bhome office\b|dwelling|\bresidential\b|\bapartments?\b|\bcondo", re.I)
# Work on the building, not on a new office. Only a drop when nothing says build-out as well.
_UPKEEP = re.compile(
    r"\bsigns?\b|re-?roof|\bhvac\b|\bahu\b|ductwork|seismic|elevator|sprinkler|fire alarm|solar|\bups\b|"
    r"ev charg|parking lot|battery|\bmep\b|mechanical|electrical|plumbing|barrier removal|wheelchair|"
    r"phone booth|water heater|boiler|fa[cç]ade|window replac|generator|cell site|antenna",
    re.I,
)
_ENTITY = re.compile(
    r"\b(?:inc|incorporated|llc|l\.l\.c|llp|lp|corp|corporation|co|company|ltd|limited|pbc|pllc|pc|plc|gmbh|"
    r"holdings?|group|partners|foundation|usa|us)\b\.?",
    re.I,
)
_DROP_NAICS = {
    "44": "retail",
    "45": "retail",
    "721": "short-term lodging",
    "722": "restaurant",
    "812": "salon or personal care",
    "4853": "driver",
    "4921": "courier",
    "4922": "courier",
    "814": "household",
    "23": "building trade",
}
_HUMAN_NAICS = {
    "61": "school",
    "62": "health care",
    "92": "government",
    "311": "food company",
    "312": "food company",
}
_WORKPLACE_USES = re.compile(
    r"\boffices?\b|r ?& ?d|research|laborator|\blab\b|commercial/industrial|manufactur|warehouse", re.I
)
_HUMAN_USES = re.compile(r"school|hospital|medical|clinic|church|government|public", re.I)


@dataclass(frozen=True)
class Candidate:
    company_name: str | None
    address: str | None
    city: str | None
    signals: tuple[OfficeSignal, ...]
    score: int
    registration_only: bool = False  # a mail drop or coworking address: not an office on its own
    sources: frozenset[str] = field(default_factory=frozenset)


# ------------------------------------------------------------------ names and addresses


def normal_name(name: str | None) -> str:
    """ "Acme, Inc." and "ACME INC" are the same company."""
    words = re.sub(r"[^a-z0-9& ]", " ", re.sub(r"['’.]", "", (name or "").lower())).split()
    while len(words) > 1 and words[-1] in {
        "inc", "incorporated", "llc", "llp", "lp", "corp", "corporation", "co", "company", "ltd", "limited",
        "pbc", "pllc", "pc", "plc", "gmbh", "usa", "us",
    }:  # fmt: skip
        words.pop()
    return " ".join(words)


_SUITE = re.compile(
    r"(?:\b(?:suite|ste|unit|rm|room)\b[.:]?\s*#?|#)\s*([0-9]+[a-z]?|[a-z]-?[0-9]+|[a-z])\b", re.I
)
_FLOOR = re.compile(
    r"\b(?:(\d+)(?:st|nd|rd|th)?\s*/?\s*f(?:l(?:oor|r)?)?\b|(?:fl(?:oor)?|level|l)\.?\s*(\d+)\b)", re.I
)
_STREET_WORDS = {
    "street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "bl": "blvd", "drive": "dr",
    "road": "rd", "place": "pl", "parkway": "pkwy", "py": "pkwy", "court": "ct", "circle": "cir", "cl": "cir",
    "lane": "ln", "way": "wy", "north": "n", "south": "s", "east": "e", "west": "w", "square": "sq",
    "expressway": "ex", "plaza": "plz", "terrace": "ter",
}  # fmt: skip


def suite_of(signal: OfficeSignal) -> str | None:
    for text in (signal.address, signal.description):
        if m := _SUITE.search(text or ""):
            return m.group(1).lower().replace("-", "")
    for text in (signal.address, signal.description):
        if m := _FLOOR.search(text or ""):
            return f"fl{m.group(1) or m.group(2)}"
    return None


def normal_street(address: str | None) -> str:
    text = _SUITE.sub(" ", (address or "").lower())
    text = _FLOOR.sub(" ", text)
    words = re.sub(r"[^a-z0-9 ]", " ", text).split()
    return " ".join(_STREET_WORDS.get(w, w.lstrip("0") or w) for w in words)


def _place(address: str | None) -> str:
    """Street and suite. A mail drop in one suite says nothing about the rest of the tower."""
    m = _SUITE.search(address or "")
    return f"{normal_street(address)}|{m.group(1).lower() if m else ''}"


# ------------------------------------------------------------------ keep or drop


def _naics(signal: OfficeSignal, table: dict[str, str]) -> str | None:
    return next((why for code, why in table.items() if (signal.naics or "").startswith(code)), None)


def is_candidate(signal: OfficeSignal, do_not_pitch: Iterable[str] = ()) -> tuple[bool, str]:
    """(keep, why). A reason starting with "person:" is worth a person's look, never automatic outreach."""
    if signal.dead:
        return False, f"{signal.status}"
    if normal_city(signal.city) not in BAY_AREA:
        return False, "outside the Bay Area"
    if on_do_not_pitch(signal.company_name, None, do_not_pitch):
        return False, "on the do-not-pitch list"
    if signal.kind == "registered":
        if why := _naics(signal, _DROP_NAICS):
            return False, why
        if not _ENTITY.search(signal.owner_name or ""):
            return False, "registered under a personal name"
        if why := _naics(signal, _HUMAN_NAICS):
            return False, f"person: {why}"
        return True, "registered"
    if signal.kind == "lease_news":
        return True, "lease news"
    return _permit(signal)


def _domain(value: str) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", value.strip().lower()).split("/")[0]


def on_do_not_pitch(name: str | None, domain: str | None, do_not_pitch: Iterable[str]) -> bool:
    """The list holds company names and domains. City records have no domain, so a domain entry can only
    match once research knows the company's site (plan 3)."""
    entries = [x for x in do_not_pitch if x and x.strip()]
    names = {normal_name(x) for x in entries if "." not in x.strip()}
    domains = {_domain(x) for x in entries if "." in x.strip()}
    return bool((name and normal_name(name) in names) or (domain and _domain(domain) in domains))


def _permit(s: OfficeSignal) -> tuple[bool, str]:
    uses = f"{s.existing_use or ''} {s.proposed_use or ''}"
    if s.proposed_use and not _WORKPLACE_USES.search(s.proposed_use):
        return False, f"becoming {s.proposed_use.strip().lower()}"
    if _HOME.search(uses) or (_HOME.search(s.description) and not _OFFICE.search(uses)):
        return False, "a home"
    if _HUMAN_USES.search(uses):
        return False, "person: school, health care or public building"
    if s.existing_use and not _WORKPLACE_USES.search(uses) and not _NEW_OFFICE.search(s.description):
        return False, f"not an office: {s.existing_use.strip().lower()}"
    if not (_OFFICE.search(uses) or _BUILD_OUT.search(s.description)):
        return False, "nothing says office"
    if _UPKEEP.search(s.description) and not _BUILD_OUT.search(s.description):
        return False, "building upkeep"
    if s.cost is not None and s.cost < MIN_COST:
        return False, "under $50,000"
    return True, "office permit"


# ------------------------------------------------------------------ merge and score


def score(signals: Iterable[OfficeSignal]) -> int:
    signals = list(signals)
    base = {"lease_news": 5, "permit_issued": 3, "permit_filed": 2, "registered": 1}
    points = max(base[s.kind] for s in signals)
    cost = max((s.cost or 0 for s in signals), default=0)
    points += 3 if cost >= 1_000_000 else 2 if cost >= 250_000 else 0
    points += 2 if len({s.source for s in signals}) > 1 else 0
    points += 1 if any((s.naics or "").startswith(OFFICE_NAICS) for s in signals) else 0
    return points


def _keys(s: OfficeSignal) -> set[str]:
    """What makes two records the same move: the same record seen again (filed, then issued), the same
    company in the same city, or the same suite. Never the street address alone: a tower has many tenants."""
    keys, city = {f"id:{s.source}:{s.external_id}"}, normal_city(s.city)  # a record is itself
    if name := normal_name(s.company_name):
        keys.add(f"name:{name}|{city}")
    if (suite := suite_of(s)) and (street := normal_street(s.address)):
        keys.add(f"suite:{street}|{suite}|{city}")
    return keys


def _build(signals: list[OfficeSignal], shared: frozenset[str]) -> Candidate:
    unique = tuple({(s.source, s.external_id): s for s in signals}.values())
    best = max(unique, key=lambda s: (s.company_name is not None, s.kind != "registered", s.cost or 0))
    return Candidate(
        company_name=best.company_name,
        address=best.address,
        city=best.city,
        signals=unique,
        score=score(unique),
        registration_only=all(s.kind == "registered" for s in unique)
        and any(_place(s.address) in shared for s in unique),
        sources=frozenset(s.source for s in unique),
    )


def merge(
    signals: Iterable[OfficeSignal],
    recent: Iterable[Candidate] = (),
    shared_addresses: Iterable[str] = (),
) -> list[Candidate]:
    """One candidate per move, best first. `recent` is the last 180 days: a second record for a move we
    already have joins it instead of making a new one. `shared_addresses` are mail drops and coworking."""
    groups: list[tuple[set[str], list[OfficeSignal]]] = []
    for batch in [list(c.signals) for c in recent] + [[s] for s in signals]:
        keys = set().union(*(_keys(s) for s in batch))
        joined = [g for g in groups if g[0] & keys]
        for g in joined:
            groups.remove(g)
            keys |= g[0]
            batch = g[1] + batch
        groups.append((keys, batch))
    shared = frozenset(_place(a) for a in shared_addresses)
    found = [_build(batch, shared) for _, batch in groups]
    return sorted(found, key=lambda c: (-c.score, c.company_name or "~", c.address or ""))
