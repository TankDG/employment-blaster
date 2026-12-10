"""Paste any job link. We work out the company, then find its real job board.

The insight: a job board link is only ever useful as a way of learning a
company name. Once we have that, we go find the company's own ATS, which
has every role with a full description and no blocking. So Indeed, Xing,
Stepstone and the rest are treated as name lookups, not as sources.

Ladder, cheapest first:
  1. The link is already an ATS         -> use it directly
  2. The link is LinkedIn               -> guest endpoints
  3. The link is a known job board      -> scrape the company name off it
  4. Anything else                      -> read the page, guess the company
  then, in all cases:
  5. Company name -> search for its ATS -> pull every role
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, quote_plus

import yaml
from .profile import load_config, load_profile, home_city


def _home() -> str:
    return home_city(load_profile("config"))
from bs4 import BeautifulSoup

from .enrich import SEARCH_ENGINES
from .fetch_jobs import detect_ats, ATS_HOST_PATTERNS
from .http import Session, Blocked
from .models import Company, Job

# host fragment -> how to read the company name off that board's pages
JOB_BOARDS = {
    "indeed.":              {"name": "Indeed",            "company_sel": ['[data-company-name]', '[data-testid="inlineHeader-companyName"]', '.jobsearch-CompanyInfoWithoutHeaderImage a', '.jobsearch-InlineCompanyRating div']},
    "linkedin.com":         {"name": "LinkedIn",          "company_sel": ['.topcard__org-name-link', '.top-card-layout__second-subline a', 'a.topcard__org-name-link']},
    "welcometothejungle":   {"name": "Welcome to the Jungle", "company_sel": ['[data-testid="job-header-organization-title"]', 'header h2', 'a[href*="/companies/"]']},
    "join.com":             {"name": "Join",              "company_sel": ['[data-testid="company-name"]', 'header a[href*="/companies/"]', 'h2']},
    "berlinstartupjobs":    {"name": "Berlin Startup Jobs", "company_sel": ['.company-name', '.bsj-company', 'h2 a']},
    "startupmap.one":       {"name": "StartupMap",        "company_sel": ['h1', '[class*="company"]']},
    "jobdropberlin.com":    {"name": "Job Drop Berlin",   "company_sel": ['h1', '[class*="company"]']},
    "pegel.berlin":         {"name": "Pegel",             "company_sel": ['[class*="company"]', 'h2']},
    "glassdoor.":           {"name": "Glassdoor",         "company_sel": ['[data-test="employer-name"]', '.EmployerProfile_employerName__*']},
    "xing.com":             {"name": "Xing",              "company_sel": ['[data-testid="company-name"]', 'a[href*="/pages/"]']},
    "stepstone.":           {"name": "StepStone",         "company_sel": ['[data-at="header-company-name"]', '.listing-content a']},
    "wellfound.com":        {"name": "Wellfound",         "company_sel": ['[class*="company-name"]', 'h2 a']},
    "angel.co":             {"name": "AngelList",         "company_sel": ['[class*="company-name"]']},
    "otta.com":             {"name": "Otta",              "company_sel": ['h2', '[class*="company"]']},
    "jobs.ashbyhq.com":     {"name": "Ashby",             "company_sel": ['h1', '[class*="company"]']},
    "arbeitnow.com":        {"name": "Arbeitnow",         "company_sel": ['[class*="company"]', 'h2']},
    "honeypot.io":          {"name": "Honeypot",          "company_sel": ['[class*="company"]']},
}

# Noise that clings to a scraped company name
NAME_NOISE = re.compile(
    r"\b(gmbh|ug|ag|se|kg|mbh|ltd|limited|inc|llc|b\.?v\.?|s\.?a\.?|"
    r"careers?|jobs?|hiring|is hiring|we are hiring|stellenangebote)\b"
    r"|\(.*?\)|\[.*?\]|[|·•–—]\s*.*$",
    re.IGNORECASE,
)


@dataclass
class Resolution:
    company: Company
    pinned_job: Job | None = None
    board: str = ""
    note: str = ""

    def ok(self) -> bool:
        return bool(self.company and self.company.name)


class UniversalResolver:
    def __init__(self, config_dir: str | Path = "config"):
        cfg = Path(config_dir)
        self.settings = load_config(cfg, "settings")
        self.s = Session(config_dir, stage="search")
        search = self.settings.get("search") or {}
        self.engines = [e for e in search.get("engines", ["duckduckgo", "bing"])
                        if e in SEARCH_ENGINES]

    # ---------------------------------------------------------------- util

    @staticmethod
    def board_for(url: str) -> tuple[str, dict]:
        host = (urlparse(url).netloc or url).lower()
        for frag, meta in JOB_BOARDS.items():
            if frag in host:
                return meta["name"], meta
        return "", {}

    @staticmethod
    def clean_name(raw: str) -> str:
        if not raw:
            return ""
        name = NAME_NOISE.sub("", raw)
        name = re.sub(r"\s{2,}", " ", name).strip(" -–—|·,.")

        # A scraped string that reads like a sentence is not a company name.
        # Company names are short and rarely contain function words.
        if not (1 < len(name) <= 45) or len(name.split()) > 5:
            return ""
        if re.search(r"\b(a|an|the|our|your|we|you|to|for|with|and|join|team|"
                     r"role|position|apply|m/w/d|f/m/d)\b", name, re.IGNORECASE):
            return ""
        return name

    def _pages(self, query: str, stop_when=None) -> list[str]:
        pages = []
        for name in self.engines:
            try:
                r = self.s.get(SEARCH_ENGINES[name].format(q=quote_plus(query)),
                               allow_block=True)
            except Blocked:
                continue
            if r is None or not r.text:
                continue
            pages.append(r.text)
            if stop_when is None or stop_when(r.text):
                break
        return pages

    # ------------------------------------------------- company name from page

    def company_from_page(self, url: str) -> tuple[str, str, str]:
        """Returns (company_name, job_title, board_name)."""
        board, meta = self.board_for(url)
        r = self.s.get(url)
        if r is None:
            return "", "", board

        soup = BeautifulSoup(r.text, "html.parser")

        # Structured data is the most reliable source when present
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            for node in (data if isinstance(data, list) else [data]):
                if not isinstance(node, dict):
                    continue
                if node.get("@type") in ("JobPosting", "Job"):
                    org = node.get("hiringOrganization") or {}
                    nm = org.get("name") if isinstance(org, dict) else str(org)
                    if cleaned := self.clean_name(nm or ""):
                        return cleaned, node.get("title", ""), board

        # Then the board's own selectors
        for sel in meta.get("company_sel", []):
            if "*" in sel:
                continue
            try:
                el = soup.select_one(sel)
            except Exception:
                continue
            if el and (cleaned := self.clean_name(el.get_text(" ", strip=True))):
                title_el = soup.find("h1")
                return cleaned, title_el.get_text(strip=True) if title_el else "", board

        # Then og:site_name and the title tag
        if og := soup.find("meta", property="og:site_name"):
            if cleaned := self.clean_name(og.get("content", "")):
                return cleaned, "", board

        if soup.title and soup.title.string:
            parts = re.split(r"\s*[|·•–—]\s*|\s+at\s+|\s+bei\s+", soup.title.string)
            for part in reversed(parts):
                if cleaned := self.clean_name(part):
                    h1 = soup.find("h1")
                    return cleaned, h1.get_text(strip=True) if h1 else "", board

        return "", "", board

    # ----------------------------------------------------- company -> ATS

    def find_ats(self, company_name: str) -> tuple[str, str]:
        """Search for the company's public job board. Returns (kind, token)."""
        queries = [
            f'"{company_name}" jobs greenhouse OR lever OR ashby',
            f'"{company_name}" careers site:boards.greenhouse.io OR site:jobs.lever.co',
            f'{company_name} {_home()} careers open positions',
        ]
        for q in queries:
            for html in self._pages(q):
                for kind, patterns in ATS_HOST_PATTERNS.items():
                    for pat in patterns:
                        for m in re.finditer(pat, html, re.IGNORECASE):
                            token = m.group(1)
                            if token.lower() in ("www", "jobs", "api", "boards", "embed"):
                                continue
                            # Guard: token should echo the company name
                            stem = re.sub(r"[^a-z0-9]", "", company_name.lower())[:4]
                            if stem and stem in re.sub(r"[^a-z0-9]", "", token.lower()):
                                return kind, token
        return "", ""

    # -------------------------------------------------------------- resolve

    def resolve(self, url: str) -> Resolution:
        url = url.strip().strip(",").strip()

        # 1. already an ATS
        kind, token = detect_ats(url)
        if kind:
            return Resolution(
                company=Company(name=token.replace("-", " ").title(),
                                ats_kind=kind, ats_token=token, website=url),
                board=kind, note="direct ATS link")

        # 2. LinkedIn company page
        if "linkedin.com/company/" in url:
            slug = re.search(r"/company/([\w%.\-]+)", url)
            name = unquote(slug.group(1)).replace("-", " ").title() if slug else ""
            comp = Company(name=name, linkedin_url=url.split("?")[0])
            kind, token = self.find_ats(name) if name else ("", "")
            comp.ats_kind, comp.ats_token = kind, token
            return Resolution(company=comp, board="LinkedIn",
                              note="company page" + (f", ATS: {kind}" if kind else ""))

        # 3 and 4. any job board, or an unknown page
        name, title, board = self.company_from_page(url)
        if not name:
            return Resolution(company=Company(name=""), board=board,
                              note="could not read a company name off this page")

        comp = Company(name=name, website=url)
        kind, token = self.find_ats(name)
        comp.ats_kind, comp.ats_token = kind, token

        pinned = None
        if title:
            pinned = Job(title=title, company=name, url=url,
                         source=(board or "web").lower(), pinned=True)

        note = f"{board or 'web page'} -> {name}"
        if kind:
            note += f", ATS: {kind}/{token}"
        else:
            note += ", no ATS found, will try LinkedIn guest"
        return Resolution(company=comp, pinned_job=pinned, board=board, note=note)
