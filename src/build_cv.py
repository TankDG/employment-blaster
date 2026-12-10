"""Render a one-page CV per company from the block library.

Nothing here invents content. The generator:
  1. picks the profile variant from the company's job clusters
  2. orders each role's bullets per that variant
  3. moves tools the posting mentions to the front of the skills line
  4. renders to PDF, and tightens spacing until it fits one page

Output: <cv_dir>/<Company>/<YourName>_<company-slug>.pdf
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from .profile import load_config
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle, KeepTogether, HRFlowable)

from .models import Job, slugify

def _variants(config_dir: str | Path = "config") -> list[str]:
    """Every CV variant the user's cv_blocks.yaml defines (one per target role)."""
    try:
        blocks = yaml.safe_load((Path(config_dir) / "cv_blocks.yaml").read_text(encoding="utf-8")) or {}
    except OSError:
        return []
    return [k for k in (blocks.get("profile") or {}) if k != "base"]


class _Order:
    def __contains__(self, item) -> bool:
        return item in _variants()

    def __iter__(self):
        return iter(_variants())


CLUSTER_ORDER = _Order()


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class CVBuilder:
    def __init__(self, config_dir: str | Path = "config"):
        cfg = Path(config_dir)
        self.blocks = yaml.safe_load((cfg / "cv_blocks.yaml").read_text(encoding="utf-8"))
        self.settings = load_config(cfg, "settings")
        self.cv_dir = Path(self.settings["paths"]["cv_dir"])
        self.pattern = self.settings["candidate"]["cv_filename_pattern"]

    # ------------------------------------------------------------ choose

    @staticmethod
    def choose_variant(jobs: list[Job]) -> tuple[str, Job | None]:
        """The cluster of the best-scoring job, with pinned jobs winning ties."""
        if not jobs:
            return "base", None
        ranked = sorted(jobs, key=lambda j: (j.pinned, j.score), reverse=True)
        primary = ranked[0]
        cluster = primary.cluster if primary.cluster in CLUSTER_ORDER else ""
        if not cluster:
            # A pinned job with no cluster: fall back to the best other cluster
            for j in ranked[1:]:
                if j.cluster in CLUSTER_ORDER:
                    cluster = j.cluster
                    break
        return cluster or "base", primary

    def matched_skills(self, jobs: list[Job]) -> list[str]:
        """Skills from the master list that the postings mention, in list order."""
        text = " ".join(f"{j.title} {j.description}" for j in jobs).lower()
        skills = self.blocks["skills"]["technical"]
        aliases = {k.lower(): v for k, v in (self.blocks["skills"].get("aliases") or {}).items()}
        hits: list[str] = []
        for s in skills:
            stem = re.sub(r"\s*\(.*?\)", "", s).lower()
            if re.search(rf"\b{re.escape(stem)}\b", text) and s not in hits:
                hits.append(s)
        for word, target in aliases.items():
            if re.search(rf"\b{re.escape(word)}\b", text) and target in skills and target not in hits:
                hits.append(target)
        return hits

    # ------------------------------------------------------------ content

    def _experience_rows(self, variant: str) -> list[dict]:
        plan = self.blocks["experience_variants"].get(variant) \
            or self.blocks["experience_variants"]["base"]
        dates = self.blocks.get("dates") or {}
        rows = []
        for role in self.blocks["experience"]:
            wanted = plan.get(role["id"])
            bullets = role.get("bullets") or {}
            if wanted is None:
                order = list(bullets.keys())
            else:
                order = [b for b in wanted if b in bullets]
            rows.append({
                **role,
                "start": role["start"].format(**dates),
                "end": role["end"].format(**dates),
                "bullet_texts": [" ".join(bullets[b].split()) for b in order],
            })
        return rows

    def _skills_line(self, jobs: list[Job]) -> str:
        master = list(self.blocks["skills"]["technical"])
        front = self.matched_skills(jobs)
        rest = [s for s in master if s not in front]
        return ", ".join(front + rest)

    # ------------------------------------------------------------ render

    def _styles(self, scale: float) -> dict:
        base = 9.2 * scale
        lead = base * 1.22
        return {
            "name": ParagraphStyle("name", fontName="Helvetica-Bold", fontSize=14.5 * scale,
                                   leading=17 * scale, alignment=TA_CENTER, spaceAfter=0),
            "contact": ParagraphStyle("contact", fontName="Helvetica", fontSize=base,
                                      leading=lead, alignment=TA_CENTER, spaceAfter=2 * scale),
            "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=base + 0.6,
                                leading=(base + 0.6) * 1.25, alignment=TA_CENTER,
                                spaceBefore=4.5 * scale, spaceAfter=0),
            "body": ParagraphStyle("body", fontName="Helvetica", fontSize=base,
                                   leading=lead, alignment=TA_JUSTIFY),
            "left": ParagraphStyle("left", fontName="Helvetica-Oblique", fontSize=base, leading=lead),
            "leftn": ParagraphStyle("leftn", fontName="Helvetica", fontSize=base, leading=lead),
            "leftb": ParagraphStyle("leftb", fontName="Helvetica-Bold", fontSize=base, leading=lead),
            "right": ParagraphStyle("right", fontName="Helvetica", fontSize=base,
                                    leading=lead, alignment=2),
            "righti": ParagraphStyle("righti", fontName="Helvetica-Oblique", fontSize=base,
                                     leading=lead, alignment=2),
            "bullet": ParagraphStyle("bullet", fontName="Helvetica", fontSize=base,
                                     leading=lead, leftIndent=10, bulletIndent=2,
                                     alignment=TA_JUSTIFY),
            "stack": ParagraphStyle("stack", fontName="Helvetica-Oblique", fontSize=base - 1.1,
                                    leading=(base - 1.1) * 1.25, textColor=colors.HexColor("#555555"),
                                    spaceBefore=0.5 * scale, spaceAfter=3 * scale),
            "foot": ParagraphStyle("foot", fontName="Helvetica", fontSize=6.3 * scale,
                                   leading=8 * scale, alignment=TA_CENTER, textColor=colors.grey),
        }

    def _heading(self, text: str, st: dict) -> list:
        """Centered, letter-spaced, with the thin rule the original has."""
        spaced = "&nbsp;".join(text)          # letter spacing like the original
        return [Paragraph(spaced, st["h"]),
                HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#333333"),
                           spaceBefore=1.2, spaceAfter=2.6)]

    def _company_line(self, company: str, st: dict):
        """'Freelance (AI Automation & GTM)' -> bold name, italic descriptor."""
        m = re.match(r"^(.*?)\s*(\(.*\))\s*$", company)
        if m:
            return f"<b>{_esc(m.group(1))}</b>&nbsp;&nbsp;<i>{_esc(m.group(2))}</i>"
        return f"<b>{_esc(company)}</b>"

    def _two_col(self, left: str, right: str, st: dict, left_style: str = "left",
                 right_style: str = "right", raw_left: bool = False):
        w = A4[0] - 2 * 10 * mm
        lp = Paragraph(left if raw_left else _esc(left), st[left_style])
        t = Table([[lp, Paragraph(_esc(right), st[right_style])]], colWidths=[w * 0.68, w * 0.32])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        return t

    def _story(self, variant: str, jobs: list[Job], scale: float) -> list:
        st = self._styles(scale)
        B = self.blocks
        h = B["header"]
        email = f'<a href="mailto:{h["email"]}" color="#1a56c4">{_esc(h["email"])}</a>'
        li_url = h.get("linkedin", "")
        li_url = li_url if li_url.startswith("http") else f"https://{li_url}"
        gh_url = h.get("github", "")
        links = [email, _esc(h["phone"]), f'<a href="{li_url}" color="#1a56c4">LinkedIn</a>']
        if gh_url:
            links.append(f'<a href="{gh_url}" color="#1a56c4">GitHub</a>')
        story = [
            Paragraph(f'<a href="{li_url}" color="#111111">{_esc(h["name"])}</a>', st["name"]),
            Paragraph("&nbsp;&nbsp;|&nbsp;&nbsp;".join(links), st["contact"]),
            *self._heading("PROFILE", st),
            Paragraph(_esc(" ".join((B["profile"].get(variant) or B["profile"]["base"]).split())),
                      st["body"]),
            *self._heading("WORK EXPERIENCE", st),
        ]

        for r in self._experience_rows(variant):
            block = [self._two_col(self._company_line(r["company"], st), r["location"], st,
                                   left_style="leftn", right_style="right", raw_left=True),
                     self._two_col(r["title"], f'{r["start"]} to {r["end"]}', st,
                                   left_style="left", right_style="righti")]
            if not r.get("one_line"):
                for b in r["bullet_texts"]:
                    block.append(Paragraph(_esc(b), st["bullet"], bulletText="•"))
                if r.get("stack"):
                    block.append(Paragraph(f"Stack: {_esc(', '.join(r['stack']))}", st["stack"]))
            else:
                block.append(Spacer(1, 3 * scale))
            story.append(KeepTogether(block))

        story += self._heading("EDUCATION", st)
        for e in B["education"]:
            story.append(KeepTogether([
                self._two_col(f"<b>{_esc(e['school'])}</b>", e["location"], st,
                              left_style="leftn", right_style="righti", raw_left=True),
                self._two_col(e["degree"], f'{e["start"]} to {e["end"]}', st, right_style="righti"),
                Spacer(1, 2.5 * scale),
            ]))

        story += self._heading("AI & TECHNICAL PROJECTS", st)
        for p in B["projects"]:
            story.append(KeepTogether([
                self._two_col(f"<b>{_esc(p['title'])}</b>", p["dates"], st,
                              left_style="leftn", right_style="righti", raw_left=True),
                Paragraph(_esc(" ".join(p["text"].split())), st["body"]),
                Spacer(1, 2.5 * scale),
            ]))

        story += self._heading("SKILLS & LANGUAGES", st)
        story.append(Paragraph(f"<b>Languages:</b> {_esc(B['skills']['languages'])}", st["body"]))
        story.append(Paragraph(f"<b>Technical Skills:</b> {_esc(self._skills_line(jobs))}", st["body"]))
        story.append(Spacer(1, 5 * scale))
        story.append(Paragraph(_esc(h["footer"]), st["foot"]))
        return story

    def render(self, company: str, jobs: list[Job], out_path: Path | None = None) -> dict:
        variant, primary = self.choose_variant(jobs)
        folder = re.sub(r'[\\/:*?"<>|]+', "", company).strip() or slugify(company)
        out = out_path or (self.cv_dir / self.pattern.format(
            company=folder, company_slug=slugify(company)))
        out.parent.mkdir(parents=True, exist_ok=True)

        # Fill the page: grow the type until a second page would be needed,
        # then step back; shrink when it overflows at the start.
        def build(scale: float) -> int:
            doc = SimpleDocTemplate(str(out), pagesize=A4,
                                    leftMargin=10 * mm, rightMargin=10 * mm,
                                    topMargin=10 * mm, bottomMargin=9 * mm,
                                    title=f"{self.settings['candidate']['name']} CV", author=self.settings["candidate"]["name"])
            doc.build(self._story(variant, jobs, scale))
            return doc.page

        scale = 1.0
        pages = build(scale)
        if pages > 1:
            for _ in range(10):
                scale -= 0.04
                pages = build(scale)
                if pages <= 1:
                    break
        else:
            best = scale
            for _ in range(12):
                trial = round(scale + 0.03, 3)
                if build(trial) > 1:
                    break
                best = trial
                scale = trial
            scale = best
            pages = build(scale)

        return {
            "path": str(out),
            "variant": variant,
            "primary_role": primary.title if primary else "",
            "matched_skills": self.matched_skills(jobs),
            "pages": pages,
            "scale": round(scale, 2),
        }
