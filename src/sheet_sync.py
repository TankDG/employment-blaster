"""Push the current state to the Google Sheet tracker.

Uses a small Apps Script bound to the sheet (see sheet_sync.gs). The app
POSTs JSON to its web-app URL, the script rewrites the three tabs. No
Google Cloud project, no OAuth on the laptop; the URL is the only secret
and it lives in .env as SHEET_WEBHOOK_URL.

Statuses the person has set by hand in the sheet are preserved: before
rewriting, the script reads existing Status values keyed by
company + name and reapplies them.
"""

from __future__ import annotations

import json
from urllib.parse import quote_plus
import os
from pathlib import Path

import requests

from .http import load_env
from .models import Job, Contact, Company, slugify


def _cv_path(cv_dir: str, pattern: str, company: str) -> str:
    import re
    folder = re.sub(r'[\\/:*?"<>|]+', "", company).strip() or slugify(company)
    return str(Path(cv_dir) / pattern.format(company=folder, company_slug=slugify(company)))


def payload(jobs: list[Job], contacts: list[Contact], companies: dict[str, Company],
            cv_dir: str, cv_pattern: str) -> dict:
    outreach = [[
        c.company, c.tier_label.split(" (")[0] if c.tier_label else "", c.title,
        c.first_name, c.last_name, c.linkedin_url, c.linkedin_note,
        c.email, c.email_status, c.email_subject, c.email_body,
        _cv_path(cv_dir, cv_pattern, c.company), c.status or "READY", c.tier,
        ("Top 6" if c.priority == "top" else "Other"),
        "", "", "", "",          # Sent On, LinkedIn, Reply, Notes: kept from the sheet
    ] for c in contacts]

    from .build_workbook import apply_via
    # The role each company's CV aims at: the pinned one first, then the score.
    from .models import company_key as _ck
    main: dict[str, Job] = {}
    for j in jobs:
        k = _ck(j.company)
        cur = main.get(k)
        if cur is None or (j.pinned, j.score) > (cur.pinned, cur.score):
            main[k] = j

    def _source(j) -> str:
        src = (j.source or "").lower()
        if src.startswith("site:") or src == "careers" or getattr(j, "sibling", False):
            return "Company site"
        if src == "linkedin" or "linkedin.com" in (j.url or ""):
            return "LinkedIn"
        return "Other posting"

    jobs_rows = [[
        j.company, j.url, j.apply_url or j.url, apply_via(j), _cv_path(cv_dir, cv_pattern, j.company),
        j.title, "Yes" if main.get(_ck(j.company)) is j else "No", _source(j), j.cluster, j.score,
        "No", "No", "No", "", "",     # Application, Interview, Rejected, Applied On, Notes: kept from the sheet
        "",                           # Priority 1 to 5, typed in the sheet (5 = top)
    ] for j in jobs]

    from .models import company_key
    have: dict[str, int] = {}
    for c in contacts:
        have[company_key(c.company)] = have.get(company_key(c.company), 0) + 1
    comp_rows = [[
        c.name, c.email_domain, c.email_format, c.linkedin_url, c.employees, c.sector,
        have.get(k, 0), getattr(c, "rocketreach_url", "") or (
            "" if c.email_format else
            "https://www.google.com/search?q=" + quote_plus(f"rocketreach {c.name} email format")),
        {"rocketreach": "RocketReach", "manual": "typed by hand"}.get(c.format_source or "", c.format_source or ("" if not c.email_format else "unknown")),
        "",
    ] for k, c in sorted(companies.items(), key=lambda kv: kv[1].name.lower())]

    # The CVs travel with the payload so the sheet can store them in Drive
    # and attach them to the drafts it creates.
    import base64
    cvs = {}
    for k, c in companies.items():
        path = Path(_cv_path(cv_dir, cv_pattern, c.name))
        if path.is_file():
            cvs[c.name] = base64.b64encode(path.read_bytes()).decode("ascii")

    # keep_cols: columns the person (or the sheet script) fills by hand, carried
    # over from the previous version of the row, matched by key_cols.
    sig = Path(__file__).resolve().parent.parent / "config" / "signature.jpg"
    signature_image = base64.b64encode(sig.read_bytes()).decode("ascii") if sig.is_file() else ""

    return {
        "cvs": cvs,
        "signature_image": signature_image,
        "signature": _signature_fields(),
        "outreach": {"headers": ["Company", "Contact", "Role", "Name", "Surname", "Linkedin",
                                 "Linkedin Text", "Email", "Email Status", "Email Subject",
                                 "Email Text", "CV", "Status", "Score", "Priority",
                                 "Sent On", "LinkedIn", "Reply", "Notes"],
                     "rows": outreach, "key_cols": [0, 3, 4], "status_col": 12,
                     "keep_cols": [6, 7, 8, 9, 10, 12, 15, 16, 17, 18],   # texts and addresses fixed in the sheet win
                     "dropdowns": {"12": ["READY", "DRAFTED", "SENT", "SKIP", "BOUNCED"],
                                   "16": ["Requested", "Connected", "Messaged", "Replied"],
                                   "17": ["Yes", "No"]}},
        "jobs": {"headers": ["Company", "Job Posting Link", "Redirect for Application Link",
                             "Apply via", "CV", "Role", "Main Role", "Source", "Cluster", "Score",
                             "Application", "Interview", "Rejected", "Applied On", "Notes", "Priority"],
                 "rows": jobs_rows, "key_cols": [0, 1], "status_col": 10,
                 "keep_cols": [10, 11, 12, 13, 14, 15],
                 "dropdowns": {"10": ["Yes", "No", "Delete"], "11": ["Yes", "No"], "12": ["Yes", "No"],
                               "15": ["5", "4", "3", "2", "1"]}},
        "companies": {"headers": ["Company", "Domain", "Email Format", "LinkedIn Page",
                                  "Employees", "Sector", "Contacts Loaded", "RocketReach Page (or Google check)",
                                  "Format Source", "Notes"],
                      "rows": comp_rows, "key_cols": [0], "status_col": -1,
                      "keep_cols": [1, 2, 8, 9], "dropdowns": {}},
    }


