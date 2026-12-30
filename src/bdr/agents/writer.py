"""The writer drafts emails as structured data. The Claude writer arrives in Task 6."""

from typing import Protocol

from pydantic import BaseModel


class Draft(BaseModel):
    subject: str
    body: str
    facts_used: list[str]


class Writer(Protocol):
    def write_first(self, contact, company, trigger, profile, avoid_openings: list[str]) -> Draft: ...
    def write_follow_up(self, contact, company, step: int, profile) -> Draft: ...
    def write_reply(self, contact, thread: list[str], read, profile, kind: str, offer) -> Draft: ...


OPENINGS = [
    "Saw {company} is opening a new office in {city}.",
    "Noticed {company} is growing its team in {city}.",
    "Congrats on the new space for {company} in {city}.",
]
FOLLOW_UPS = {
    2: "Hey {first}, wanted to make sure this didn't get flagged to spam.",
    3: "Hey {first}, wanted to share a bit more about {name}. {phase_3}",
    4: "Hi {first}, I certainly don't want to make myself a pest. "
    "If you consider coffee a perk, I'd love to connect.",
}


class FakeWriter:
    def __init__(self):
        self.calls: list[tuple] = []

    def write_first(self, contact, company, trigger, profile, avoid_openings) -> Draft:
        self.calls.append(("first", contact.email, tuple(avoid_openings)))
        fmt = {"company": company.name, "city": company.city or "town"}
        opening = next(o.format(**fmt) for o in OPENINGS if o.format(**fmt) not in avoid_openings)
        body = f"Hey {contact.first_name},\n\n{opening}\n\n{profile.pitch}\n\nOpen to a quick chat?"
        return Draft(subject=f"{company.name}, {profile.name}", body=body, facts_used=[])

    def write_follow_up(self, contact, company, step, profile) -> Draft:
        self.calls.append(("follow_up", contact.email, step))
        text = FOLLOW_UPS[step].format(
            first=contact.first_name, name=profile.name, phase_3=profile.phase_3_pitch
        )
        return Draft(subject=f"{company.name}, {profile.name}", body=text, facts_used=[])

    def write_reply(self, contact, thread, read, profile, kind, offer) -> Draft:
        self.calls.append(("reply", contact.email, kind, read.category if read else None))
        if kind == "nudge":
            text = "Wanted to bring this back to the top of your inbox. Does one of those times work?"
        elif kind == "check_back":
            text = "You asked me to check back around now. Is this a better time to talk coffee?"
        elif read and read.category == "soft_no":
            text = "Totally understand. If it helps, we can bring a free coffee pop-up by for the team."
        elif offer:
            text = "Thanks for getting back to me. Would one of these times work for a quick call?"
        else:
            text = "Thanks for getting back to me. Do you happen to oversee the Bay Area office as well?"
        return Draft(subject="Re: coffee", body=f"Hi {contact.first_name},\n\n{text}", facts_used=[])
