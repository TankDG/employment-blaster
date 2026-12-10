"""The deliverable: a two-sheet workbook you work from directly.

Sheet 1 "Outreach"  one row per selected contact
Sheet 2 "Jobs"      one row per job posting that passed the filter
Sheet 3 "Rejected"  what was filtered out and why, so the YAML can be tuned

The LinkedIn column is a live hyperlink: click it, the profile opens,
you paste the note from the next column. Nothing sends until Status
is flipped to APPROVED.
"""

from __future__ import annotations

import re
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .models import Job, Contact, Company, company_key, slugify

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(name="Arial", bold=True, color="FFFFFF", size=11)
BODY_FONT = Font(name="Arial", size=10)
LINK_FONT = Font(name="Arial", size=10, color="0563C1", underline="single")
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")
GATE_FILL = PatternFill("solid", fgColor="FFFF00")

SHEET1_COLS = [
    ("Company", 24), ("Contact", 30), ("Role", 34), ("Name", 14), ("Surname", 16),
    ("Linkedin", 46), ("Linkedin Text", 60), ("Email", 30), ("Email Status", 13),
    ("Email Subject", 38), ("Email Text", 70), ("CV", 34), ("Status", 11), ("Score", 8),
    ("Priority", 10),
]

SHEET2_COLS = [
    ("Company", 24), ("Job Posting Linkedin link", 54),
    ("Redirect for Application Link", 54), ("Apply via", 20), ("CV", 34),
    ("Role", 40), ("Cluster", 18), ("Score", 8), ("Location", 20),
]


def apply_via(j) -> str:
    if j.apply_url:
        return "Company site"
    return "Easy Apply (LinkedIn)" if getattr(j, "easy_apply", False) else "See posting"

SHEET3_COLS = [
    ("Company", 24), ("Role", 44), ("Score", 8), ("Cluster", 18),
    ("Reason rejected", 60), ("Source", 16), ("URL", 54),
]


def _style(ws, cols: list[tuple[str, int]], freeze: str = "A2") -> None:
    for i, (name, width) in enumerate(cols, start=1):
        cell = ws.cell(row=1, column=i, value=name)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 28
    ws.freeze_panes = freeze


def _cv_folder_name(company: str) -> str:
    """Folder named after the company, safe for the filesystem."""
    name = re.sub(r'[\\/:*?"<>|]+', "", company).strip()
    return name or slugify(company)


def _cv_path(company: str, cv_dir: str, pattern: str) -> str:
    p = Path(cv_dir) / pattern.format(company=_cv_folder_name(company),
                                      company_slug=slugify(company))
    p.parent.mkdir(parents=True, exist_ok=True)
    return str(p)


