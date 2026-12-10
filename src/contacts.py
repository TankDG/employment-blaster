"""Contact ingestion and ranking.

Input is a CSV you exported yourself from Clay. Nothing here touches
LinkedIn while logged in. Every contact gets a score built from what
they are (founder, department head, hiring), whether they sit in the
job's department, and where they are. The top N per company are
contacted, by email and LinkedIn note.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterable

import yaml
from .profile import load_config

from .models import Contact, Company, Job, company_key


def _norm(s: str) -> str:
    return re.sub(r"[\s_-]+", "", (s or "").strip().lower())


def _rx(patterns) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE) for p in (patterns or [])]


class ContactLoader:
    def __init__(self, config_dir: str | Path = "config"):
        cfg = load_config(Path(config_dir), "contacts")
        self.cfg = cfg
        self.aliases = {f: {_norm(a) for a in al} for f, al in cfg["csv_column_aliases"].items()}

        sel = cfg["selection"]
        self.max_per_company = int(sel.get("max_emails_per_company", 6))
        self.min_score = int(sel.get("min_score", 40))
        self.always_hiring = bool(sel.get("always_include_one_hiring_person", True))

        self.groups = {name: {"points": int(g["points"]), "patterns": _rx(g["patterns"])}
                       for name, g in cfg["groups"].items()}
        self.dept_kw = {k: [w.lower() for w in v] for k, v in cfg["department_keywords"].items()}
        self.title_noise = {w.lower() for w in cfg.get("title_noise", [])}
        self.mods = cfg["department_modifiers"]
        loc = cfg["location"]
        self.loc_pref = [w.lower() for w in loc["preferred"]]
        self.loc_pts = {"in": int(loc["in_preferred"]), "out": int(loc["elsewhere"]),
                        "unknown": int(loc["unknown"])}
        self.skip = _rx(cfg.get("skip_title_patterns"))
        self._job_title_words: set[str] = set()

    # ----------------------------------------------------------- csv read

    def _map_columns(self, fieldnames: Iterable[str]) -> dict[str, str]:
        mapping = {}
        for col in fieldnames or []:
            n = _norm(col)
            for field, names in self.aliases.items():
                if n in names and field not in mapping:
                    mapping[field] = col
        return mapping

    def load_csv(self, path: str | Path, source: str = "csv") -> list[Contact]:
        path = Path(path)
        rows: list[Contact] = []
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            cols = self._map_columns(reader.fieldnames)
            missing = {"title", "company"} - set(cols)
            if missing:
                raise ValueError(f"{path.name}: no column for {sorted(missing)}. "
                                 f"Headers seen: {reader.fieldnames}")
            for row in reader:
                first = (row.get(cols.get("first_name", ""), "") or "").strip()
                last = (row.get(cols.get("last_name", ""), "") or "").strip()
                if not (first or last) and "full_name" in cols:
                    parts = (row.get(cols["full_name"], "") or "").split()
                    first, last = (parts[0], " ".join(parts[1:])) if parts else ("", "")
                title = (row.get(cols["title"], "") or "").strip()
                # Clay's "Experiences" column reads "Title · Company"
                title = re.split(r"\s+[·•]\s+", title)[0].strip()
                loc_parts = [row.get(c, "") for c in (cols.get("location", ""),) if c]
                for extra in ("City", "Country", "State or Province"):
                    if extra in row and row[extra] and row[extra] not in loc_parts:
                        loc_parts.append(row[extra])
                c = Contact(
                    first_name=first, last_name=last, title=title,
                    company=(row.get(cols["company"], "") or "").strip(),
                    linkedin_url=(row.get(cols.get("linkedin", ""), "") or "").strip(),
                    email=(row.get(cols.get("email", ""), "") or "").strip(),
                    location=", ".join(p for p in loc_parts if p),
                    source=source,
                )
                if c.full_name and c.company:
                    rows.append(c)
        return rows

    def load_dir(self, folder: str | Path) -> list[Contact]:
        out: dict[str, Contact] = {}
        for f in sorted(Path(folder).glob("*.csv")):
            for c in self.load_csv(f, source=f.stem):
                out.setdefault(c.key(), c)
        return list(out.values())

    # ---------------------------------------------------------- department

    def job_department(self, jobs: list[Job]) -> set[str]:
        """Keywords that describe where the job sits, from cluster and title."""
        words: set[str] = set()
        for j in jobs or []:
            words.update(self.dept_kw.get(j.cluster, []))
            for w in re.findall(r"[a-zA-Z][a-zA-Z\-]+", j.title.lower()):
                if w not in self.title_noise and len(w) > 2:
                    words.add(w)
        return words

    @staticmethod
    def _mentions(title: str, words: set[str]) -> bool:
        t = title.lower()
        return any(re.search(rf"\b{re.escape(w)}\b", t) for w in words)

    # --------------------------------------------------------------- score

    def group_of(self, title: str) -> tuple[str, int]:
        """First group (in config order) whose pattern matches wins."""
        for name, g in self.groups.items():
            if any(p.search(title) for p in g["patterns"]):
                return name, g["points"]
        return "", 0

    def location_points(self, contact: Contact) -> int:
        loc = (contact.location or "").lower().strip()
        if not loc:
            return self.loc_pts["unknown"]
        return self.loc_pts["in"] if any(w in loc for w in self.loc_pref) else self.loc_pts["out"]

    def score(self, contact: Contact, dept: set[str]) -> tuple[int, str, str]:
        """Returns (score, group, reason)."""
        title = contact.title or ""
        if any(p.search(title) for p in self.skip):
            return -999, "skip", "contractor, agency or other-company title"

        group, pts = self.group_of(title)
        if not group:
            return 0, "", "no recognised role"
        in_dept = self._mentions(title, dept)
        why = [group]

        if group == "department_head" and not in_dept:
            pts += int(self.mods["outside_department_head"]); why.append("outside department")
        elif group == "department_manager" and not in_dept:
            pts += int(self.mods["outside_department_manager"]); why.append("outside department")
        elif group in ("department_head", "department_manager"):
            why.append("in department")
        elif group == "hiring" and in_dept:
            pts += int(self.mods["hiring_mentions_department"]); why.append("hires for this department")

        # Closeness to the job title itself: "Growth Lead" vs "Strategic Growth Lead"
        if group in ("department_head", "department_manager", "c_level") and self._job_title_words:
            shared = sum(1 for w in self._job_title_words
                         if re.search(rf"\b{re.escape(w)}\b", title.lower()))
            if shared:
                bonus = shared * int(self.mods.get("per_shared_title_word", 5))
                pts += bonus; why.append(f"title match +{bonus}")

        lp = self.location_points(contact)
        pts += lp
        why.append("local" if lp > 0 else ("abroad" if lp < 0 else "location unknown"))
        return pts, group, ", ".join(why)

    # -------------------------------------------------------------- select

    def select_for_company(self, contacts: list[Contact], company: Company | None = None,
                           jobs: list[Job] | None = None) -> list[Contact]:
        dept = self.job_department(jobs or [])
        self._job_title_words = set()
        for j in jobs or []:
            for w in re.findall(r"[a-zA-Z][a-zA-Z\-]+", j.title.lower()):
                if w not in {"the", "of", "a", "and", "m/f/d", "berlin", "remote"} and len(w) > 2:
                    self._job_title_words.add(w)
        scored = []
        for c in contacts:
            s, group, why = self.score(c, dept)
            c.tier = s
            c.tier_label = f"{group} ({why})" if group else why
            if s >= self.min_score:
                scored.append(c)

        scored.sort(key=lambda c: (-c.tier, c.last_name.lower(), c.first_name.lower()))
        top = scored[: self.max_per_company]

        # Make sure someone who actually hires is in the top group, if one qualified.
        if self.always_hiring and top and not any("hiring" in c.tier_label for c in top):
            h = next((c for c in scored if "hiring" in c.tier_label), None)
            if h:
                top[-1] = h

        # Everyone stays in the list and gets an email. The top group gets
        # hand-written text; the rest get the template. Skipped titles and
        # unrecognised roles are out entirely.
        kept = []
        for c in contacts:
            if c.tier <= -999 or (not c.tier_label) or c.tier_label.startswith("no recognised"):
                continue
            c.selected = True
            c.gets_email = True
            c.priority = "top" if c in top else "other"
            kept.append(c)
        kept.sort(key=lambda c: (c.priority != "top", -c.tier, c.last_name.lower()))
        return kept

    def select_all(self, contacts: list[Contact], companies: dict[str, Company] | None = None,
                   jobs: list[Job] | None = None) -> list[Contact]:
        by_company: dict[str, list[Contact]] = {}
        for c in contacts:
            by_company.setdefault(company_key(c.company), []).append(c)
        jobs_by: dict[str, list[Job]] = {}
        for j in jobs or []:
            jobs_by.setdefault(company_key(j.company), []).append(j)
        out: list[Contact] = []
        for key, group in by_company.items():
            out.extend(self.select_for_company(group, (companies or {}).get(key), jobs_by.get(key, [])))
        return out
