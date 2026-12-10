"""YAML-driven filtering and scoring for job postings.

Order of evaluation, first hit wins:
  1. company blocklist
  2. location
  3. hard exclusions
  4. title cluster match
  5. description scoring against the threshold

A pinned job (one the user pasted) skips 3 to 5 but is still annotated,
so you can see what it would have scored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import yaml
from .profile import load_config, load_profile, anchor_regex

from .models import Job, company_key


def _compile(patterns: Iterable[str]) -> list[re.Pattern]:
    out = []
    for p in patterns or []:
        try:
            out.append(re.compile(p, re.IGNORECASE))
        except re.error as exc:  # a bad pattern in YAML should be loud, not silent
            raise ValueError(f"Bad regex in config: {p!r} ({exc})") from exc
    return out


def _any(patterns: list[re.Pattern], text: str) -> list[str]:
    return [p.pattern for p in patterns if p.search(text)]



# ------------------------------------------------------------------ German
# A German mention only counts as a requirement when the sentence and the
# section it sits in are hard. "Ideal candidate", "nice to have", "bonus",
# "a plus" and similar make it soft, even if the wording itself is strong.
_SOFT_SENTENCE = re.compile(
    r"\b(plus|nice[- ]to[- ]have|bonus|advantage|advantageous|preferred|preferably|ideal|ideally|"
    r"helpful|beneficial|asset|not required|not a must|not mandatory|would be great|even better|"
    r"is useful|a big plus|great to have|good to have|optional)\b")
_HEADINGS = [
    (re.compile(r"(nice[- ]to[- ]haves?|bonus points?|bonus|ideal(ly)?|ideal candidate|"
                r"even better|preferred|would be great|great if you|it's a plus|plus if|"
                r"what (would )?(make|sets) you (stand out|apart)|extra credit|"
                r"what makes you a (great|good|strong) fit|(you'll|you will|you'd) be a great fit|great fit)"), "soft"),
    (re.compile(r"(requirements?|must[- ]haves?|qualifications|what you bring|what you'll bring|"
                r"who you are|what we('| a)re looking for|you have|you bring|your profile|"
                r"about you|we expect|minimum)"), "hard"),
]


def _sentence_around(text: str, start: int, end: int) -> str:
    a = max(text.rfind(".", 0, start), text.rfind("\n", 0, start), text.rfind(";", 0, start)) + 1
    cands = [i for i in (text.find(".", end), text.find("\n", end), text.find(";", end)) if i != -1]
    b = min(cands) if cands else len(text)
    return text[a:b]


def _section_kind(text: str, pos: int) -> str:
    """Kind of the last heading line before pos (looking back 2500 chars).
    A heading is a short line (60 chars or less, bullets and emoji stripped)
    that matches one of the heading cues; bullet sentences never count."""
    before = text[max(0, pos - 2500):pos]
    lines = before.split("\n")[:-1]          # the match's own line is not a heading
    for line in reversed(lines):
        raw = line.strip()
        if raw[:1] in "•-*–·":
            continue
        clean = re.sub(r"^[^a-z0-9]+", "", raw).strip(" :")
        if not clean or len(clean) > 60:
            continue
        for rx, kind in _HEADINGS:
            if rx.match(re.sub(r"^(the|our|an?|your|what)\s+(?=ideal|nice|bonus|plus|requirements|must|qualifications|profile)", "", clean)):
                return kind
    return ""


LANGUAGE_RULES = ("language_required", "german_required")


def german_requirement(patterns: list, text: str) -> str:
    """Return the hard German requirement phrase, or "" if every mention is soft."""
    for rx in patterns:
        for m in rx.finditer(text):
            sentence = _sentence_around(text, m.start(), m.end())
            if _SOFT_SENTENCE.search(sentence):
                continue
            if _section_kind(text, m.start()) == "soft":
                continue
            return m.group(0)
    return ""


@dataclass
class Verdict:
    passed: bool
    score: int = 0
    cluster: str = ""
    matched: list[str] | None = None
    reason: str = ""


class FilterEngine:
    def __init__(self, config_dir: str | Path = "config"):
        cfg = Path(config_dir)
        self.filters = load_config(cfg, "filters")
        self.roles = load_config(cfg, "roles")
        self._anchor = anchor_regex(load_profile(cfg))
        self._build()

    # ---------------------------------------------------------------- build

    def _build(self) -> None:
        loc = self.filters["location"]
        self.loc_accept = _compile(loc.get("accept_patterns"))
        self.loc_reject = _compile(loc.get("reject_patterns"))
        self.remote_needs_de = bool(loc.get("remote_requires_anchor", loc.get("remote_requires_germany_mention")))

        # companies already applied to: never dropped for the German rule
        self.german_exempt = {
            company_key(c) for c in (self.filters.get("language_exempt_companies") or self.filters.get("german_exempt_companies") or [])
        }

        self.blocked_companies = {
            company_key(c) for c in self.filters.get("company_blocklist", [])
        }

        self.exclusions = []
        for name, block in (self.filters.get("hard_exclude") or {}).items():
            if not isinstance(block, dict):
                continue
            self.exclusions.append(
                {
                    "name": name,
                    "scope": block.get("scope", "both"),
                    "patterns": _compile(block.get("patterns")),
                    "allow_if_present": _compile(block.get("allow_if_present")),
                    "exclude_plain_senior": block.get("exclude_plain_senior", False),
                }
            )

        self.clusters = {}
        for name, block in (self.roles.get("clusters") or {}).items():
            self.clusters[name] = {
                "weight": float(block.get("weight", 1.0)),
                "titles": _compile(block.get("titles")),
            }

        sc = self.roles["scoring"]
        self.score_bands = [
            (_compile(sc.get("strong_patterns")), int(sc.get("strong", 3))),
            (_compile(sc.get("medium_patterns")), int(sc.get("medium", 2))),
            (_compile(sc.get("weak_patterns")), int(sc.get("weak", 1))),
        ]

        th = self.roles["thresholds"]
        self.min_with_title = int(th.get("title_match_min_score", 2))
        self.min_without_title = int(th.get("no_title_match_min_score", 8))
        self.pinned_always = bool(th.get("pasted_job_always_included", True))

    # ------------------------------------------------------------- checks

    def company_blocked(self, company: str) -> bool:
        return company_key(company) in self.blocked_companies

    def location_ok(self, job: Job) -> tuple[bool, str]:
        hay = f"{job.location} {job.remote}".lower()
        body = job.description.lower()

        hit_reject = _any(self.loc_reject, hay) or _any(self.loc_reject, body[:2000])
        if hit_reject:
            return False, f"location rejected ({hit_reject[0]})"

        accepted = _any(self.loc_accept, hay) or _any(self.loc_accept, body[:2000])
        if not accepted:
            return False, "not in one of your cities or countries"

        # "Remote Europe" with no Germany anchor is usually run from elsewhere.
        if self.remote_needs_de:
            broad = any("europe" in a for a in accepted)
            anchored = self._anchor.search(hay + " " + body)
            if broad and len(accepted) == 1 and not anchored:
                return False, "remote in a wide region with no mention of your countries"

        return True, ""

    def excluded(self, job: Job) -> tuple[bool, str]:
        title = job.title.lower()
        body = job.description.lower()

        for rule in self.exclusions:
            scope = rule["scope"]
            hay = title if scope == "title" else body if scope == "body" else f"{title}\n{body}"

            if rule["name"] in LANGUAGE_RULES:
                if company_key(job.company) in self.german_exempt:
                    continue
                hit = german_requirement(rule["patterns"], hay)
                if hit:
                    return True, f"language_required: {hit}"
                continue

            if rule["allow_if_present"] and _any(rule["allow_if_present"], hay):
                continue

            hits = _any(rule["patterns"], hay)
            if hits:
                return True, f"{rule['name']}: {hits[0]}"

            if rule["name"] == "senior_title" and rule["exclude_plain_senior"]:
                if re.search(r"\bsenior\b", title):
                    return True, "senior_title: plain senior"

        return False, ""

    def match_cluster(self, title: str) -> tuple[str, float]:
        t = title.lower()
        best, best_w = "", 0.0
        for name, block in self.clusters.items():
            if _any(block["titles"], t) and block["weight"] > best_w:
                best, best_w = name, block["weight"]
        return best, best_w

    def score(self, job: Job) -> tuple[int, list[str]]:
        hay = f"{job.title}\n{job.description}".lower()
        total, matched = 0, []
        for patterns, points in self.score_bands:
            for p in patterns:
                if p.search(hay):
                    total += points
                    matched.append(p.pattern)
        return total, matched

    # ------------------------------------------------------------ evaluate

    def evaluate(self, job: Job) -> Verdict:
        if self.company_blocked(job.company):
            return Verdict(False, reason="company on blocklist")

        score, matched = self.score(job)
        cluster, weight = self.match_cluster(job.title)

        if job.pinned and self.pinned_always:
            # pasted jobs skip everything except a hard German requirement
            for rule in self.exclusions:
                if rule["name"] in LANGUAGE_RULES and company_key(job.company) not in self.german_exempt:
                    hit = german_requirement(rule["patterns"], f"{job.title.lower()}\n{job.description.lower()}")
                    if hit:
                        return Verdict(False, score, cluster or "pinned", matched,
                                       f"language_required: {hit}")
            return Verdict(True, int(score * (weight or 1.0)), cluster or "pinned",
                           matched, "pinned by user")

        ok, why = self.location_ok(job)
        if not ok:
            return Verdict(False, score, cluster, matched, why)

        is_excluded, why = self.excluded(job)
        if is_excluded:
            return Verdict(False, score, cluster, matched, why)

        if cluster:
            weighted = int(round(score * weight))
            if weighted >= self.min_with_title:
                return Verdict(True, weighted, cluster, matched, "")
            return Verdict(False, weighted, cluster, matched,
                           f"title matched {cluster} but score {weighted} < {self.min_with_title}")

        if score >= self.min_without_title:
            return Verdict(True, score, "rescued", matched, "")

        return Verdict(False, score, "", matched,
                       f"no title cluster and score {score} < {self.min_without_title}")

    def apply(self, job: Job) -> Job:
        v = self.evaluate(job)
        job.passed = v.passed
        job.score = v.score
        job.cluster = v.cluster
        job.matched_terms = v.matched or []
        job.reject_reason = "" if v.passed else v.reason
        return job

    def apply_all(self, jobs: Iterable[Job]) -> list[Job]:
        return [self.apply(j) for j in jobs]