def build(
    jobs: list[Job],
    contacts: list[Contact],
    companies: dict[str, Company],
    rejected: list[Job] | None = None,
    out_path: str | Path = "workspace/outreach.xlsx",
    cv_dir: str = "output/CVS",
    cv_pattern: str = "CV_{company_slug}.pdf",
) -> Path:
    wb = Workbook()

    # ------------------------------------------------------ Sheet 1
    ws = wb.active
    ws.title = "Outreach"
    _style(ws, SHEET1_COLS)

    for r, c in enumerate(contacts, start=2):
        cv = _cv_path(c.company, cv_dir, cv_pattern)
        values = [
            c.company, c.tier_label.split(" (")[0] if c.tier_label else "", c.title,
            c.first_name, c.last_name, c.linkedin_url, c.linkedin_note,
            c.email, c.email_status, c.email_subject, c.email_body,
            cv, c.status or "READY", c.tier, ("Top 6" if c.priority == "top" else "Other"),
        ]
        for i, v in enumerate(values, start=1):
            cell = ws.cell(row=r, column=i, value=v)
            cell.font = BODY_FONT
            cell.alignment = Alignment(vertical="top", wrap_text=i in (7, 11))

        if c.linkedin_url:
            link = ws.cell(row=r, column=6)
            link.hyperlink = c.linkedin_url
            link.font = LINK_FONT

        note = ws.cell(row=r, column=7)
        if c.linkedin_note and len(c.linkedin_note) > 200:
            note.fill = WARN_FILL   # over the connection-request limit

        ws.cell(row=r, column=13).fill = GATE_FILL
        ws.cell(row=r, column=14).font = BODY_FONT
        ws.row_dimensions[r].height = 42

    gate = DataValidation(type="list", formula1='"DRAFT,APPROVED,SENT,SKIP"', allow_blank=False)
    ws.add_data_validation(gate)
    if len(contacts):
        gate.add(f"M2:M{len(contacts) + 1}")
    ws.auto_filter.ref = f"A1:O{max(len(contacts) + 1, 2)}"

    # ------------------------------------------------------ Sheet 2
    ws2 = wb.create_sheet("Jobs")
    _style(ws2, SHEET2_COLS)

    for r, j in enumerate(jobs, start=2):
        cv = _cv_path(j.company, cv_dir, cv_pattern)
        values = [j.company, j.url, j.apply_url or j.url, apply_via(j), cv,
                  j.title, j.cluster, j.score, j.location or ""]
        for i, v in enumerate(values, start=1):
            cell = ws2.cell(row=r, column=i, value=v)
            cell.font = BODY_FONT
            cell.alignment = Alignment(vertical="top")
        for col, url in ((2, j.url), (3, j.apply_url or j.url)):
            if url:
                cell = ws2.cell(row=r, column=col)
                cell.hyperlink = url
                cell.font = LINK_FONT
    ws2.auto_filter.ref = f"A1:I{max(len(jobs) + 1, 2)}"

    # ------------------------------------------------------ Sheet 3
    ws3 = wb.create_sheet("Rejected")
    _style(ws3, SHEET3_COLS)
    for r, j in enumerate(rejected or [], start=2):
        for i, v in enumerate([j.company, j.title, j.score, j.cluster,
                               j.reject_reason, j.source, j.url], start=1):
            cell = ws3.cell(row=r, column=i, value=v)
            cell.font = BODY_FONT
            cell.alignment = Alignment(vertical="top", wrap_text=i == 5)
    ws3.auto_filter.ref = f"A1:G{max(len(rejected or []) + 1, 2)}"

    # ------------------------------------------------------ Sheet 4
    ws4 = wb.create_sheet("Legend")
    ws4.column_dimensions["A"].width = 22
    ws4.column_dimensions["B"].width = 100
    notes = [
        ("Sheet", "What it is"),
        ("Outreach", "One row per contact. Click the Linkedin cell to open the profile, "
                     "copy Linkedin Text into the connection request."),
        ("Jobs", "One row per job posting that passed the filter. One CV per company, "
                 "so several rows can share a CV path."),
        ("Rejected", "Everything filtered out, with the reason. Use it to tune the YAML."),
        ("", ""),
        ("Column", "Notes"),
        ("Linkedin Text", "Capped at 200 characters, the connection-request limit. "
                          "A yellow cell is over the limit."),
        ("Email", "Up to six contacts per company: founders, the people who hire, and "
                  "managers in the job's department, ranked by Score."),
        ("Email Status", "verified = SMTP accepted it. unknown = port 25 blocked, "
                         "MX exists. invalid = do not send."),
        ("Status", "Nothing sends while this says DRAFT. Change to APPROVED to release it."),
        ("CV", "Path to the tailored CV for that company. One CV per company, never per role."),
    ]
    for r, (a, b) in enumerate(notes, start=1):
        ca, cb = ws4.cell(row=r, column=1, value=a), ws4.cell(row=r, column=2, value=b)
        bold = r in (1, 6)
        ca.font = Font(name="Arial", size=10, bold=True)
        cb.font = Font(name="Arial", size=10, bold=bold)
        cb.alignment = Alignment(vertical="top", wrap_text=True)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out
