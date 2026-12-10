"""Job and company discovery.

Four sources, in order of preference:

  1. ATS public APIs (Greenhouse, Lever, Ashby, Recruitee, Workable)
     Full descriptions, structured, no blocking risk, fully permitted.
  2. Aggregators (StartupMap, Job Drop Berlin, Pegel)
     Plain HTML, updated daily, already pulled from the same ATS feeds.
  3. LinkedIn guest endpoints
     No login, no authwall for jobs. Used when nothing else has the company.
  4. A pasted job URL
     Whatever it points at, plus every other role at that company.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse, parse_qs, unquote

import yaml
from .profile import load_config
from bs4 import BeautifulSoup

from .http import Session
from .models import Job, Company, company_key, slugify

ATS_HOST_PATTERNS = {
    "greenhouse": [r"boards\.greenhouse\.io/([\w-]+)", r"job-boards\.greenhouse\.io/([\w-]+)"],
    "lever":      [r"jobs\.lever\.co/([\w-]+)"],
    "ashby":      [r"jobs\.ashbyhq\.com/([\w.-]+)"],
    "recruitee":  [r"([\w-]+)\.recruitee\.com"],
    "workable":   [r"apply\.workable\.com/([\w-]+)"],
    "personio":   [r"([\w-]+)\.jobs\.personio\.de"],
}


def detect_ats(url: str) -> tuple[str, str]:
    """('greenhouse', 'n8n') from a careers URL, or ('', '')."""
    for kind, patterns in ATS_HOST_PATTERNS.items():
        for p in patterns:
            m = re.search(p, url, re.IGNORECASE)
            if m:
                return kind, m.group(1)
    return "", ""


def _clean(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text("\n", strip=True)
    return re.sub(r"\n{3,}", "\n\n", text)


class JobFetcher:
    def __init__(self, config_dir: str | Path = "config"):
        self.cfg_dir = Path(config_dir)
        self.settings = load_config(self.cfg_dir, "settings")
        self.sources = self.settings["sources"]
        self.s = Session(config_dir, stage="aggregator")
        self.li = Session(config_dir, stage="linkedin_guest")

    # ------------------------------------------------------- ATS (best)

    def from_ats(self, kind: str, token: str, company: str) -> list[Job]:
        tpl = self.sources["ats"].get(kind)
        if not tpl:
            return []
        url = tpl.format(token=token)
        data = self.s.get_json(url)
        if data is None:
            return []

        jobs: list[Job] = []
        try:
            if kind == "greenhouse":
                for j in data.get("jobs", []):
                    jobs.append(Job(
                        title=j.get("title", ""), company=company,
                        url=j.get("absolute_url", ""), apply_url=j.get("absolute_url", ""),
                        source=f"ats:{kind}", job_id=str(j.get("id", "")),
                        location=(j.get("location") or {}).get("name", ""),
                        description=_clean(unquote(j.get("content", ""))),
                        posted=j.get("updated_at", "")))

            elif kind == "lever":
                for j in data:
                    cats = j.get("categories") or {}
                    jobs.append(Job(
                        title=j.get("text", ""), company=company,
                        url=j.get("hostedUrl", ""), apply_url=j.get("applyUrl", ""),
                        source=f"ats:{kind}", job_id=j.get("id", ""),
                        location=cats.get("location", ""),
                        remote=(cats.get("commitment") or ""),
                        description=_clean(j.get("descriptionPlain") or j.get("description", "")),
                        posted=str(j.get("createdAt", ""))))

            elif kind == "ashby":
                for j in data.get("jobs", []):
                    jobs.append(Job(
                        title=j.get("title", ""), company=company,
                        url=j.get("jobUrl", ""), apply_url=j.get("applyUrl") or j.get("jobUrl", ""),
                        source=f"ats:{kind}", job_id=j.get("id", ""),
                        location=j.get("location", ""),
                        remote="remote" if j.get("isRemote") else "",
                        description=_clean(j.get("descriptionHtml") or j.get("descriptionPlain", "")),
                        posted=j.get("publishedAt", "")))

            elif kind == "recruitee":
                for j in data.get("offers", []):
                    jobs.append(Job(
                        title=j.get("title", ""), company=company,
                        url=j.get("careers_url", ""), apply_url=j.get("careers_apply_url", ""),
                        source=f"ats:{kind}", job_id=str(j.get("id", "")),
                        location=j.get("location", ""),
                        description=_clean(j.get("description", "")),
                        posted=j.get("published_at", "")))

            elif kind == "workable":
                for j in (data.get("jobs") or []):
                    jobs.append(Job(
                        title=j.get("title", ""), company=company,
                        url=j.get("url", ""), apply_url=j.get("application_url") or j.get("url", ""),
                        source=f"ats:{kind}", job_id=j.get("shortcode", ""),
                        location=", ".join(filter(None, [j.get("city"), j.get("country")])),
                        remote="remote" if j.get("telecommuting") else "",
                        description=_clean(j.get("description", "")),
                        posted=j.get("published_on", "")))
        except (AttributeError, TypeError) as exc:
            print(f"  ! {kind} payload shape unexpected for {company}: {exc}")
            return []

        for j in jobs:
            j.company_slug = slugify(company)
        return jobs

    # ----------------------------------------------- aggregator: StartupMap

    def startupmap_berlin(self) -> tuple[list[Job], dict[str, Company]]:
        """Every Berlin job on StartupMap, plus the companies behind them."""
        jobs: list[Job] = []
        companies: dict[str, Company] = {}

        r = self.s.get(self.sources["startupmap"]["jobs_url"])
        if r is None:
            return jobs, companies

        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select('a[href*="/startup/"]'):
            text = a.get_text(" ", strip=True)
            if "—" not in text and " - " not in text:
                continue
            sep = "—" if "—" in text else " - "
            title, _, comp = text.rpartition(sep)
            title, comp = title.strip(), comp.strip()
            if not title or not comp:
                continue

            slug = a["href"].rstrip("/").split("/")[-1]
            jobs.append(Job(title=title, company=comp, source="startupmap",
                            company_slug=slug, location="Berlin",
                            url=f"https://startupmap.one{a['href']}"))
            companies.setdefault(company_key(comp), Company(
                name=comp, slug=slug, source_url=f"https://startupmap.one{a['href']}"))

        return jobs, companies

    # ------------------------------------------------- aggregator: Job Drop

    def jobdrop_companies(self) -> dict[str, Company]:
        """The company directory, with stage, sector, size and investors."""
        out: dict[str, Company] = {}
        r = self.s.get(self.sources["jobdrop"]["startups_url"])
        if r is None:
            return out

        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.select('a[href*="/startups/"]'):
            href = a.get("href", "")
            slug = href.rstrip("/").split("/")[-1]
            if slug in ("startups", ""):
                continue
            text = a.get_text(" ", strip=True)

            m = re.search(r"(\d+)\s+OPEN ROLES?", text, re.IGNORECASE)
            roles = int(m.group(1)) if m else 0
            name = re.split(r"\s*\d+\s+OPEN ROLES?", text, flags=re.IGNORECASE)[0]
            # Leading sector word and single-letter avatar, e.g. "AI-native A Acme"
            name = re.sub(r"^[\w /&.-]+?\s+\w\s+", "", name).strip()
            name = re.split(r"\s*[🦄🦏📈🐇]", name)[0].strip()
            if not name:
                name = slug.replace("-", " ").title()

            emp = re.search(r"([\d,]+\+?)\s*employees", text, re.IGNORECASE)
            stage = "Unicorn" if "Unicorn" in text else (
                "Decacorn" if "Decacorn" in text else (
                    "Public" if "Public" in text else (
                        "Early-stage" if "Early-stage" in text else "")))

            out[company_key(name)] = Company(
                name=name, slug=slug, open_roles=roles, stage=stage,
                employees=emp.group(1) if emp else "",
                source_url=f"https://jobdropberlin.com/startups/{slug}")
        return out

    def load_seed_companies(self) -> dict[str, Company]:
        """The already-harvested Job Drop snapshot, so a run needs no scrape."""
        import csv
        path = Path(self.settings["paths"]["seed_csv"])
        if not path.exists():
            return {}
        out: dict[str, Company] = {}
        with path.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                name = row.get("Company", "").strip()
                if not name:
                    continue
                details = row.get("Stage / Funding / Investors", "")
                emp = re.search(r"([\d,]+\+?)\s*employees", details)
                out[company_key(name)] = Company(
                    name=name, slug=row.get("Profile URL", "").rstrip("/").split("/")[-1],
                    sector=row.get("Sector", ""),
                    stage=details.split(";")[0].strip() if details else "",
                    employees=emp.group(1) if emp else "",
                    investors=details,
                    open_roles=int(row.get("Open Roles") or 0),
                    source_url=row.get("Profile URL", ""))
                site = (row.get("Website") or "").strip().rstrip("/")
                if site:       # the website listed on the Job Drop profile
                    host = re.sub(r"^https?://(www\.)?", "", site).split("/")[0].lower()
                    c = out[company_key(name)]
                    c.website, c.email_domain, c.domain_source = f"https://{host}", host, "jobdrop"
        return out

    # --------------------------------------------------- aggregator: Pegel

    def pegel_ai_jobs(self) -> list[Job]:
        """Berlin AI roles, already tagged onsite/remote and German-required."""
        jobs: list[Job] = []
        r = self.s.get(self.sources["pegel"]["ai_jobs_url"])
        if r is None:
            return jobs

        soup = BeautifulSoup(r.text, "html.parser")
        for li in soup.find_all(["li", "article"]):
            text = li.get_text(" · ", strip=True)
            if "Posted" not in text or "Berlin" not in text:
                continue
            parts = [p.strip() for p in text.split("·") if p.strip()]
            if len(parts) < 3:
                continue
            link = li.find("a", href=True)
            remote = next((p.lower() for p in parts
                           if p.lower() in ("onsite", "remote", "hybrid")), "")
            jobs.append(Job(
                title=parts[0], company=parts[1], location="Berlin",
                remote=remote, source="pegel",
                url=link["href"] if link else "",
                german_required="German required" in text and "No German" not in text))
        return jobs

    # ----------------------------------------------------- LinkedIn guest

    @staticmethod
    def parse_linkedin_url(url: str) -> dict:
        """Pull job id / company slug / company id out of any LinkedIn URL."""
        out = {}
        if m := re.search(r"/jobs/view/(?:[\w-]*-)?(\d{6,})", url):
            out["job_id"] = m.group(1)
        if m := re.search(r"currentJobId=(\d+)", url):
            out["job_id"] = m.group(1)
        if m := re.search(r"/company/([\w%.-]+)", url):
            out["company_slug"] = unquote(m.group(1)).rstrip("/")
        q = parse_qs(urlparse(url).query)
        if "f_C" in q:
            out["company_id"] = q["f_C"][0]
        return out

    def linkedin_company_id(self, slug: str) -> str:
        r = self.li.get(f"https://www.linkedin.com/company/{slug}/",
                        retries=4, backoff=0)
        if r is None:
            return ""
        for pat in (r"urn:li:organization:(\d+)", r"urn:li:fsd_company:(\d+)", r"f_C=(\d+)"):
            if m := re.search(pat, r.text):
                return m.group(1)
        return ""

    def linkedin_company_jobs(self, company_id: str, company: str = "") -> list[Job]:
        jobs, start = [], 0
        while start < 1000:
            r = self.li.get(self.sources["linkedin_guest"]["search_url"],
                            params={"f_C": company_id, "start": start},
                            retries=4, backoff=0)
            if r is None or not r.text.strip():
                break
            soup = BeautifulSoup(r.text, "html.parser")
            cards = soup.select("li div.base-card, div.base-card")
            if not cards:
                break
            for c in cards:
                urn = c.get("data-entity-urn", "")
                title_el = c.select_one("h3")
                loc_el = c.select_one(".job-search-card__location")
                comp_el = c.select_one("h4")
                link = c.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
                jobs.append(Job(
                    title=title_el.get_text(strip=True) if title_el else "",
                    company=company or (comp_el.get_text(strip=True) if comp_el else ""),
                    location=loc_el.get_text(strip=True) if loc_el else "",
                    job_id=urn.split(":")[-1] if urn else "",
                    url=(link["href"].split("?")[0] if link else ""),
                    source="linkedin"))
            start += len(cards)
        return jobs

    @staticmethod
    def _jsonld_job(html: str) -> dict:
        """Pull a JobPosting out of a page's structured data, if present."""
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            for node in (data if isinstance(data, list) else [data]):
                if not isinstance(node, dict) or node.get("@type") not in ("JobPosting", "Job"):
                    continue
                org = node.get("hiringOrganization") or {}
                loc = node.get("jobLocation") or {}
                if isinstance(loc, list):
                    loc = loc[0] if loc else {}
                addr = (loc or {}).get("address") or {}
                org_url = ""
                if isinstance(org, dict):
                    for k in ("sameAs", "url"):
                        v = org.get(k)
                        if isinstance(v, list):
                            v = v[0] if v else ""
                        if v and "linkedin.com/company" in str(v):
                            org_url = str(v).split("?")[0]
                            break
                return {
                    "title": node.get("title", ""),
                    "company": org.get("name", "") if isinstance(org, dict) else str(org),
                    "company_url": org_url,
                    "location": ", ".join(filter(None, [
                        addr.get("addressLocality", ""), addr.get("addressCountry", "")
                        if isinstance(addr.get("addressCountry"), str) else ""])),
                    "description": _clean(node.get("description", "")),
                    "criteria": {},
                }
        return {}

    @staticmethod
    def _apply_link(html: str) -> tuple[str, bool]:
        """The real application target behind LinkedIn's Apply button.

        Off-site postings wrap it in /jobs/view/externalApply/<id>?url=...,
        and the guest job page also ships it in <code id="applyUrl">.
        Easy Apply postings have neither: the posting is the application.
        Returns (url, easy_apply)."""
        from urllib.parse import unquote
        import html as html_mod
        text = html_mod.unescape(html)
        for pat in (r'externalApply/\d+\?url=([^&"\'\s]+)',
                    r'<code id="applyUrl"[^>]*>\s*<!--\s*"?(https?://[^"<\s]+)"?\s*-->',
                    r'"applyUrl"\s*:\s*"(https?://[^"]+)"',
                    r'"companyApplyUrl"\s*:\s*"(https?://[^"]+)"'):
            m = re.search(pat, text)
            if m:
                url = unquote(m.group(1)).replace("\\/", "/")
                if "linkedin.com" not in url.split("?")[0]:
                    return url, False
        if re.search(r'apply-link-onsite|"easyApply"|Easy Apply|Einfach bewerben', text):
            return "", True
        return "", False

    def linkedin_job_detail(self, job_id: str) -> dict:
        """Guest API first, then the public page's structured data.

        Both fail fast. LinkedIn 429s the guest endpoint readily, and we
        only need the company name from it, which search can also supply.
        """
        url = self.sources["linkedin_guest"]["posting_url"].format(job_id=job_id)
        r = self.li.get(url, retries=5, backoff=0)

        if r is None:
            # The public job page still carries JobPosting JSON-LD for
            # logged-out visitors more often than the guest API answers.
            r = self.li.get(f"https://www.linkedin.com/jobs/view/{job_id}",
                            retries=4, backoff=0)
            if r is None:
                print("  LinkedIn declined both routes, falling back to search")
                return {}
            if d := self._jsonld_job(r.text):
                d["apply_url"], d["easy_apply"] = self._apply_link(r.text)
                return d
        soup = BeautifulSoup(r.text, "html.parser")
        desc = soup.select_one(".show-more-less-html__markup, .description__text")
        criteria = {}
        for item in soup.select(".description__job-criteria-item"):
            k = item.find("h3")
            v = item.find("span")
            if k and v:
                criteria[k.get_text(strip=True)] = v.get_text(strip=True)
        title = soup.select_one("h1, .top-card-layout__title")
        comp = soup.select_one(".topcard__org-name-link, .top-card-layout__second-subline a")
        company_url = ""
        for a in soup.select('a[href*="/company/"]'):
            href = a.get("href", "").split("?")[0]
            if "/company/" in href:
                company_url = href if href.startswith("http") else f"https://www.linkedin.com{href}"
                break
        # The location is the bullet flavor; the plain flavor is the company.
        loc = (soup.select_one(".topcard__flavor--bullet")
               or soup.select_one(".top-card-layout__second-subline .topcard__flavor--bullet")
               or soup.select_one(".job-details-jobs-unified-top-card__bullet"))
        apply_url, easy = self._apply_link(r.text)
        return {
            "title": title.get_text(strip=True) if title else "",
            "company": comp.get_text(strip=True) if comp else "",
            "location": loc.get_text(strip=True) if loc else "",
            "description": desc.get_text("\n", strip=True) if desc else "",
            "company_url": company_url,
            "criteria": criteria,
            "apply_url": apply_url,
            "easy_apply": easy,
        }

    # ------------------------------------------------------- orchestration

    def jobs_for_company(self, comp: Company) -> list[Job]:
        """Every open role at one company. LinkedIn is the main path; the
        company's own ATS is used when it exists because its descriptions
        are complete, but it is never required."""
        li_jobs: list[Job] = []
        if comp.linkedin_company_id:
            li_jobs = self.linkedin_company_jobs(comp.linkedin_company_id, comp.name)
            if li_jobs:
                print(f"  {comp.name}: {len(li_jobs)} roles via LinkedIn")

        if comp.ats_kind and comp.ats_token:
            ats_jobs = self.from_ats(comp.ats_kind, comp.ats_token, comp.name)
            if ats_jobs:
                print(f"  {comp.name}: {len(ats_jobs)} roles via {comp.ats_kind}")
                if not li_jobs:
                    return ats_jobs
                # Merge: ATS text is fuller, LinkedIn link is what you asked for
                by_title = {slugify(j.title): j for j in ats_jobs}
                for j in li_jobs:
                    a = by_title.get(slugify(j.title))
                    if a and not j.description:
                        j.description = a.description
                        j.apply_url = j.apply_url or a.apply_url or a.url
                return li_jobs

        if li_jobs:
            # Pull each posting's full text from the guest API
            for j in li_jobs:
                if j.job_id and not j.description:
                    d = self.linkedin_job_detail(j.job_id)
                    if d:
                        j.description = d.get("description", "")
                        j.location = j.location or d.get("location", "")
            return li_jobs

        if comp.linkedin_url:
            slug = self.parse_linkedin_url(comp.linkedin_url).get("company_slug")
            if slug:
                cid = self.linkedin_company_id(slug)
                if cid:
                    comp.linkedin_company_id = cid
                    jobs = self.linkedin_company_jobs(cid, comp.name)
                    if jobs:
                        print(f"  {comp.name}: {len(jobs)} roles via LinkedIn guest")
                        return jobs

        print(f"  {comp.name}: no route to its job list")
        return []

    def from_pasted_url(self, url: str) -> tuple[Optional[Job], Optional[Company]]:
        """Mode A: a job posting link. Returns the pinned job and its company."""
        kind, token = detect_ats(url)
        if kind:
            comp = Company(name=token.replace("-", " ").title(),
                           ats_kind=kind, ats_token=token, website=url)
            jobs = self.from_ats(kind, token, comp.name)
            target = next((j for j in jobs if j.url and j.url.rstrip("/") in url), None)
            if target:
                target.pinned = True
                return target, comp
            return None, comp

        parsed = self.parse_linkedin_url(url)
        # currentJobId is the job open on the page when the link was copied:
        # that is the job meant, even on a search or company-jobs URL.
        if jid := parsed.get("job_id"):
            d = self.linkedin_job_detail(jid)
            if d.get("title"):
                job = Job(title=d["title"], company=d["company"], location=d["location"],
                          description=d["description"], url=url, job_id=jid,
                          source="linkedin", pinned=True,
                          apply_url=d.get("apply_url", ""), easy_apply=bool(d.get("easy_apply")))
                if "/jobs/view/" not in url:
                    job.url = f"https://www.linkedin.com/jobs/view/{jid}/"
                comp = Company(name=d["company"], linkedin_url=d.get("company_url", ""))
                if comp.linkedin_url:
                    print(f"  company page: {comp.linkedin_url}")
                if job.apply_url:
                    print(f"  apply at: {job.apply_url[:90]}")
                elif job.easy_apply:
                    print("  Easy Apply on LinkedIn")
                return job, comp

        # A jobs-search URL carries f_C, the company id. That is the single
        # most useful thing on the page: it unlocks the whole job list.
        if cid := parsed.get("company_id"):
            comp = Company(name="", linkedin_company_id=cid,
                           linkedin_url=f"https://www.linkedin.com/company/{cid}/")
            probe = self.linkedin_company_jobs(cid)
            if probe:
                comp.name = next((j.company for j in probe if j.company), "")
                print(f"  company id {cid}: {len(probe)} roles listed")
            if not comp.name:
                comp.name = f"company-{cid}"
            return None, comp

        if slug := parsed.get("company_slug"):
            return None, Company(name=slug.replace("-", " ").title(),
                                 slug=slug, linkedin_url=url)

        if "linkedin.com" in url:
            # Nothing more to try here; the resolver has the proxied session
            # and the search fallback.
            return None, None

        r = self.s.get(url, retries=1, backoff=0)
        if r is None:
            return None, None
        soup = BeautifulSoup(r.text, "html.parser")
        title = soup.find("h1")
        return Job(title=title.get_text(strip=True) if title else "",
                   company="", url=url, source="web",
                   description=_clean(r.text), pinned=True), None
