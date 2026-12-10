"""Shared data structures for the Employment Blaster pipeline."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import Optional


def slugify(name: str) -> str:
    """Company name to a filesystem- and URL-safe slug."""
    s = re.sub(r"[^\w\s-]", "", name, flags=re.UNICODE).strip().lower()
    return re.sub(r"[\s_-]+", "-", s)


def company_key(name: str) -> str:
    """Aggressive normalisation used only for deduplication.

    'Acme AI', 'acme.ai', 'ACME  AI GmbH' all collapse to 'acmeai'.
    """
    s = name.lower()
    s = re.sub(
        r"\b(gmbh|ug|ag|ltd|limited|inc|llc|bv|b\.v\.|sa|s\.a\.|se|kg|co|corp|"
        r"holding|group|technologies|technology|labs|lab)\b",
        " ",
        s,
    )
    return re.sub(r"[^a-z0-9]", "", s)


@dataclass
class Job:
    """One job posting."""

    title: str
    company: str
    url: str = ""
    source: str = ""                 # startupmap | jobdrop | pegel | linkedin | ats:<kind>
    location: str = ""
    description: str = ""
    apply_url: str = ""              # the real application link, if we found one
    easy_apply: bool = False         # LinkedIn Easy Apply: the posting is the application
    apply_tried: bool = False        # application link already searched once
    posted: str = ""
    job_id: str = ""
    company_slug: str = ""
    remote: str = ""                 # onsite | remote | hybrid | ""
    german_required: Optional[bool] = None

    # Populated by the filter engine
    passed: bool = False
    score: int = 0
    cluster: str = ""
    matched_terms: list[str] = field(default_factory=list)
    reject_reason: str = ""
    pinned: bool = False             # a job the user pasted: bypasses scoring
    sibling: bool = False            # another open role found on the same company's site: kept, not the CV target

    def key(self) -> str:
        return f"{company_key(self.company)}::{slugify(self.title)}"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Company:
    """One target company."""

    name: str
    slug: str = ""
    sector: str = ""
    stage: str = ""
    employees: str = ""
    investors: str = ""
    website: str = ""
    linkedin_url: str = ""
    linkedin_company_id: str = ""
    ats_kind: str = ""               # greenhouse | lever | ashby | ...
    ats_token: str = ""
    email_domain: str = ""
    email_format: str = ""           # e.g. "{first}.{last}"
    open_roles: int = 0
    source_url: str = ""
    about_tried: bool = False
    aliases: list[str] = field(default_factory=list)   # other spellings (LinkedIn display name, Clay)
    manual: bool = False             # domain / format typed by hand: never overwritten
    domain_source: str = ""          # posting | linkedin | search | wayback | manual
    candidate_domain: str = ""       # name-matching site the search found but could not confirm
    format_confirmed: bool = False   # legacy flag; the mail server no longer changes the format
    format_source: str = ""          # rocketreach | manual | masks | smtp
    rocketreach_url: str = ""        # the company's RocketReach email-format page
    stage: str = ""                  # set by hand or by the status check; "" = worked out from the emails
    stage_updated: str = ""
    stage_note: str = ""
    applied_on: str = ""
    rejected: bool = False           # they said no: nothing more is drafted, mail moves to the rejected label

    def key(self) -> str:
        return company_key(self.name)

    def size_estimate(self) -> Optional[int]:
        """Best-effort integer from strings like '20+ employees' or '1,500+'."""
        if not self.employees:
            return None
        m = re.search(r"([\d,]+)", self.employees)
        if not m:
            return None
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            return None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Contact:
    """One person at a target company."""

    first_name: str = ""
    last_name: str = ""
    title: str = ""
    company: str = ""
    linkedin_url: str = ""
    email: str = ""
    email_status: str = ""           # verified | unverified | invalid | guessed
    location: str = ""
    source: str = ""                 # clay | apollo | manual | resolved

    # Populated by the tiering logic
    tier: int = 99
    tier_label: str = ""
    selected: bool = False
    gets_email: bool = False
    priority: str = ""              # "top" (written by hand) | "other" (template)

    # Populated later, by Claude in chat
    linkedin_note: str = ""
    email_subject: str = ""
    email_body: str = ""
    text_source: str = ""            # api | claude | template ("" = unknown or written by hand)
    status: str = "READY"            # READY | DRAFTED | SENT | SKIP | BOUNCED
    drafted_on: str = ""             # dates set by the Gmail step (YYYY-MM-DD)
    sent_on: str = ""
    replied: bool = False

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def key(self) -> str:
        return f"{company_key(self.company)}::{slugify(self.full_name)}"

    def to_dict(self) -> dict:
        return asdict(self)


def cv_path(cv_dir: str, pattern: str, company: str) -> str:
    """Where the CV built for a company is saved."""
    import re
    from pathlib import Path
    folder = re.sub(r'[\\/:*?"<>|]+', "", company).strip() or slugify(company)
    return str(Path(cv_dir) / pattern.format(company=folder, company_slug=slugify(company)))
