"""Find open roles without pasting links: every target role in every city.

Uses LinkedIn's public job search (the same pages anyone sees logged out),
one search per role and city, plus one remote search per country when the
profile accepts remote work. Only the links are collected here; each one
then goes through the normal intake, so the usual rules apply (city,
language, seniority, score). Unlike links you paste yourself, discovered
jobs are NOT pinned: a posting that fails a rule is dropped.
"""

from __future__ import annotations

import re
from pathlib import Path

from .http import Session, Blocked
from .profile import load_config, load_profile, city_names, countries

JOB_ID = re.compile(r"(?:jobPosting:|/jobs/view/(?:[^\"'?/]*-)?)(\d{8,})")


class Discoverer:
    def __init__(self, config_dir: str | Path = "config"):
        self.cfg_dir = Path(config_dir)
        self.settings = load_config(self.cfg_dir, "settings")
        self.profile = load_profile(self.cfg_dir)
        self.url = self.settings["sources"]["linkedin_guest"]["search_url"]
        self.s = Session(config_dir, stage="linkedin_guest")

    def searches(self) -> list[tuple[str, str, bool]]:
        """(keywords, location, remote_only) for every role and place."""
        prof = self.profile
        out = []
        for role in prof["roles"]:
            for c in prof["cities"]:
                place = ", ".join(x for x in (c["city"], c.get("country", "")) if x)
                out.append((role["name"], place, False))
            if prof["remote"].get("accept"):
                for country in countries(prof):
                    out.append((role["name"], country, True))
        return out

    def _search(self, keywords: str, location: str, remote: bool, pages: int, days: int) -> list[str]:
        ids: list[str] = []
        for page in range(pages):
            params = {"keywords": keywords, "location": location, "start": page * 25,
                      "f_TPR": f"r{days * 86400}"}
            if remote:
                params["f_WT"] = "2"
            try:
                r = self.s.get(self.url, params=params, allow_block=True, retries=2, backoff=5, quiet=True)
            except Blocked:
                if self.s.rotate():
                    continue
                print(f"    LinkedIn is rate limiting this connection; stopping this search early")
                break
            if r is None or not r.text.strip():
                break
            found = [i for i in dict.fromkeys(JOB_ID.findall(r.text)) if i not in ids]
            if not found:
                break
            ids += found
        return ids

    def run(self, pages: int = 2, days: int = 14, limit: int = 150) -> list[str]:
        """Job links for every role and place in the profile, newest first,
        without duplicates, at most `limit`."""
        if not self.profile["roles"] or not self.profile["cities"]:
            print("  discovery needs at least one role and one city in the profile")
            return []
        seen: dict[str, None] = {}
        for keywords, location, remote in self.searches():
            ids = self._search(keywords, location, remote, pages, days)
            print(f"  {keywords} | {location}{' (remote)' if remote else ''}: {len(ids)} postings")
            for i in ids:
                seen.setdefault(i)
            if len(seen) >= limit:
                break
        return [f"https://www.linkedin.com/jobs/view/{i}/" for i in list(seen)[:limit]]