def push(jobs, contacts, companies, cv_dir, cv_pattern, timeout: int = 180) -> str:
    load_env()
    url = os.environ.get("SHEET_WEBHOOK_URL", "").strip()
    if not url:
        return "sheet sync skipped: SHEET_WEBHOOK_URL not set in .env"
    body = payload(jobs, contacts, companies, cv_dir, cv_pattern)
    data = json.dumps(body)
    headers = {"Content-Type": "application/json"}
    r = None
    err = ""
    for attempt in (1, 2):
        try:
            # Apps Script answers a POST with a 302 to a one-time result URL.
            # Follow it by hand so the POST body is not replayed as a GET.
            # The script stores every CV in Drive and rebuilds the Graph tab,
            # so a big run takes a while: long timeout, one retry.
            r = requests.post(url, data=data, headers=headers, timeout=timeout,
                              allow_redirects=False)
            hops = 0
            while r.status_code in (301, 302, 303, 307) and hops < 4:
                loc = r.headers.get("Location", "")
                if not loc:
                    break
                r = requests.get(loc, timeout=timeout, allow_redirects=False)
                hops += 1
            break
        except requests.RequestException as exc:
            err = str(exc)
            r = None
    if r is None:
        return f"sheet sync failed after 2 attempts: {err[:160]}"
    if r.status_code != 200:
        where = r.headers.get("Location", "")[:160]
        return f"sheet sync failed: HTTP {r.status_code} {r.text[:120]} {('to ' + where) if where else ''}"
    try:
        j = r.json()
    except ValueError:
        # The script ran but we got its GET page back: the write itself
        # happened server side, so report it as done without the counts.
        if "endpoint is up" in r.text:
            return "sheet updated (reply did not carry counts)"
        import re as _re
        plain = _re.sub(r"<script.*?</script>|<style.*?</style>", " ", r.text, flags=_re.S)
        plain = " ".join(_re.sub(r"<[^>]+>", " ", plain).split())
        return f"sheet sync: the script answered with a page instead of a result: {plain[:300]}"
    extra = f" | Graph tab NOT rebuilt: {j['graph_error']}" if j.get("graph_error") else ""
    return (f"sheet updated: {j.get('outreach', 0)} contacts, "
            f"{j.get('jobs', 0)} jobs, {j.get('companies', 0)} companies{extra}")


def _signature_fields() -> dict:
    from .profile import load_profile
    from .signature import fields
    return fields(load_profile(Path(__file__).resolve().parent.parent / "config"))
