"""The real application link, from the company's own careers page.

LinkedIn's logged-out posting hides the Apply target behind a sign-in
modal, so the link is taken where it lives: the company site. The careers
page is opened, the applicant system it links to is read (Ashby,
Greenhouse, Lever, Personio, Join, Workable, Recruitee, Teamtailor,
SmartRecruiters, or a plain jobs page), and the posting with the closest
title becomes the application link.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .fetch_jobs import JobFetcher, detect_ats
from .http import Session
from .models import Job, Company

CAREER_PATHS = ("/careers", "/jobs", "/career", "/join", "/join-us", "/about/careers",
                "/company/careers", "/en/careers", "/de/karriere", "/karriere", "/open-positions",
                "/work-with-us", "/team", "/about")
ATS_HOSTS = ("ashbyhq.com", "greenhouse.io", "lever.co", "personio.de", "personio.com", "join.com",
             "workable.com", "recruitee.com", "teamtailor.com", "smartrecruiters.com", "bamboohr.com",
             "welcometothejungle.com", "breezy.hr", "rippling.com", "homerun.co", "jobs.dualoo.com",
             "softgarden.io", "hibob.com", "workday.com", "myworkdayjobs.com", "join.com")
CAREER_WORDS = ("career", "jobs", "job", "join", "hiring", "open position", "karriere", "stellen", "work with us", "we're hiring")


def _norm(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", (t or "").lower())
    t = re.sub(r"\b(m/f/d|m/w/d|f/m/d|w/m/d|all genders|remote|hybrid|berlin|germany|full.?time|part.?time)\b", " ", t)
    return re.sub(r"[^a-z0-9 ]+", " ", t).split()


GENERIC = {"senior", "junior", "lead", "head", "manager", "engineer", "specialist", "associate",
           "intern", "working", "student", "of", "and", "the", "for", "a", "an", "to", "in", "at"}
SYNONYMS = {"gtm": "gotomarket", "go": "", "market": "", "revops": "revenueoperations",
            "founders": "founder", "founder's": "founder"}


def title_similarity(a: str, b: str) -> float:
    wa, wb = _norm(a), _norm(b)
    if not wa or not wb:
        return 0.0
    def canon(ws):
        out = set()
        for w in ws:
            w = SYNONYMS.get(w, w)
            if w:
                out.add(w)
        return out
    sa, sb = canon(wa), canon(wb)
    da, db = sa - GENERIC, sb - GENERIC
    if da and db and not (da & db):
        return 0.0          # no distinctive word in common: not the same role
    overlap = len(sa & sb) / max(1, min(len(sa), len(sb)))
    seq = SequenceMatcher(None, " ".join(sorted(sa)), " ".join(sorted(sb))).ratio()
    return 0.6 * overlap + 0.4 * seq


class ApplyLinkFinder:
    def __init__(self, config_dir: str | Path = "config", fetcher: JobFetcher | None = None):
        self.cfg_dir = config_dir
        self.s = Session(config_dir, stage="direct", proxied=False)
        self.fetcher = fetcher or JobFetcher(config_dir)
        self.min_score = 0.55

    # --------------------------------------------------------- discovery

    def _get(self, url: str):
        r = self.s.get(url, retries=1, backoff=0, quiet=True)
        return r if r is not None and r.ok and len(r.text) > 500 else None

    def careers_links(self, comp: Company) -> list[str]:
        """Candidate pages: ATS links and careers links found on the home
        page and the usual careers paths."""
        if not comp.email_domain:
            return []
        base = f"https://{comp.email_domain}"
        found: list[str] = []
        seen: set[str] = set()

        def harvest(page_url: str, html: str) -> None:
            # Board references anywhere in the markup: iframes, scripts,
            # JSON blobs, data attributes, not only links.
            for m in re.finditer(r"https?://[\w./-]*(?:ashbyhq\.com|greenhouse\.io|lever\.co|personio\.de|personio\.com|join\.com|workable\.com|recruitee\.com|teamtailor\.com|smartrecruiters\.com|breezy\.hr|homerun\.co|softgarden\.io|myworkdayjobs\.com)[\w./?=&%-]*", html):
                u = m.group(0).rstrip(").,'\"")
                if u not in seen:
                    seen.add(u); found.insert(0, u)
            for m in re.finditer(r"greenhouse\.io/embed/job_board(?:/js)?\?for=([\w-]+)", html):
                u = f"https://boards.greenhouse.io/{m.group(1)}"
                if u not in seen:
                    seen.add(u); found.insert(0, u)
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = urljoin(page_url, a["href"].strip())
                if not href.startswith("http") or href in seen:
                    continue
                host = urlparse(href).netloc.lower()
                text = (a.get_text(" ", strip=True) or "").lower()
                path = urlparse(href).path.lower()
                if any(host.endswith(h) for h in ATS_HOSTS):
                    seen.add(href); found.insert(0, href)
                elif host.endswith(comp.email_domain) and any(w in text or w in path for w in CAREER_WORDS):
                    seen.add(href); found.append(href)

        home = self._get(base)
        if home is not None:
            harvest(home.url, home.text)
        for p in CAREER_PATHS:
            if len([f for f in found if any(h in f for h in ATS_HOSTS)]) >= 1:
                break
            r = self._get(base + p)
            if r is not None:
                harvest(r.url, r.text)
                if urlparse(r.url).path.rstrip("/") == p.rstrip("/") or p in r.url:
                    found.append(r.url)
        # follow one level: a careers page on the site usually links to the board
        for u in list(found)[:4]:
            if any(h in u for h in ATS_HOSTS):
                continue
            r = self._get(u)
            if r is not None:
                harvest(r.url, r.text)
        return found[:8]

    def probe_boards(self, comp: Company) -> list[str]:
        """Guess the board straight from the company name: the public APIs
        answer with the job list when the slug is right, 404 otherwise."""
        from .company_about import clean_name
        names = []
        for raw in (clean_name(comp.name), comp.email_domain.split(".")[0] if comp.email_domain else "",
                    self._li_slug(comp.linkedin_url)):
            base = re.sub(r"[^a-z0-9-]", "", (raw or "").lower().replace(" ", "-"))
            for cand in (base, base.replace("-", "")):
                if cand and cand not in names and len(cand) >= 3:
                    names.append(cand)
        hits = []
        for n in names[:4]:
            for url in (f"https://jobs.ashbyhq.com/{n}", f"https://boards.greenhouse.io/{n}",
                        f"https://jobs.lever.co/{n}", f"https://{n}.jobs.personio.de",
                        f"https://apply.workable.com/{n}", f"https://{n}.recruitee.com",
                        f"https://join.com/companies/{n}"):
                kind, token = detect_ats(url)
                if kind:
                    try:
                        if self.fetcher.from_ats(kind, token, comp.name):
                            hits.append(url)
                            continue
                    except Exception:
                        pass
                else:
                    r = self._get(url)
                    if r is not None and comp.name.split()[0].lower() in r.text.lower():
                        hits.append(r.url)
        return hits

    @staticmethod
    def _li_slug(url: str) -> str:
        m = re.search(r"linkedin\.com/company/([\w%.\-]+)", url or "", re.I)
        return m.group(1) if m else ""

    # ---------------------------------------------------------- matching

    def board_jobs(self, url: str, comp: Company) -> list[Job]:
        kind, token = detect_ats(url)
        if kind:
            try:
                return self.fetcher.from_ats(kind, token, comp.name)
            except Exception:
                return []
        # a plain page: every link whose text looks like a job title
        r = self._get(url)
        if r is None:
            return []
        out = []
        soup = BeautifulSoup(r.text, "html.parser")
        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True)
            if 6 <= len(text) <= 90 and len(text.split()) <= 10:
                out.append(Job(title=text, company=comp.name, url=urljoin(r.url, a["href"]),
                               apply_url=urljoin(r.url, a["href"]), source="careers"))
        return out

    def find(self, job: Job, comp: Company) -> tuple[str, str]:
        """(application url, note). Empty url when nothing matched."""
        pages = self.careers_links(comp)
        if not any(any(h in u for h in ATS_HOSTS) for u in pages):
            pages = self.probe_boards(comp) + pages
        if not pages:
            return "", "no careers page or job board found"
        best, best_score, best_page = None, 0.0, ""
        for page in pages:
            for cand in self.board_jobs(page, comp):
                sc = title_similarity(job.title, cand.title)
                if sc > best_score:
                    best, best_score, best_page = cand, sc, page
            if best_score >= 0.9:
                break
        if best and best_score >= self.min_score:
            return (best.apply_url or best.url), f"matched '{best.title}' ({best_score:.2f}) on {urlparse(best_page).netloc}"
        if best:
            return "", f"closest on the site was '{best.title}' ({best_score:.2f}), not close enough"
        return "", f"careers pages found ({len(pages)}) but no job list read"
