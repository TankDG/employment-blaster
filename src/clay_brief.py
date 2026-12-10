"""The Clay handoff.

After `collect`, this writes everything you need to paste into Clay (or
Apollo) in one go, and nothing you don't:

  output/clay_input.csv     one row per company: name, domain, LinkedIn URL
  output/clay_brief.txt     the comma-separated lists, ready to paste
  output/clay_titles.txt    the job titles to search for, from contacts.yaml

Domain and LinkedIn URL are discovered here rather than during collection,
because they are only needed for companies that survived the job filter.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from urllib.parse import urlparse

import yaml
from .profile import load_config, load_profile, home_city


def _home() -> str:
    return home_city(load_profile("config"))
from bs4 import BeautifulSoup

from .enrich import SEARCH_ENGINES
from .http import Session, Blocked
from .models import Company

COMPANY_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/([\w%\-\.]+)", re.I)

# Hosts that are never a company's own domain
JUNK_DOMAINS = {
    "linkedin.com", "greenhouse.io", "lever.co", "ashbyhq.com", "recruitee.com",
    "workable.com", "personio.de", "jobdropberlin.com", "startupmap.one",
    "pegel.berlin", "crunchbase.com", "glassdoor.com", "indeed.com",
    "twitter.com", "x.com", "facebook.com", "wikipedia.org", "youtube.com",
    "github.com", "medium.com", "google.com", "bing.com", "duckduckgo.com",
}


def domain_of(url: str) -> str:
    try:
        host = urlparse(url if "//" in url else f"https://{url}").netloc.lower()
    except ValueError:
        return ""
    host = host.split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return "" if any(host == j or host.endswith("." + j) for j in JUNK_DOMAINS) else host


class ClayBrief:
    def __init__(self, config_dir: str | Path = "config"):
        cfg = Path(config_dir)
        self.cfg_dir = cfg
        self.settings = load_config(cfg, "settings")
        self.contacts_cfg = load_config(cfg, "contacts")
        self.s = Session(config_dir, stage="search")
        search = self.settings.get("search") or {}
        self.engines = [e for e in search.get("engines", ["duckduckgo", "bing"])
                        if e in SEARCH_ENGINES]

    # ------------------------------------------------------------- search

    def _pages(self, query: str, stop_when=None) -> list[str]:
        from urllib.parse import quote_plus
        pages = []
        for name in self.engines:
            try:
                r = self.s.get(SEARCH_ENGINES[name].format(q=quote_plus(query)),
                               allow_block=True)
            except Blocked:
                continue
            if r is None or not r.text:
                continue
            markers = {"duckduckgo": ('class="result', "web-result"), "bing": ("b_algo",),
                       "google": ('id="search"', "data-hveid")}.get(name, ())
            if not any(m in r.text for m in markers):
                self.s.rotate()
                continue
            pages.append(r.text)
            if stop_when is None or stop_when(r.text):
                break
        return pages

    def find_linkedin_company(self, comp: Company) -> str:
        if comp.linkedin_url:
            return comp.linkedin_url
        for q in (f'"{comp.name}" site:linkedin.com/company',
                  f'{comp.name} {_home()} linkedin company'):
            for html in self._pages(q, stop_when=COMPANY_RE.search):
                for m in COMPANY_RE.finditer(html):
                    slug = m.group(1).rstrip("/")
                    if slug.lower() not in ("setup", "admin"):
                        return f"https://www.linkedin.com/company/{slug}"
        return ""

    def find_domain(self, comp: Company) -> str:
        """Prefer a domain we already have, otherwise search for the site."""
        for candidate in (comp.website, comp.source_url):
            d = domain_of(candidate or "")
            if d:
                return d

        for q in (f'"{comp.name}" {_home()} official website',
                  f'{comp.name} careers'):
            for html in self._pages(q):
                soup = BeautifulSoup(html, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    # DuckDuckGo wraps results in a redirect
                    if "uddg=" in href:
                        from urllib.parse import parse_qs, unquote
                        qs = parse_qs(urlparse(href).query)
                        href = unquote(qs.get("uddg", [""])[0])
                    d = domain_of(href)
                    if not d:
                        continue
                    # Crude relevance check: company name echoes in the domain
                    stem = re.sub(r"[^a-z0-9]", "", comp.name.lower())[:6]
                    if stem and stem[:4] in d.replace("-", ""):
                        return d
        return ""

    # ------------------------------------------------------------- titles

    def target_titles(self) -> list[str]:
        """Plain-text job titles for Clay or Apollo.

        Read from clay_search_titles, never derived from the tier regex:
        stripping regex syntax produces nonsense like "co. founder".
        """
        titles = self.contacts_cfg.get("clay_search_titles") or []
        if not titles:
            raise ValueError(
                "config/contacts.yaml has no clay_search_titles list. "
                "Add one; the tier regex is not usable as search input."
            )
        return list(titles)

    # -------------------------------------------------------------- write

    def write(self, companies: dict[str, Company], out_dir: str | Path = "output",
              resolve: bool = True) -> dict[str, Path]:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)

        rows = []
        for comp in sorted(companies.values(), key=lambda c: c.name.lower()):
            # Free first: anything already sitting in the record.
            if not comp.email_domain:
                for candidate in (comp.website, comp.source_url):
                    d = domain_of(candidate or "")
                    if d:
                        comp.email_domain = d
                        break

            # Then paid: LinkedIn About, Wayback, then search.
            if resolve:
                if not comp.linkedin_url:
                    comp.linkedin_url = self.find_linkedin_company(comp)
                if not comp.email_domain and not getattr(comp, "about_tried", False):
                    from .company_about import AboutFetcher
                    AboutFetcher(self.cfg_dir).enrich(comp)

            print(f"  {comp.name:<24} {comp.email_domain or '(no domain)':<26} "
                  f"{comp.linkedin_url or '(no linkedin)'}")
            rows.append(comp)

        csv_path = out / "clay_input.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Company", "Domain", "LinkedIn URL", "Sector",
                        "Employees", "Open Roles"])
            for c in rows:
                w.writerow([c.name, c.email_domain, c.linkedin_url,
                            c.sector, c.employees, c.open_roles])

        titles = self.target_titles()
        titles_path = out / "clay_titles.txt"
        titles_path.write_text(", ".join(titles) + "\n", encoding="utf-8")

        domains = [c.email_domain for c in rows if c.email_domain]
        lis = [c.linkedin_url for c in rows if c.linkedin_url]
        missing = [c.name for c in rows if not (c.email_domain or c.linkedin_url)]

        brief = out / "clay_brief.txt"
        brief.write_text(
            "CLAY INPUT\n"
            "==========\n\n"
            f"{len(rows)} companies survived the job filter.\n"
            "Upload clay_input.csv as a new Clay table, or paste the lists below.\n\n"
            "--- COMPANY DOMAINS (comma separated) ---\n"
            f"{', '.join(domains)}\n\n"
            "--- COMPANY LINKEDIN URLS (comma separated) ---\n"
            f"{', '.join(lis)}\n\n"
            "--- JOB TITLES TO SEARCH ---\n"
            f"{', '.join(titles)}\n\n"
            "--- NO DOMAIN OR LINKEDIN FOUND, add by hand ---\n"
            f"{', '.join(missing) if missing else '(none)'}\n\n"
            "IN CLAY\n"
            "=======\n"
            "1. New table, import clay_input.csv.\n"
            "2. Add enrichment: Find People at Company.\n"
            "3. Company input: the Domain column (fall back to LinkedIn URL).\n"
            "4. Job titles: paste the list above.\n"
            "5. Limit: 3 to 5 people per company.\n"
            "6. Return columns: First Name, Last Name, Job Title, Company,\n"
            "   LinkedIn URL. Do NOT run email enrichment, this pipeline\n"
            "   builds addresses itself.\n"
            "7. Export CSV into the contacts/ folder.\n\n"
            "THEN\n"
            "====\n"
            "  python run.py contacts --csv contacts/\n"
            "  python run.py enrich\n"
            "  python run.py workbook\n",
            encoding="utf-8")

        return {"csv": csv_path, "brief": brief, "titles": titles_path}
