"""People at a company through Clay's public API.

Replaces the manual Clay step: the app asks Clay for the people whose
current title matches the Clay title list, at the company's domain, and
feeds them into the same ranking, addresses and texts as a CSV drop.

Endpoints (developers.clay.com):
  POST /public/v0/search/query-mode           {"query": "..."} -> {"search_id"}
  POST /public/v0/search/query-mode/{id}/run  {"limit": n}     -> {"data": [...], "has_more"}
Header clay-api-key. CLAY_API_KEY lives in .env.

The query language is Clay's own ("select from people where
experiences.any(is_current = true and job_title is_similar_to (...)
and company.domain = "x")"). The exact name of the company filter is
probed once (domain, website, linkedin url, name) and remembered in the
cache, so a renamed field never breaks the run silently.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import requests
import yaml
from .profile import load_config

from .http import load_env
from .models import Company, Contact

BASE = "https://api.clay.com/public/v0/search/query-mode"

# Candidate ways to say "at this company", tried in order until one is accepted.
# Clay's reference: current employer by exact identifier (LinkedIn page URL
# or domain) is `clay.filter_to_companies((...))` at the top level, never a
# field inside experiences.any(). The LinkedIn page is the surest identity:
# the mail domain (RocketReach) and Clay's website domain can differ.
COMPANY_FILTERS = [
    ('clay.filter_to_companies(("{linkedin}"))', "linkedin"),
    ('clay.filter_to_companies(("{domain}"))', "domain"),
    ('company.domain = "{domain}"', "domain"),
]


ROOT = "https://api.clay.com/public/v0"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
FREE_MAIL = ("gmail.", "googlemail.", "yahoo.", "hotmail.", "outlook.", "icloud.", "gmx.", "web.de", "proton")


class ClayAPI:
    def __init__(self, config_dir: str | Path = "config"):
        load_env()
        self.key = os.environ.get("CLAY_API_KEY", "").strip()
        self._cfg_dir = Path(config_dir)
        self.settings = load_config(Path(config_dir), "settings")
        contacts = load_config(Path(config_dir), "contacts")
        self.titles: list[str] = list(contacts.get("clay_search_titles") or [])
        c = self.settings.get("clay") or {}
        self.limit = int(c.get("results_per_company", 50))
        self.timeout = int(c.get("timeout", 60))
        cache = Path(self.settings["paths"].get("cache_dir", ".cache"))
        self.memo_path = cache / "clay_api.json"
        try:
            self.memo = json.loads(self.memo_path.read_text())
        except Exception:
            self.memo = {}

    @property
    def available(self) -> bool:
        return bool(self.key)

    # ------------------------------------------------------------ http

    def _post(self, url: str, body: dict) -> tuple[int, dict]:
        r = requests.post(url, json=body, timeout=self.timeout,
                          headers={"clay-api-key": self.key, "Content-Type": "application/json"})
        try:
            data = r.json()
        except ValueError:
            data = {"message": r.text[:200]}
        return r.status_code, data

    def _remember(self) -> None:
        try:
            self.memo_path.parent.mkdir(parents=True, exist_ok=True)
            self.memo_path.write_text(json.dumps(self.memo, indent=1))
        except Exception:
            pass

    def reference(self) -> str:
        """Clay's query reference, saved next to the cache for reading."""
        r = requests.get(f"{BASE}/reference", timeout=self.timeout,
                         headers={"clay-api-key": self.key})
        out = self.memo_path.parent / "clay_query_reference.txt"
        out.write_text(r.text, encoding="utf-8")
        return str(out)

    # ----------------------------------------------------------- query

    def _titles_clause(self) -> str:
        quoted = ", ".join('"' + t.replace('"', "") + '"' for t in self.titles)
        return f"job_title is_similar_to ({quoted})"

    @staticmethod
    def _li(url: str) -> str:
        """LinkedIn company URL the way Clay stores it: https://www.linkedin.com/company/<slug>."""
        m = re.search(r"linkedin\.com/company/([\w%.\-]+)", url or "", re.I)
        return f"https://www.linkedin.com/company/{m.group(1)}" if m else (url or "").rstrip("/")

    def _query(self, comp: Company, company_filter: str, domain: str = "", where: str = "") -> str:
        f = company_filter.format(domain=domain or comp.email_domain, linkedin=self._li(comp.linkedin_url) + "/",
                                  name=comp.name.replace('"', ""))
        loc = f" and {where}" if where else ""
        if company_filter.startswith("clay."):
            return (f"select from people where {f}{loc} and experiences.any(is_current = true and "
                    f"{self._titles_clause()})")
        return (f"select from people where experiences.any(is_current = true and "
                f"{self._titles_clause()} and {f})")

    def _create(self, query: str) -> tuple[int, dict]:
        return self._post(BASE, {"query": query})

    # --------------------------------------------------------- company

    COMPANY_LOOKUPS = [
        'select from companies where clay.include_company_identifiers(("{linkedin}/"))',
        'select from companies where clay.include_company_identifiers(("{domain}"))',
        'select from companies where domain = "{domain}"',
    ]

    def company_facts(self, comp: Company) -> dict:
        """Clay's record of the company: domain, size, industry. Looked up
        by LinkedIn URL (exact), then by domain or name. One result each."""
        if not self.key:
            return {}
        li = self._li(comp.linkedin_url)
        li_plain = li
        order = list(self.COMPANY_LOOKUPS)
        if self.memo.get("company_lookup"):
            order.sort(key=lambda q: 0 if q == self.memo["company_lookup"] else 1)
        for tmpl in order:
            if "{linkedin}" in tmpl and not li:
                continue
            if "{domain}" in tmpl and not comp.email_domain:
                continue
            q = tmpl.format(linkedin=li_plain, domain=comp.email_domain, name=comp.name.replace('"', ""))
            status, data = self._create(q)
            if status != 200 or not data.get("search_id"):
                continue
            status, page = self._post(f"{BASE}/{data['search_id']}/run", {"limit": 3})
            rows = (page.get("data") or []) if status == 200 else []
            if not rows:
                continue
            if self.memo.get("company_lookup") != tmpl:
                self.memo["company_lookup"] = tmpl
                self._remember()
            row = rows[0]
            if "{name}" in tmpl and li:
                # name lookups can return a namesake: insist on the LinkedIn match
                got = str(row.get("linkedin_url") or row.get("linkedin") or "").rstrip("/").lower()
                if got and got.replace("www.", "") != li_plain.replace("https://", "").lower() and li_plain.lower() not in got:
                    continue
            domain = str(row.get("domain") or row.get("website") or row.get("primary_domain") or "").lower()
            domain = domain.replace("https://", "").replace("http://", "").split("/")[0]
            if domain.startswith("www."):
                domain = domain[4:]
            out = {"domain": domain, "name": row.get("name") or "",
                   "employees": str(row.get("estimated_employee_count") or row.get("employee_count") or ""),
                   "industry": row.get("industry") or "",
                   "linkedin_url": row.get("linkedin_url") or ""}
            self.last_company_row = row
            return {k: v for k, v in out.items() if v}
        return {}

    @property
    def LOCAL_STEPS(self):
        """Clay filters for "people near the user": each city, then each country."""
        from .profile import load_profile, city_names, countries
        prof = load_profile(self._cfg_dir)
        return ([(f'location_city = "{c}"', f"in {c}") for c in city_names(prof)]
                + [(f'location_country = "{k}"', f"in {k}") for k in countries(prof)])

    def search_people_local(self, comp: Company, minimum: int = 4) -> tuple[list[Contact], str]:
        """For large companies: people at the company's LinkedIn page who live
        in the user's cities; if fewer than `minimum`, those in their countries. Never worldwide."""
        if not (self.key and comp.linkedin_url):
            return [], "local search needs the company's LinkedIn page"
        self._current = comp
        tmpl = COMPANY_FILTERS[0][0]
        best, note = [], ""
        for where, label in self.LOCAL_STEPS:
            status, data = self._create(self._query(comp, tmpl, where=where))
            if status != 200 or not data.get("search_id"):
                print(f"    Clay {label} refused: {status} {str(data.get('message', ''))[:120]}")
                continue
            people, note = self._run_people(data["search_id"])
            print(f"    Clay {label}: {len(people)} people")
            if len(people) >= minimum:
                return people, note + f" ({label})"
            if len(people) > len(best):
                best, note = people, note + f" ({label})"
        return best, note or "0 people in your cities or countries"

    def search_people(self, comp: Company) -> tuple[list[Contact], str]:
        """People at this company with a matching current title.
        Returns (contacts, note)."""
        if not self.key:
            return [], "CLAY_API_KEY not set in .env"
        if not (comp.email_domain or comp.linkedin_url or comp.name):
            return [], "nothing to search with"

        order = list(COMPANY_FILTERS)
        if comp.linkedin_url:
            # The company's own LinkedIn page is its identity. A domain
            # search can land on a namesake (salescaptain.com vs the
            # SalesCaptain on the posting), so it is used only for
            # companies with no LinkedIn page.
            order = [cf for cf in order if cf[1] == "linkedin"]

        search_id, used = "", ""
        last_msg = ""
        self._current = comp
        people, note = [], ""
        for tmpl, needs in order:
            if needs == "domain" and not comp.email_domain:
                continue
            if needs == "linkedin" and not comp.linkedin_url:
                continue
            status, data = self._create(self._query(comp, tmpl))
            if status == 200 and data.get("search_id"):
                search_id, used = data["search_id"], tmpl
                people, note = self._run_people(search_id)
                print(f"    Clay by {needs}: {len(people)} people")
                if people:
                    if self.memo.get("company_filter") != tmpl:
                        self.memo["company_filter"] = tmpl
                        self._remember()
                    return people, note + f" (by {needs})"
                continue
            last_msg = f"{status} {data.get('message', '')}"[:160]
            print(f"    Clay filter by {needs} refused: {last_msg}")
            if status in (401, 402, 403, 429):
                return [], f"Clay refused: {last_msg}"
        if not search_id:
            return [], f"Clay did not accept any company filter ({last_msg})"

        if not people and comp.linkedin_url:
            return [], "0 people from Clay at this LinkedIn page"
        if not people and used and "domain" in used:
            # the mail domain (RocketReach) and the website domain (Clay's
            # record) can differ: heydata.de vs heydata.eu. Ask Clay which
            # domain it files the company under, from the LinkedIn page.
            facts = self.company_facts(comp)
            alt = (facts.get("domain") or "").lower()
            print(f"    Clay's record for {comp.name}: {facts or 'none'}")
            if alt and alt != comp.email_domain:
                status, data = self._create(self._query(comp, used, domain=alt))
                if status == 200 and data.get("search_id"):
                    people, note2 = self._run_people(data["search_id"])
                    if people:
                        note = note2 + f" (via Clay's domain {alt})"
                        comp.website = comp.website or f"https://{alt}"
                        return people, note
            for tmpl, needs in COMPANY_FILTERS:
                if needs == "domain" or (needs == "linkedin" and not comp.linkedin_url):
                    continue
                status, data = self._create(self._query(comp, tmpl))
                if status == 200 and data.get("search_id"):
                    people, note2 = self._run_people(data["search_id"])
                    print(f"    fallback by {needs}: {len(people)} people")
                    if people:
                        note = note2 + f" (via {needs})"
                        break
                else:
                    print(f"    fallback by {needs} refused: {status} {str(data.get('message', ''))[:100]}")
        return people, note

    def _run_people(self, search_id: str) -> tuple[list[Contact], str]:
        people: list[Contact] = []
        seen: set[str] = set()
        pages = 0
        comp = self._current
        while pages < 3:
            status, data = self._post(f"{BASE}/{search_id}/run", {"limit": self.limit})
            pages += 1
            if status != 200:
                return people, f"Clay results error {status} {data.get('message', '')}"[:160]
            for row in data.get("data") or []:
                exp = (row.get("matched_experiences") or [{}])[0]
                first = (row.get("first_name") or "").strip()
                last = (row.get("last_name") or "").strip()
                if not first and row.get("name"):
                    parts = row["name"].split()
                    first, last = parts[0], " ".join(parts[1:])
                url = (row.get("linkedin_url") or "").strip()
                k = url or f"{first} {last}".lower()
                if not first or k in seen:
                    continue
                seen.add(k)
                loc = row.get("location") or {}
                people.append(Contact(
                    first_name=first, last_name=last, title=(exp.get("title") or "").strip(),
                    company=comp.name, linkedin_url=url,
                    location=", ".join(filter(None, [loc.get("city"), loc.get("name")])) if isinstance(loc, dict) else "",
                    source="clay_api"))
            quota = data.get("period_quota") or {}
            if not data.get("has_more"):
                break
            time.sleep(0.5)
        note = f"{len(people)} people from Clay"
        if quota:
            note += f" (quota {quota.get('used')}/{quota.get('limit')})"
        return people, note

    # ------------------------------------------------------- work email

    def email_function_id(self) -> str:
        fid = str((self.settings.get("clay") or {}).get("email_function_id") or "").strip()
        if fid and not fid.startswith("function:"):
            fid = "function:" + fid
        return fid

    @staticmethod
    def _emails_in(obj) -> list[str]:
        """Every address anywhere in a routine result, in order."""
        out: list[str] = []
        def walk(x):
            if isinstance(x, dict):
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
            elif isinstance(x, str):
                out.extend(m.group(0).strip(".").lower() for m in EMAIL_RE.finditer(x))
        walk(obj)
        return out

    def find_work_email(self, contact: Contact, comp: Company, wait: int = 150) -> tuple[str, str]:
        """The real work email of one person, through the Clay function set
        in settings.yaml (clay.email_function_id). Returns (email, note)."""
        if not self.key:
            return "", "CLAY_API_KEY not set in .env"
        fid = self.email_function_id()
        if not fid:
            return "", "clay.email_function_id is empty in config/settings.yaml"
        full = f"{contact.first_name} {contact.last_name}".strip()
        inputs = {
            "full_name": full, "name": full,
            "first_name": contact.first_name, "last_name": contact.last_name,
            "domain": comp.email_domain, "company_domain": comp.email_domain,
            "company_name": comp.name, "company": comp.name,
            "linkedin_url": contact.linkedin_url or "", "linkedin": contact.linkedin_url or "",
        }
        code, data = self._post(f"{ROOT}/routines/{fid}/run", {"items": [{"id": "p1", "inputs": inputs}]})
        if code >= 300:
            return "", f"run refused: {code} {str(data.get('message', data))[:200]}"
        rid = data.get("routine_run_id")
        if not rid:
            return "", f"no run id: {str(data)[:200]}"
        deadline = time.time() + wait
        last = {}
        while time.time() < deadline:
            time.sleep(4)
            try:
                r = requests.get(f"{ROOT}/routines/run/{rid}/results", timeout=self.timeout,
                                 headers={"clay-api-key": self.key})
                last = r.json()
            except Exception as exc:  # noqa: BLE001
                last = {"message": str(exc)}
                continue
            if r.status_code >= 400:
                return "", f"results: {r.status_code} {str(last.get('message', last))[:200]}"
            if last.get("status") == "in_progress" or r.status_code == 202:
                continue
            items = last.get("data") or []
            for it in items:
                if it.get("status") != "complete":
                    return "", f"Clay could not find it: {str(it.get('error', {}).get('message', it))[:160]}"
                found = self._emails_in(it.get("result"))
                dom = (comp.email_domain or "").lower()
                work = [e for e in found if dom and e.endswith("@" + dom)] or \
                       [e for e in found if not any(f in e.split("@", 1)[1] for f in FREE_MAIL)]
                if work:
                    return work[0], "found by Clay"
                return "", f"no work email in the result: {json.dumps(it.get('result'))[:200]}"
            return "", "run finished with no items"
        return "", f"timed out after {wait}s ({str(last)[:120]})"

    def probe_routines(self) -> list[str]:
        """What the API says about the routines and functions this key can
        run. Logged by /api/clay-routines to find the work email function."""
        lines = [f"email_function_id in settings: {self.email_function_id() or '(empty)'}"]
        for path in ("/routines", "/functions", "/routines?type=function"):
            try:
                r = requests.get(ROOT + path, timeout=self.timeout, headers={"clay-api-key": self.key})
                lines.append(f"GET {path}: {r.status_code} {r.text[:600]}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"GET {path}: {exc}")
        return lines

