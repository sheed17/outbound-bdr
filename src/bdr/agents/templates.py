"""Sequence email templates from companies/<slug>/templates.yaml. Only approved wording is ever used.

An approval names a person and the hash of the exact subject and body they approved, so any later
edit to the wording drops the approval until someone approves it again.
"""

import hashlib
from collections.abc import Iterable
from typing import Literal

import yaml
from pydantic import BaseModel

from bdr.company import COMPANIES_DIR

STYLE_ORDER = ("john", "henry")  # John's phases are the default; Henry's are alternates


class Template(BaseModel):
    id: str
    phase: int
    style: Literal["john", "henry"]
    version: int
    subject: str
    body: str
    approved_by: str | None = None
    approved_hash: str | None = None
    bare_no_is_unclear: bool = False  # a bare "no" to this email can mean "go ahead"

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(f"{self.subject}\n---\n{self.body}".encode()).hexdigest()[:12]

    @property
    def approved(self) -> bool:
        return bool(self.approved_by) and self.approved_hash == self.content_hash

    @property
    def ref(self) -> str:
        return f"{self.id}@v{self.version}"

    def question_fragment(self) -> str:
        """The fixed start of the email's closing question, used to spot a bare "no" to it."""
        last = self.body.strip().split("\n\n")[-1]
        return last.split("{", 1)[0].strip()


class TemplateSet:
    def __init__(self, templates: Iterable[Template]):
        self.templates = list(templates)

    def pick(self, phase: int, contact_id: int | None, avoid: Iterable[str] = ()) -> Template | None:
        """An approved template for this phase that no colleague has had, rotated by contact.

        John's style first; Henry's only when every approved John version is taken.
        """
        taken = {ref.split("@")[0] for ref in avoid if ref}
        for style in STYLE_ORDER:
            free = sorted(
                (t for t in self.templates if t.phase == phase and t.style == style and t.approved),
                key=lambda t: t.id,
            )
            free = [t for t in free if t.id not in taken]
            if free:
                return free[(contact_id or 0) % len(free)]
        return None

    def bare_no_questions(self) -> list[str]:
        return [f for t in self.templates if t.bare_no_is_unclear and len(f := t.question_fragment()) > 10]


def load_templates(slug: str, include_unapproved: bool = False) -> TemplateSet:
    """Approved templates only, unless a preview asks for all of them."""
    data = yaml.safe_load((COMPANIES_DIR / slug / "templates.yaml").read_text())
    templates = [Template.model_validate(t) for t in data["templates"]]
    return TemplateSet(t for t in templates if include_unapproved or t.approved)
