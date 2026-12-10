"""Orchestration: turns a list of links into the workbook."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from .profile import load_config

from .build_workbook import build
from .build_cv import CVBuilder
from . import sheet_sync
from .clay_brief import ClayBrief
from .company_about import AboutFetcher
from .contacts import ContactLoader
from .enrich import Enricher
from .fetch_jobs import JobFetcher, detect_ats
from .universal_resolver import UniversalResolver
from .filter_engine import FilterEngine
from .models import Job, Company, Contact, company_key


class Pipeline:
    def __init__(self, config_dir: str | Path = "config"):
        self.cfg_dir = Path(config_dir)
        self.settings = load_config(self.cfg_dir, "settings")
        self.paths = self.settings["paths"]

        self.fetcher = JobFetcher(config_dir)
        self.resolver = UniversalResolver(config_dir)
        self.about = AboutFetcher(config_dir)
        self.filters = FilterEngine(config_dir)
        self.loader = ContactLoader(config_dir)
        self.enricher = Enricher(config_dir)

        self.companies: dict[str, Company] = {}
        self.jobs: list[Job] = []
        self.rejected: list[Job] = []
        self.contacts: list[Contact] = []

        self.cache = Path(self.paths.get("cache_dir", ".cache"))
        self.cache.mkdir(parents=True, exist_ok=True)

    # -------------------------------------------------------------- intake

    def add_links(self, links: list[str]) -> None:
        """Mode A (job URL) and Mode B (company URL), mixed freely."""
        seed = self.fetcher.load_seed_companies()

        for raw in links:
            url = raw.strip().strip(",")
            if not url:
                continue
            print(f"\n→ {url}")

            job, comp = self.fetcher.from_pasted_url(url)

            # Nothing recognised it as an ATS or LinkedIn link, so treat it
            # as any other job board: read the company name, then find its
            # own board.
            if not (comp and comp.name):
                res = self.resolver.resolve(url)
                print(f"  {res.note}")
                if res.ok():
                    comp = res.company
                    job = job or res.pinned_job
                else:
                    print("  skipped, nothing usable on that page")
                    continue

            if comp and comp.name:
                from .company_about import clean_name
                brand = clean_name(comp.name)
                if brand and brand != comp.name:
                    comp.aliases.append(comp.name)
                    if job:
                        job.company = brand
                    comp.name = brand
                key = comp.key()
                known = seed.get(key)
                if known:   # enrich from the seed snapshot
                    for field in ("sector", "stage", "employees", "investors", "open_roles"):
                        if not getattr(comp, field):
                            setattr(comp, field, getattr(known, field))
                    if not comp.email_domain and known.email_domain:
                        comp.email_domain, comp.website, comp.domain_source = (
                            known.email_domain, known.website, known.domain_source)
                self.companies.setdefault(key, comp)

            if job and job.title:
                job.pinned = True
                if comp:
                    job.company = job.company or comp.name
                # Same posting pasted again (or re-run): keep one copy.
                dup = next((j for j in self.jobs
                            if (job.url and j.url == job.url) or j.key() == job.key()), None)
                if dup:
                    print(f"  already have: {job.title}")
                else:
                    self.jobs.append(job)
                    print(f"  pinned: {job.title}")

    def discover(self, pages: int = 2, days: int = 14, limit: int = 150) -> int:
        """Search public job listings for every role and city in the profile
        and take the results through the normal intake. Discovered jobs are
        not pinned, so the usual rules (city, language, seniority, score)
        decide what stays. Returns how many new postings were read."""
        from .discover import Discoverer
        links = Discoverer(self.cfg_dir).run(pages=pages, days=days, limit=limit)
        have = {j.url for j in self.jobs} | {j.url for j in getattr(self, "rejected", [])}
        ids = {m.group(1) for u in have if u for m in [re.search(r"/jobs/view/(?:[^/?]*-)?(\d{8,})", u)] if m}
        fresh = [l for l in links if re.search(r"(\d{8,})", l).group(1) not in ids]
        print(f"\n{len(links)} postings found, {len(fresh)} new")
        before = {id(j) for j in self.jobs}
        self.add_links(fresh)
        for j in self.jobs:
            if id(j) not in before:
                j.pinned = False
        return len(fresh)

    # ------------------------------------------------- company websites

    _ROLE_WORDS = re.compile(
        r"\b(engineer|developer|manager|lead|head|director|associate|intern|internship|"
        r"specialist|analyst|designer|scientist|architect|consultant|executive|officer|"
        r"strategist|operator|operations|growth|sales|marketing|gtm|revops|recruiter|"
        r"coordinator|administrator|founder'?s?|chief|vp|working student|werkstudent|"
        r"praktikum|trainee|representative|account|partner|owner|writer|editor)\b"
        r"|\((?:m|f|w|d|x|all genders)[/\w ]*\)", re.I)
    _JOB_PATH = re.compile(r"/(jobs?|careers?|positions?|openings?|vacanc\w*|stellen\w*|karriere|apply|o)/[^/?#]{3,}", re.I)

    @classmethod
    def is_job_page(cls, url: str) -> bool:
        """A link to one specific posting (ATS job, or /careers/<slug> on the
        company site), as opposed to the company's home page."""
        kind, _ = detect_ats(url)
        if kind:
            return True
        from urllib.parse import urlparse
        return bool(cls._JOB_PATH.search(urlparse(url).path or ""))

    _FAR_AWAY = re.compile(
        r"\b(us|usa|u\.s\.|united states|north america|americas?|new york|nyc|san francisco|sf|"
        r"boston|austin|seattle|chicago|los angeles|toronto|canada|latam|apac|asia|india|"
        r"singapore|sydney|australia|tokyo|dubai|uk|united kingdom|london|ireland|dublin|paris|"
        r"france|amsterdam|netherlands|madrid|barcelona|spain|lisbon|portugal|milan|italy|"
        r"warsaw|poland|munich|m\u00fcnchen|hamburg|cologne|k\u00f6ln|frankfurt|stuttgart|"
        r"vienna|zurich|z\u00fcrich|stockholm|copenhagen|tel aviv|east coast|west coast)\b", re.I)
    @property
    def _NEAR(self):
        from .profile import load_profile, near_regex
        if not hasattr(self, "_near_rx"):
            self._near_rx = near_regex(load_profile(self.cfg_dir))
        return self._near_rx

    @property
    def _HOME(self):
        from .profile import load_profile, anchor_regex
        if not hasattr(self, "_home_rx"):
            self._home_rx = anchor_regex(load_profile(self.cfg_dir))
        return self._home_rx

    def _site_role_ok(self, j) -> bool:
        """Cheap first cut for roles read off a careers page, before any
        description is fetched: a title in one of the goal clusters, and a
        place that is one of the user's cities, countries or remote."""
        if not self.filters.match_cluster(j.title)[0]:
            return False
        place = f"{j.location or ''} {getattr(j, 'remote', '') or ''}"
        if self._FAR_AWAY.search(j.title) and not self._HOME.search(j.title):
            return False
        if place.strip():
            if self._FAR_AWAY.search(place) and not self._HOME.search(place):
                return False
            if not self._NEAR.search(place):
                return False
        return True

    def add_company_sites(self, urls: list[str], workers: int = 10) -> None:
        """Company website links: cut each to its root domain, read the
        careers section (own pages, embedded boards, guessed ATS boards), and
        keep the open roles that fit (goal title, city / country / remote
        Europe, no German required, at most 3 years asked). The best one is
        pinned so the CV aims at it. A company with no fitting role is
        skipped. A link that is already one specific posting goes through
        add_links. Several sites are read at once."""
        from urllib.parse import urlparse
        from concurrent.futures import ThreadPoolExecutor
        from bs4 import BeautifulSoup
        from .apply_link import ApplyLinkFinder, ATS_HOSTS
        from .company_about import root_domain, clean_name
        finder = ApplyLinkFinder(self.cfg_dir, self.fetcher)
        seed_by_domain = {c.email_domain: c for c in self.fetcher.load_seed_companies().values() if c.email_domain}

        todo, job_pages = [], []
        for raw in urls:
            url = raw.strip().strip(",")
            if not url:
                continue
            if "//" not in url:
                url = "https://" + url
            if self.is_job_page(url):
                job_pages.append(url)
                continue
            host = root_domain(urlparse(url).netloc.split(":")[0].lower())
            if host and "." in host and host not in {h for h, _ in todo}:
                todo.append((host, url))
        if job_pages:
            print(f"{len(job_pages)} specific posting(s): read as job links")
            self.add_links(job_pages)

        known_urls = {j.url for j in self.jobs if j.url}

        def one(item):
            host, url = item
            log = [f"→ {url}"]
            try:
                comp = next((c for c in self.companies.values() if c.email_domain == host), None)
                if comp is None:
                    seed = seed_by_domain.get(host)
                    name = seed.name if seed else ""
                    if not name:
                        name = host.split(".")[0].replace("-", " ").title()
                        home = finder._get(f"https://{host}")
                        if home is not None:
                            soup = BeautifulSoup(home.text, "html.parser")
                            og = soup.find("meta", attrs={"property": "og:site_name"})
                            t = (og.get("content") if og else "") or ""
                            t = re.split(r"\s[|\u2013\u2014:-]\s", t)[0].strip()
                            if 2 <= len(t) <= 30 and len(t.split()) <= 3:
                                name = t
                    comp = Company(name=clean_name(name) or name, website=f"https://{host}",
                                   email_domain=host, domain_source="manual")
                    if seed:
                        for f in ("sector", "stage", "employees", "investors", "slug", "source_url"):
                            if not getattr(comp, f, None):
                                setattr(comp, f, getattr(seed, f, ""))
                log.append(f"  company: {comp.name} ({host})")

                pages = finder.careers_links(comp)
                if not any(any(h in u for h in ATS_HOSTS) for u in pages):
                    pages = finder.probe_boards(comp) + pages
                found, seen = [], set(known_urls)
                for page in pages:
                    kind, token = detect_ats(page)
                    if kind and not comp.ats_kind:
                        comp.ats_kind, comp.ats_token = kind, token
                    for j in finder.board_jobs(page, comp):
                        if not j.title or j.url in seen:
                            continue
                        if not kind and not self._ROLE_WORDS.search(j.title):
                            continue
                        seen.add(j.url)
                        j.company = comp.name
                        j.source = "site:" + (kind or "careers")
                        found.append(j)
                total = len(found)
                cand = [j for j in found if self._site_role_ok(j)]
                for j in cand:
                    if not j.description and j.url:
                        try:
                            detail, _ = self.fetcher.from_pasted_url(j.url)
                            if detail and detail.description:
                                j.description = detail.description
                                j.apply_url = j.apply_url or detail.apply_url
                                j.location = j.location or detail.location
                        except Exception:
                            pass
                fit = []
                for j in cand:
                    v = self.filters.evaluate(j)
                    if v.passed and v.cluster not in ("", "rescued"):
                        fit.append((v.score, j))
                if not fit:
                    log.append(f"  skipped: {total} open roles, none a fit" if total
                               else f"  skipped: no open roles found ({len(pages)} careers pages)")
                    return None, [], log
                fit.sort(key=lambda sj: sj[0], reverse=True)
                jobs = [j for _, j in fit]
                jobs[0].pinned = True
                for j in jobs[1:]:
                    j.sibling = True
                jobs[0].apply_url = jobs[0].apply_url or jobs[0].url
                log.append(f"  {len(jobs)} fitting role{'s' if len(jobs) > 1 else ''} of {total}; "
                           f"CV aimed at: {jobs[0].title}")
                log += [f"    also: {j.title}" for j in jobs[1:6]]
                return comp, jobs, log
            except Exception as exc:
                log.append(f"  failed: {exc}")
                return None, [], log

        kept = 0
        from concurrent.futures import as_completed
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = [pool.submit(one, t) for t in todo]
            for n, fut in enumerate(as_completed(futs), start=1):
                comp, jobs, log = fut.result()
                print("\n".join(log), flush=True)
                self._progress(f"Company websites: {n}/{len(todo)} read, {kept} with a fitting role")
                if comp is None:
                    continue
                kept += 1
                self.companies.setdefault(comp.key(), comp)
                have = {j.url for j in self.jobs if j.url}
                self.jobs.extend(j for j in jobs if j.url not in have)
        print(f"\nCompany websites: {kept} of {len(todo)} have a fitting role")

    on_progress = None   # set by the app: callable(label) that relabels the running step

    def _progress(self, label: str) -> None:
        if self.on_progress:
            self.on_progress(label)

    def enrich_company_facts(self, only_missing: bool = True) -> None:
        """Website and email format for each company, several companies at
        once. Each worker runs the About page through the proxy on its own
        IP and the direct fallbacks from the home IP (Two pools).
        Companies with a hand-typed domain are left alone."""
        import threading
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from .company_about import root_domain
        seed = self.fetcher.load_seed_companies()
        todo = []
        for comp in self.companies.values():
            if self.filters.company_blocked(comp.name):
                continue
            if comp.email_domain:
                # careers.x.com -> x.com, also for domains found by older code
                root = root_domain(comp.email_domain)
                if root != comp.email_domain:
                    print(f"  [{comp.name}] domain {comp.email_domain} -> {root}")
                    comp.email_domain, comp.website = root, f"https://{root}"
            if known := seed.get(comp.key()):
                for field in ("sector", "stage", "employees", "investors"):
                    if not getattr(comp, field):
                        setattr(comp, field, getattr(known, field))
                if not comp.email_domain and known.email_domain:
                    comp.email_domain, comp.website, comp.domain_source = (
                        known.email_domain, known.website, known.domain_source)
            if not comp.manual:
                # The company's own posting naming its website beats any lookup.
                text = " ".join(j.description for j in self.jobs if company_key(j.company) == comp.key())
                own = self.about.domain_in_text(comp, text)
                if own and own != comp.email_domain:
                    print(f"  [{comp.name}] the posting itself names {own}"
                          + (f" (replacing {comp.email_domain})" if comp.email_domain else ""))
                    comp.email_domain, comp.website = own, f"https://{own}"
                    comp.email_format, comp.format_confirmed = "", False
                    comp.domain_source, comp.candidate_domain = "posting", ""
            if only_missing and comp.email_domain and comp.email_format:
                continue
            if not only_missing:
                comp.about_tried = False
            todo.append(comp)
        if not todo:
            return

        # Clay's own record of each company, by LinkedIn page: the domain it
        # files the company under (which is what its people search keys on),
        # headcount and industry. Beats a guessed domain; never a typed one.
        try:
            from .clay_api import ClayAPI
            clay = ClayAPI(self.cfg_dir)
        except Exception:
            clay = None
        if clay and clay.available:
            have = {company_key(c.company) for c in self.contacts}
            check = list(todo) + [c for c in self.companies.values()
                                  if c not in todo and c.key() not in have and not self.filters.company_blocked(c.name)]
            for comp in check:
                if comp.manual or comp.domain_source in ("posting", "clay"):
                    continue
                facts = clay.company_facts(comp)
                if not facts:
                    continue
                d = facts.get("domain", "")
                if d and d != comp.email_domain:
                    print(f"  [{comp.name}] Clay files the company under {d}"
                          + (f" (replacing {comp.email_domain})" if comp.email_domain else ""))
                    comp.email_domain, comp.website = d, f"https://{d}"
                    comp.email_format, comp.format_confirmed = "", False
                    comp.domain_source, comp.candidate_domain, comp.about_tried = "clay", "", True
                    if comp not in todo:
                        todo.append(comp)
                elif d:
                    comp.domain_source = comp.domain_source or "clay"
                if facts.get("employees") and not comp.employees:
                    comp.employees = facts["employees"]
                if facts.get("industry") and not comp.sector:
                    comp.sector = facts["industry"]
            todo = [c for c in todo if not (c.email_domain and c.email_format)] or todo

        workers = int((self.settings.get("concurrency") or {}).get("enrich_workers", 6))
        workers = max(1, min(workers, len(todo)))
        print(f"\nLooking up website and email format for {len(todo)} companies, {workers} at a time")
        done = {"n": 0}
        lock = threading.Lock()
        total = len(todo)

        # The email format is only worth a lookup (web search, then the
        # RocketReach fallback in Chrome) for a company that has people to
        # write to. Companies without contacts are skipped, so no tab opens
        # for them on every run. Clay's real-address check stays the main way.
        with_people = {company_key(c.company) for c in self.contacts}

        def one(comp):
            if not comp.email_domain:
                self.about.enrich(comp)
            if comp.email_domain and not comp.email_format and comp.key() not in with_people:
                print(f"  [{comp.name}] no contacts yet: email format lookup skipped")
            elif comp.email_domain and not comp.email_format:
                fmt, how = self.enricher.find_email_format(comp)
                if fmt:
                    comp.email_format = fmt
                    comp.format_source = "rocketreach" if "snippet" in how or "rocketreach" in how.lower() else how
                    print(f"  [{comp.name}] email format {fmt} ({how})")
            with lock:
                done["n"] += 1
                found = sum(1 for c in todo if c.email_domain)
                self._progress(f"Company website and email format ({done['n']}/{total} done, {found} sites found)")
            return comp

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="enrich") as pool:
            futures = [pool.submit(one, c) for c in todo]
            for f in as_completed(futures):
                try:
                    f.result()
                except Exception as exc:  # noqa: BLE001
                    print(f"  ! enrichment worker failed: {exc}")

        missing = [c.name for c in todo if not c.email_domain]
        no_fmt = [c.name for c in todo if c.email_domain and not c.email_format and c.key() in with_people]
        if missing:
            print(f"\n  No website for: {', '.join(missing)}. Type the domain in the table and it continues from there.")
        if no_fmt:
            print(f"  No email format for: {', '.join(no_fmt)}. Type it (first.last, flast, first) in the table.")

    def set_company_manual(self, comp, domain: str | None = None, fmt: str | None = None,
                           linkedin: str | None = None, source: str = "manual",
                           rocketreach_url: str = "") -> None:
        """A value typed in the table. Marks the company manual (never
        overwritten) and runs only what depends on the new value."""
        if linkedin is not None:
            comp.linkedin_url = linkedin.strip()
        if domain is not None:
            from .company_about import root_domain
            d = domain.lower().replace("https://", "").replace("http://", "").strip("/ ").split("/")[0]
            d = root_domain(d[4:] if d.startswith("www.") else d)
            if d != comp.email_domain:
                comp.email_domain = d
                comp.website = f"https://{d}" if d else ""
                comp.email_format = "" if d else comp.email_format
                comp.format_confirmed = False
            comp.domain_source = "manual" if d else ""
            comp.candidate_domain = ""
        if fmt is not None:
            from .enrich import Enricher
            comp.email_format = Enricher.normalise_format(fmt)
            comp.format_confirmed = False
            comp.format_source = (source or "manual") if fmt.strip() else ""
            if rocketreach_url:
                comp.rocketreach_url = rocketreach_url
        if domain is not None or source == "manual":
            comp.manual = bool(comp.email_domain)
        comp.about_tried = True
        if comp.email_domain and not comp.email_format:
            comp.email_format, how = self.enricher.find_email_format(comp)
            if comp.email_format:
                print(f"  [{comp.name}] email format {comp.email_format} ({how})")
        # Rebuild the addresses of anyone already imported for this company.
        mine = [c for c in self.contacts if company_key(c.company) == comp.key()]
        if mine and comp.email_domain and comp.email_format:
            tpl = self._templates()
            me = self.settings["candidate"]["name"]
            jobs = [j for j in self.jobs if company_key(j.company) == comp.key()]
            role = max(jobs, key=lambda j: (j.pinned, j.score)).title if jobs else "the open role"
            for c in mine:
                c.email = self.enricher.build_email(c, comp.email_domain, comp.email_format)
                c.email_status = self.enricher.verify_email(c.email) if c.email else ""
                vals = {"first_name": c.first_name, "company": comp.name, "role": role, "your_name": me}
                if c.priority == "other" and not c.email_subject:
                    c.email_subject = self._tpl(c)["email"]["subject"].format(**vals)
                    c.email_body = self._tpl(c)["email"]["body"].format(**vals).strip()
            n_ok = sum(1 for c in mine if c.email_status == "verified")
            print(f"  {comp.name}: {len(mine)} addresses rebuilt with {comp.email_format}, {n_ok} verified by the mail server")
            # only this company's texts; the other companies are untouched
            self.write_personal_texts(only=comp.key())
        elif mine and not comp.email_format:
            for c in mine:
                c.email, c.email_status = "", ""

    def expand_companies(self) -> None:
        """Optional: every other open role at each company. Off by default
        because it needs the company id and a job-list crawl, which is the
        fragile part. Turn it on per run if you really want it."""
        seen = {j.key() for j in self.jobs}
        for comp in list(self.companies.values()):
            if self.filters.company_blocked(comp.name):
                continue
            if not comp.linkedin_company_id and comp.linkedin_url:
                slug = self.fetcher.parse_linkedin_url(comp.linkedin_url).get("company_slug")
                if slug:
                    comp.linkedin_company_id = self.fetcher.linkedin_company_id(slug) or ""
            if not (comp.ats_kind and comp.ats_token):
                kind, token = self.resolver.find_ats(comp.name)
                if kind:
                    comp.ats_kind, comp.ats_token = kind, token
            for j in self.fetcher.jobs_for_company(comp):
                if j.key() not in seen:
                    seen.add(j.key())
                    self.jobs.append(j)

    # -------------------------------------------------------------- filter

    def find_company(self, name: str):
        """Our company for any spelling: ours, the LinkedIn one, a cleaned
        one, or the website stem (acme.ai -> acme)."""
        from .company_about import clean_name
        if not name:
            return None
        k = company_key(name)
        if k in self.companies:
            return self.companies[k]
        kc = company_key(clean_name(name))
        if kc in self.companies:
            return self.companies[kc]
        for comp in self.companies.values():
            keys = {company_key(a) for a in comp.aliases} | {company_key(comp.name)}
            if comp.email_domain:
                keys.add(company_key(comp.email_domain.split(".")[0]))
            if k in keys or kc in keys:
                return comp
        return None

    def rename_companies(self) -> int:
        """Display name = the brand, not LinkedIn's display string:
        'acme, makers of Rocket' -> 'acme', 'Acme (YC F24)' -> 'Acme'.
        The old spelling becomes an alias so Clay rows still match. Jobs,
        contacts and the CV folder follow the new name."""
        from .company_about import clean_name
        import shutil
        n = 0
        for key in list(self.companies):
            comp = self.companies[key]
            new = clean_name(comp.name)
            if not new or new == comp.name:
                continue
            old = comp.name
            if old not in comp.aliases:
                comp.aliases.append(old)
            comp.name = new
            for j in self.jobs + self.rejected:
                if company_key(j.company) == key:
                    j.company = new
            for c in self.contacts:
                if company_key(c.company) == key:
                    c.company = new
            self.companies.pop(key)
            self.companies[comp.key()] = comp
            # move the CV folder along
            try:
                from .build_workbook import _cv_folder_name
                cv_dir = Path(self.settings["paths"]["cv_dir"])
                src, dst = cv_dir / _cv_folder_name(old), cv_dir / _cv_folder_name(new)
                if src.is_dir() and not dst.exists():
                    shutil.move(str(src), str(dst))
            except Exception:
                pass
            print(f"  company renamed: {old} -> {new}")
            n += 1
        return n

    def refresh_postings(self) -> int:
        """Re-read the posting page of every LinkedIn job already collected
        and update only what the fetcher reads from it: location, apply
        link, Easy Apply flag, description. Domains, formats and CVs are
        left alone. Used after a fix to the parser."""
        n = 0
        li = [j for j in self.jobs if j.job_id and "linkedin" in (j.source or "")]
        for i, j in enumerate(li, 1):
            self._progress(f"Refreshing postings ({i}/{len(li)})")
            d = self.fetcher.linkedin_job_detail(j.job_id)
            if not d.get("title"):
                print(f"  [{j.company}] posting not readable right now, kept as is")
                continue
            changed = []
            if d.get("location") and d["location"] != j.location:
                j.location = d["location"]; changed.append("location")
            if d.get("apply_url") and d["apply_url"] != j.apply_url:
                j.apply_url = d["apply_url"]; changed.append("apply link")
            if d.get("easy_apply") and not j.easy_apply:
                j.easy_apply = True; changed.append("easy apply")
            if d.get("description") and len(d["description"]) > len(j.description):
                j.description = d["description"]; changed.append("description")
            if changed:
                n += 1
                print(f"  [{j.company}] updated {', '.join(changed)}"
                      + (f": {j.location}" if "location" in changed else ""))
        return n

    def refresh_formats(self, only_overridden: bool = True) -> int:
        """Look the RocketReach format up again for companies whose format was
        changed by the old mail-server override (or has no recorded source),
        then rebuild and re-check every address of those companies."""
        n = 0
        targets = []
        for comp in self.companies.values():
            if comp.format_source == "manual" or not comp.email_domain:
                continue
            if only_overridden:
                # only the ones the old mail-server override touched, or with no source
                if comp.format_source == "rocketreach" and not comp.format_confirmed:
                    continue
                if comp.format_source and comp.format_source != "rocketreach" and not comp.format_confirmed:
                    continue
            targets.append(comp)
        for i, comp in enumerate(targets, 1):
            self._progress(f"Email formats from RocketReach ({i}/{len(targets)})")
            old = comp.email_format
            fmt, how = self.enricher.find_email_format(comp)
            if not fmt:
                if old and not only_overridden:
                    # a format RocketReach does not confirm is a guess: blank it
                    # and the addresses with it, the sheet cell is there to type one
                    comp.email_format = ""
                    comp.format_source = ""
                    for c in self.contacts:
                        if company_key(c.company) == comp.key():
                            c.email, c.email_status = "", ""
                    n += 1
                    print(f"  [{comp.name}] RocketReach gave nothing; {old} was a guess, format and addresses blanked")
                else:
                    print(f"  [{comp.name}] RocketReach gave nothing; format left as {old or 'blank'}")
                continue
            comp.email_format = fmt
            comp.format_source = "rocketreach" if "snippet" in how or "rocketreach" in how.lower() else how
            comp.format_confirmed = False
            changed = fmt != old
            print(f"  [{comp.name}] RocketReach format {fmt}" + (f" (was {old})" if changed else " (unchanged)"))
            for c in self.contacts:
                if company_key(c.company) != comp.key():
                    continue
                c.email = self.enricher.build_email(c, comp.email_domain, fmt)
                c.email_status = self.enricher.verify_email(c.email) if c.email else ""
            n += 1 if changed else 0
        return n

    def find_apply_links(self, only_missing: bool = True) -> int:
        """The real application link for each job, from the company site."""
        from .apply_link import ApplyLinkFinder
        finder = ApplyLinkFinder(self.cfg_dir, self.fetcher)
        # A job already searched once is not searched again on every run:
        # "Look up again" (only_missing=False) is the way to retry them.
        todo = [j for j in self.jobs if not only_missing
                or (not j.apply_url and not getattr(j, "apply_tried", False))]
        n = 0
        for i, j in enumerate(todo, 1):
            j.apply_tried = True
            comp = self.companies.get(company_key(j.company))
            if not comp or not comp.email_domain:
                continue
            self._progress(f"Application links ({i}/{len(todo)})")
            url, note = finder.find(j, comp)
            if url:
                j.apply_url = url
                n += 1
                print(f"  [{j.company}] application link: {url[:90]} ({note})")
            else:
                print(f"  [{j.company}] no application link: {note}")
        return n

    def filter_jobs(self) -> None:
        kept, dropped = [], []
        for j in self.filters.apply_all(self.jobs):
            (kept if j.passed else dropped).append(j)
        kept.sort(key=lambda j: (-j.score, j.company.lower()))
        self.jobs, self.rejected = kept, dropped
        print(f"\n{len(kept)} roles passed, {len(dropped)} filtered out")

        # Companies with nothing left are dropped from the contact stage.
        live = {company_key(j.company) for j in kept}
        self.companies = {k: v for k, v in self.companies.items() if k in live}

    # ------------------------------------------------------------ contacts

    on_step = None   # set by the app: a callable(label) that updates the checklist

    def _step(self, label: str) -> None:
        if self.on_step:
            self.on_step(label)

    def load_contacts(self, csv_path: str | Path, replace: bool = False) -> None:
        """Import a Clay CSV export (or a folder of them)."""
        self._step("Reading the Clay export")
        p = Path(csv_path)
        raw = self.loader.load_dir(p) if p.is_dir() else self.loader.load_csv(p)
        self.import_contacts(raw, replace=replace, origin="CSV")

    def import_contacts(self, raw: list, replace: bool = False, origin: str = "import") -> None:
        """Common path for CSV rows and API results: map the company
        spelling onto ours, rank, build addresses, write texts. Additive by
        default so several imports can land over time."""
        total_in = len(raw)
        raw = [c for c in raw if not self.filters.company_blocked(c.company)]
        for c in raw:                       # map Clay's spelling onto ours
            comp = self.find_company(c.company)
            if comp:
                c.company = comp.name
        unknown = [c for c in raw if company_key(c.company) not in self.companies]
        raw = [c for c in raw if company_key(c.company) in self.companies]

        if replace:
            kept_existing = []
        else:
            # A person already held keeps everything already done for them
            # (address, mail-server answer, written texts): only genuinely new
            # people are added. Re-pulling a company never re-pays for texts.
            def ident(c):
                return ((c.linkedin_url or "").rstrip("/").lower()
                        or f"{company_key(c.company)}|{c.first_name} {c.last_name}".lower())
            have = {ident(c) for c in self.contacts} | {c.key() for c in self.contacts}
            raw = [c for c in raw if ident(c) not in have and c.key() not in have]
            kept_existing = list(self.contacts)

        pool = kept_existing + raw
        self._step("Ranking the contacts")
        self.contacts = self.loader.select_all(pool, self.companies, self.jobs)
        self._step("Building and checking the addresses")
        self.fill_addresses_and_templates()
        self._step("Writing the personalised texts")
        self.write_personal_texts()

        print(f"{total_in} rows from {origin}, {len(self.contacts)} contacts selected")
        if unknown:
            names = sorted({c.company for c in unknown})
            print(f"  {len(unknown)} rows ignored, company not in this run: "
                  f"{', '.join(names[:6])}{' …' if len(names) > 6 else ''}")

    def find_people(self, only_missing: bool = True, company: str | None = None,
                    replace: bool = False, local: bool = False) -> int:
        """Ask Clay's API for the people at each company that has none yet
        (or one named company). Needs CLAY_API_KEY in .env."""
        from .clay_api import ClayAPI
        clay = ClayAPI(self.cfg_dir)
        if not clay.available:
            print("  CLAY_API_KEY not set in .env: drop a Clay CSV instead")
            return 0
        have = {company_key(c.company) for c in self.contacts}
        targets = []
        for comp in self.companies.values():
            if company and comp.key() != company_key(company):
                continue
            if only_missing and comp.key() in have and not company:
                continue
            if not (comp.email_domain or comp.linkedin_url):
                print(f"  [{comp.name}] no website or LinkedIn page yet, skipped")
                continue
            targets.append(comp)
        if not targets:
            return 0
        found: list = []
        for i, comp in enumerate(targets, 1):
            self._progress(f"Finding people through Clay ({i}/{len(targets)})")
            people, note = (clay.search_people_local(comp) if local else clay.search_people(comp))
            print(f"  [{comp.name}] {note}")
            if "refused" in note:
                break
            if replace or company:
                # Exactness over volume: anyone held for this company whom
                # Clay does not list at the company's own LinkedIn page goes
                # (a namesake company, an old wrong domain). People still
                # listed keep their texts and statuses.
                ok = {(p.linkedin_url or "").rstrip("/").lower() for p in people}
                ok |= {f"{p.first_name} {p.last_name}".lower() for p in people}
                before = len(self.contacts)
                dropped = [c for c in self.contacts if company_key(c.company) == comp.key()
                           and (c.linkedin_url or "").rstrip("/").lower() not in ok
                           and f"{c.first_name} {c.last_name}".lower() not in ok]
                if dropped and ("Clay" in note) and (people or comp.linkedin_url):
                    gone = {id(c) for c in dropped}
                    self.contacts = [c for c in self.contacts if id(c) not in gone]
                    print(f"  [{comp.name}] removed {before - len(self.contacts)} contacts not at its LinkedIn page: "
                          + ", ".join(f"{c.first_name} {c.last_name}" for c in dropped[:8]))
            found.extend(people)
        if found:
            self.import_contacts(found, origin="Clay API")
        return len(found)

    # ------------------------------------------------ addresses + templates

    def _templates(self) -> dict:
        import yaml as _y
        return load_config(self.cfg_dir, "templates")

    def _tpl(self, c) -> dict:
        """The templates in the language this contact is written to: the
        local language of their country when the user speaks it and a
        translation exists in the profile, otherwise the default."""
        from .profile import load_profile, outreach_language
        tpl = self._templates()
        lang = outreach_language(load_profile(self.cfg_dir), location=getattr(c, "location", "") or "")
        t = (tpl.get("translations") or {}).get(lang)
        if not t:
            return tpl
        return {"email": {"subject": t.get("email_subject") or tpl["email"]["subject"],
                          "body": t.get("email_template") or tpl["email"]["body"]},
                "linkedin_note": t.get("linkedin_note") or tpl.get("linkedin_note", ""),
                "labels": tpl.get("labels", {})}

    def fill_addresses_and_templates(self, verify: bool = True) -> None:
        """Right after a Clay import: build every contact's address from the
        company format, check it with the mail server, and give everyone
        outside the top group the template texts."""
        tpl = self._templates()
        me = self.settings["candidate"]["name"]
        by_company: dict[str, list] = {}
        for c in self.contacts:
            by_company.setdefault(company_key(c.company), []).append(c)

        for key, group in by_company.items():
            comp = self.companies.get(key)
            if not comp:
                continue
            jobs = [j for j in self.jobs if company_key(j.company) == key]
            role = max(jobs, key=lambda j: (j.pinned, j.score)).title if jobs else "the open role"

            tried = getattr(self, "_format_tried", None)
            if tried is None:
                tried = self._format_tried = set()
            if comp.email_domain and not comp.email_format and (comp.key(), comp.email_domain) not in tried:
                # one lookup per company and domain while the app runs; a
                # blank format is typed in the sheet, not searched again on
                # every pass
                tried.add((comp.key(), comp.email_domain))
                comp.email_format, how = self.enricher.find_email_format(comp, group)
                if comp.email_format:
                    comp.format_source = "rocketreach" if "snippet" in how or "rocketreach" in how.lower() else how
                    print(f"  {comp.name}: email format {comp.email_format} ({how})")

            # The format is RocketReach's (or typed by hand). The mail server
            # only reports on each address; it never changes the format.
            for c in group:
                if comp.email_format and comp.email_domain and not c.email:
                    c.email = self.enricher.build_email(c, comp.email_domain, comp.email_format)
                    c.email_status = "guessed" if c.email else ""
                if verify and c.email and c.email_status == "guessed":
                    c.email_status = self.enricher.verify_email(c.email)

                vals = {"first_name": c.first_name, "company": comp.name, "role": role, "your_name": me}
                if c.priority == "other" and not c.email_subject:
                    c.email_subject = self._tpl(c)["email"]["subject"].format(**vals)
                    c.email_body = self._tpl(c)["email"]["body"].format(**vals).strip()
                if not c.linkedin_note:
                    note = self._tpl(c)["linkedin_note"].format(**vals)
                    c.linkedin_note = note if len(note) <= 200 else note[:197].rstrip() + "..."

            # Two profiles, one person: keep the higher-ranked, drop the rest.
            seen: dict[str, object] = {}
            for c in sorted(group, key=lambda c: -c.tier):
                if c.email and c.email in seen:
                    c.selected = False
                    print(f"    dropped duplicate address {c.email} ({c.full_name})")
                elif c.email:
                    seen[c.email] = c
            group[:] = [c for c in group if c.selected]
            self.contacts = [c for c in self.contacts if c.selected]

            n_ok = sum(1 for c in group if c.email)
            n_ver = sum(1 for c in group if c.email_status == "verified")
            print(f"  {comp.name}: {len(group)} contacts, {n_ok} addresses built, {n_ver} verified, "
                  f"{sum(1 for c in group if c.priority == 'top')} marked top")

    # ------------------------------------------------- personalised texts

    def write_personal_texts(self, only: str = "") -> int:
        """Write subject, body and LinkedIn note for every top contact that
        has none yet, through the API. Without a key the top contacts fall
        back to the template so the chain never stalls."""
        from .writer import Writer
        writer = Writer(self.cfg_dir)
        todo = [c for c in self.contacts if c.priority == "top" and c.email and not c.email_body
                and (not only or company_key(c.company) == only)]
        if not todo:
            return 0
        if not writer.available:
            tpl = self._templates()
            me = self.settings["candidate"]["name"]
            for c in todo:
                comp = self.companies.get(company_key(c.company))
                jobs = [j for j in self.jobs if company_key(j.company) == company_key(c.company)]
                role = max(jobs, key=lambda j: (j.pinned, j.score)).title if jobs else "the open role"
                vals = {"first_name": c.first_name, "company": comp.name if comp else c.company,
                        "role": role, "your_name": me}
                c.email_subject = self._tpl(c)["email"]["subject"].format(**vals)
                c.email_body = self._tpl(c)["email"]["body"].format(**vals).strip()
                c.text_source = "template"
            print(f"  No ANTHROPIC_API_KEY: {len(todo)} top contacts got the template for now. "
                  f"Ask Claude to \"write my outreach\" and it replaces them with personal texts.")
            return 0
        done = 0
        print(f"  {len(todo)} texts to write")
        for n_i, c in enumerate(todo, 1):
            self._progress(f"Writing the personalised texts ({n_i}/{len(todo)})")
            comp = self.companies.get(company_key(c.company))
            jobs = [j for j in self.jobs if company_key(j.company) == company_key(c.company)]
            if not comp or not jobs:
                continue
            job = max(jobs, key=lambda j: (j.pinned, j.score))
            variant, _ = CVBuilder.choose_variant(jobs)
            try:
                out = writer.write(c, comp, job, variant)
            except Exception as exc:  # noqa: BLE001
                print(f"  writer failed for {c.full_name}: {exc}")
                continue
            if out.get("body"):
                c.email_subject = out.get("subject") or f"{job.title} at {comp.name}"
                c.email_body = out["body"].strip()
                if out.get("linkedin_note"):
                    c.linkedin_note = out["linkedin_note"]
                c.text_source = "api"
                done += 1
        print(f"  {done} personalised texts written ({writer.model})")
        return done

    # ------------------------------------------- texts written by Claude
    # Without an API key the app cannot write personal texts on its own.
    # Claude, connected through the MCP server, can: it asks for the queue
    # (same system prompt and per-contact request the API would get),
    # writes the texts in the conversation and hands them back.

    def _waiting(self) -> list:
        return [c for c in self.contacts if c.priority == "top" and c.email
                and (not c.email_body or c.text_source == "template")
                and c.status in ("", "READY")]

    def texts_waiting(self) -> int:
        return len(self._waiting())

    def writing_queue(self, limit: int = 5) -> dict:
        from .writer import Writer
        todo = self._waiting()
        if not todo:
            return {"waiting": 0, "items": []}
        writer = Writer(self.cfg_dir)
        items = []
        for c in todo:
            comp = self.companies.get(company_key(c.company))
            jobs = [j for j in self.jobs if company_key(j.company) == company_key(c.company)]
            if not comp or not jobs:
                continue
            job = max(jobs, key=lambda j: (j.pinned, j.score))
            variant, _ = CVBuilder.choose_variant(jobs)
            items.append({"id": c.key(), "to": c.full_name, "company": comp.name, "role": job.title,
                          "request": writer.build_request(c, comp, job, variant)})
            if len(items) >= limit:
                break
        return {"waiting": len(todo), "instructions": writer.system,
                "answer_format": "for each item: {id, subject, body, linkedin_note}; linkedin_note at most 200 characters",
                "items": items}

    def save_texts(self, items: list) -> dict:
        from .writer import _no_dashes
        by_key = {c.key(): c for c in self.contacts}
        saved, unknown = [], []
        for it in items or []:
            c = by_key.get(str(it.get("id", "")))
            body = _no_dashes(str(it.get("body") or "")).strip()
            if not c or not body:
                unknown.append(it.get("id"))
                continue
            c.email_body = body
            if it.get("subject"):
                c.email_subject = _no_dashes(str(it["subject"])).strip()
            note = _no_dashes(str(it.get("linkedin_note") or "")).strip()
            if note:
                if len(note) > 200:
                    cut = note[:200]
                    note = cut[:cut.rfind(" ")].rstrip(",;:") + "."
                c.linkedin_note = note
            c.text_source = "claude"
            saved.append(c.key())
        return {"saved": len(saved), "not_found_or_empty": unknown}

    # ------------------------------------------------------ pending tracking

    def contact_coverage(self) -> dict:
        """Which companies still need people pulled from Clay."""
        have: dict[str, int] = {}
        for c in self.contacts:
            have[company_key(c.company)] = have.get(company_key(c.company), 0) + 1

        pending, done = [], []
        for key, comp in sorted(self.companies.items(), key=lambda kv: kv[1].name.lower()):
            row = {
                "name": comp.name,
                "domain": comp.email_domain,
                "format": comp.email_format,
                "linkedin": comp.linkedin_url,
                "source": "manual" if comp.manual else (comp.domain_source or ""),
                "candidate": "" if comp.email_domain else comp.candidate_domain,
                "roles": sum(1 for j in self.jobs if company_key(j.company) == key),
                "contacts": have.get(key, 0),
            }
            (done if row["contacts"] else pending).append(row)
        return {"pending": pending, "done": done}

    def enrich_contacts(self, resolve_linkedin: bool = True,
                        build_emails: bool = True, verify: bool = True) -> None:
        print(f"Enriching {len(self.contacts)} contacts")
        for comp in self.companies.values():
            comp.format_tried = False
        for c in self.contacts:
            comp = self.companies.get(company_key(c.company))

            if resolve_linkedin and not c.linkedin_url:
                c.linkedin_url = self.enricher.find_linkedin_profile(c)

            if build_emails and c.gets_email and not c.email and comp:
                if not comp.email_format and comp.email_domain and not getattr(comp, "format_tried", False):
                    comp.format_tried = True
                    same = [x for x in self.contacts if company_key(x.company) == company_key(c.company)]
                    comp.email_format, how = self.enricher.find_email_format(comp, same)
                    if comp.email_format:
                        print(f"  {comp.name}: email format {comp.email_format} ({how})")
                if comp.email_format:
                    c.email = self.enricher.build_email(c, comp.email_domain, comp.email_format)
                    c.email_status = "guessed"
                    print(f"    {c.full_name}: {c.email}")

            if verify and c.email and c.email_status != "verified":
                c.email_status = self.enricher.verify_email(c.email)
                print(f"    {c.email}: {c.email_status}")

        if verify and build_emails:
            print("Email formats from Clay for the companies whose guessed addresses fail")
            n = self.learn_formats_from_clay()
            print(f"  {n} formats learned from real Clay emails")


    # ------------------------------------------- email format from Clay

    EXTRA_FORMATS = ("{first}_{last}", "{first}-{last}", "{last}{first}", "{f}{l}",
                     "{f}_{last}", "{last}_{first}", "{last}{f}", "{f}.{l}")

    @classmethod
    def format_of(cls, email: str, first: str, last: str) -> str:
        """The pattern a real address follows: jan.boehm@x + Jan Böhm -> {first}.{last}."""
        local = (email or "").split("@", 1)[0].lower()
        if not local:
            return ""
        de = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "ae", "Ö": "oe", "Ü": "ue"}
        def variants(name: str) -> list[str]:
            name = (name or "").strip()
            out = []
            for n in (name, "".join(de.get(ch, ch) for ch in name)):
                for part in (n, re.split(r"[\s-]+", n)[0], re.split(r"[\s-]+", n)[-1]):
                    v = Enricher._clean_name(part)
                    if v and v not in out:
                        out.append(v)
            return out
        fmts = list(Enricher._candidates("a", "b")) + list(cls.EXTRA_FORMATS)
        for f in variants(first):
            for l in variants(last):
                for fmt in fmts:
                    if fmt.format(first=f, last=l, f=f[:1], l=l[:1]) == local:
                        return fmt
        return ""

    def _needs_clay_format(self, comp, group: list) -> bool:
        """A company whose addresses are guesses that the mail server turns
        down: no confirmed format, and none verified or most invalid."""
        if getattr(comp, "format_source", "") == "clay" and comp.format_confirmed:
            return False
        if not comp.email_domain:
            return False
        with_mail = [c for c in group if c.email]
        if not comp.email_format or not with_mail:
            return True
        ver = sum(1 for c in with_mail if c.email_status == "verified")
        bad = sum(1 for c in with_mail if c.email_status == "invalid")
        return ver == 0 or bad * 2 >= len(with_mail)

    def learn_formats_from_clay(self, company: str | None = None, force: bool = False,
                                skip: list | None = None) -> int:
        """For every company whose guessed addresses fail: ask Clay for the
        real work email of one contact, read the pattern from it, store it as
        the company's confirmed format and rebuild everyone else's address.
        Nothing is guessed: no Clay email, no format change."""
        from .clay_api import ClayAPI
        clay = ClayAPI(self.cfg_dir)
        if not clay.available or not clay.email_function_id():
            print("  Clay email finder not set up: put the function id in config/settings.yaml "
                  "(clay.email_function_id). Nothing changed.")
            return 0
        cfg_skip = list(((self.settings.get("clay") or {}).get("email_check_skip")) or [])
        skip = list(skip or []) + cfg_skip
        if not company:
            force = False   # across all companies only the failing ones are checked
        by_company: dict[str, list] = {}
        for c in self.contacts:
            by_company.setdefault(company_key(c.company), []).append(c)
        learned = 0
        for key, group in sorted(by_company.items()):
            comp = self.companies.get(key)
            if not comp:
                continue
            if company and key != company_key(company):
                continue
            if skip and key in {company_key(x) for x in skip} and not company:
                continue
            if any((c.status or "").upper() in ("SENT", "DRAFTED", "BOUNCED") for c in group) and not company:
                continue
            # already learned from a real email: only redone when named
            if not company and getattr(comp, "format_source", "") == "clay" and comp.format_confirmed:
                continue
            if not force and not self._needs_clay_format(comp, group):
                continue
            people = [c for c in sorted(group, key=lambda c: -c.tier) if c.first_name and c.last_name]
            got_fmt, got_email, who = "", "", None
            real: dict[int, str] = {}   # addresses Clay found, kept as they are
            for c in people[:3]:
                email, note = clay.find_work_email(c, comp)
                print(f"  [{comp.name}] Clay email for {c.full_name}: {email or '-'} ({note})")
                if not email:
                    if "not set" in note or "empty" in note or "refused" in note:
                        return learned
                    continue
                fmt = self.format_of(email, c.first_name, c.last_name)
                if fmt:
                    got_fmt, got_email, who = fmt, email, c
                    break
                # a real address that fits no pattern: keep it for that person only
                c.email, c.email_status = email, "verified"
                real[id(c)] = email
            if not got_fmt:
                print(f"  [{comp.name}] no pattern learned; addresses left as they were")
                continue
            dom = got_email.split("@", 1)[1]
            if dom != comp.email_domain:
                print(f"  [{comp.name}] mail domain is {dom}, not {comp.email_domain}")
                comp.email_domain = dom
            comp.email_format = got_fmt
            comp.format_confirmed = True
            comp.format_source = "clay"
            comp.manual = True
            n_ver = 0
            for c in group:
                if c is who or id(c) in real:
                    c.email, c.email_status = (got_email if c is who else real[id(c)]), "verified"
                    n_ver += 1
                    continue
                c.email = self.enricher.build_email(c, comp.email_domain, comp.email_format)
                if c.email:
                    st = self.enricher.verify_email(c.email)
                    c.email_status = "verified" if st == "verified" else "format confirmed (Clay)"
                    n_ver += st == "verified"
            learned += 1
            print(f"  [{comp.name}] format {got_fmt} learned from {got_email}; "
                  f"{len(group)} addresses rebuilt, {n_ver} verified by the mail server")
        return learned

    # ----------------------------------------------------------- clay handoff

    def write_clay_brief(self, resolve: bool = True) -> dict:
        return ClayBrief(self.cfg_dir).write(
            self.companies, out_dir=self.paths["output_dir"], resolve=resolve)

    # ----------------------------------------------------------------- cvs

    def build_cvs(self) -> dict[str, dict]:
        """One CV per company with at least one kept role. Re-rendered on
        every call, so edits to cv_blocks.yaml show up on the next run."""
        builder = CVBuilder(self.cfg_dir)
        by_company: dict[str, list] = {}
        for j in self.jobs:
            by_company.setdefault(company_key(j.company), []).append(j)
        results = {}
        for key, jobs in by_company.items():
            comp = self.companies.get(key)
            name = comp.name if comp else jobs[0].company
            if self.filters.company_blocked(name):
                continue
            try:
                r = builder.render(name, jobs)
            except Exception as exc:
                print(f"  ! CV for {name} failed: {exc}")
                continue
            results[key] = r
            hint = f", scaled {r['scale']}" if r["scale"] < 1 else ""
            print(f"  CV {name}: {r['variant']} variant, aimed at '{r['primary_role']}'"
                  f"{', leads with ' + ', '.join(r['matched_skills'][:4]) if r['matched_skills'] else ''}{hint}")
        return results

    # -------------------------------------------------------------- output

    def save_state(self) -> Path:
        state = {
            "companies": {k: v.to_dict() for k, v in self.companies.items()},
            "jobs": [j.to_dict() for j in self.jobs],
            "rejected": [j.to_dict() for j in self.rejected],
            "contacts": [c.to_dict() for c in self.contacts],
        }
        p = self.cache / "state.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, indent=2, ensure_ascii=False))
        return p

    def load_state(self) -> bool:
        p = self.cache / "state.json"
        if not p.exists():
            return False
        s = json.loads(p.read_text())
        self.companies = {k: Company(**v) for k, v in s["companies"].items()}
        self.jobs = []
        seen = set()
        for j in s["jobs"]:
            k = j.get("url") or (j.get("company"), j.get("title"))
            if k in seen:
                continue
            seen.add(k)
            self.jobs.append(Job(**j))
        self.rejected = [Job(**j) for j in s.get("rejected", [])]
        self.contacts = [Contact(**c) for c in s.get("contacts", [])]
        return True

    def write_workbook(self, out_path: str | Path | None = None, build: bool = True) -> Path:
        if self.jobs and build:
            self.build_cvs()
        out = self._write_workbook_file(out_path)
        self._sync_sheet_async()
        return out

    def _sync_sheet_async(self) -> None:
        """Push to the Google Sheet without blocking the stage. A slow or
        failing Google endpoint must never freeze the app.
        A file named .sheet_paused in the app folder holds every push back."""
        import threading, copy
        if (Path(__file__).resolve().parent.parent / ".sheet_paused").exists():
            print("  sheet sync paused (.sheet_paused): the sheet was not touched")
            return
        jobs, contacts = list(self.jobs), list(self.contacts)
        companies = dict(self.companies)
        cv_dir = self.paths["cv_dir"]
        pattern = self.settings["candidate"]["cv_filename_pattern"]
        def work():
            try:
                print("  " + sheet_sync.push(jobs, contacts, companies, cv_dir, pattern))
            except Exception as exc:
                print(f"  sheet sync failed: {exc}")
        threading.Thread(target=work, daemon=True).start()

    def _write_workbook_file(self, out_path: str | Path | None = None) -> Path:
        return build(
            jobs=self.jobs,
            contacts=self.contacts,
            companies=self.companies,
            rejected=self.rejected,
            out_path=out_path or self.paths["workbook"],
            cv_dir=self.paths["cv_dir"],
            cv_pattern=self.settings["candidate"]["cv_filename_pattern"],
        )
