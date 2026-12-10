"""The Gmail steps of the pipeline: drafts, tracking, rejections.

Rules (the same ones the Google Sheet script follows):
  * a draft is created only for a contact that is READY, has an address and a text
  * a company counts as contacted once any email to it was sent: no new
    drafts are created for it unless asked explicitly
  * a rejected company gets nothing more, and its mail moves from
    "Jobs/<Company>" to "Jobs Rejected/<Company>"
  * nothing is ever sent from here
"""

from __future__ import annotations

import re
from pathlib import Path

from . import signature
from .gmail import Gmail, REJECTION_RX, body_html, label_name, today
from .models import company_key
from .profile import load_profile
from .sheet_sync import _cv_path


def _by_company(p) -> dict[str, list]:
    out: dict[str, list] = {}
    for c in p.contacts:
        out.setdefault(company_key(c.company), []).append(c)
    return out


def contacted(group: list) -> bool:
    return any(c.status == "SENT" or c.replied or c.sent_on for c in group)


DEFAULT_STAGES = ["Found", "Applied", "Contacted", "Replied", "Interview", "Business case", "Final round", "Offer", "Rejected"]

# words in an email that suggest the application moved to another step
STAGE_HINTS = [
    ("Offer", "offer", re.compile(r"pleased to offer|offer letter|we would like to offer|job offer|vertragsangebot|oferta de trabajo", re.I)),
    ("Business case", "case", re.compile(r"case study|business case|take.?home|home assignment|assignment|challenge|work sample|trial task|fallstudie|prueba t(é|e)cnica", re.I)),
    ("Interview", "interview", re.compile(r"interview|schedule a (call|chat|meeting)|book a (slot|time|call)|calendly\.com|your availability|"
                                           r"would you be available|invite you|next step|intro call|kennenlern|vorstellungsgespr|entrevista|entretien|colloquio", re.I)),
]


def stages(p) -> list[str]:
    return list(p.settings.get("stages") or DEFAULT_STAGES)


def stage_of(p, comp, group: list) -> str:
    """The step an application is at. A stage set by hand (or by the status
    check) wins; otherwise it follows from the emails."""
    if comp.rejected:
        return "Rejected"
    derived = "Replied" if any(c.replied for c in group) else \
              "Contacted" if any(c.status == "SENT" or c.sent_on for c in group) else \
              "Applied" if comp.applied_on else "Found"
    order = stages(p)
    if comp.stage in order and (derived not in order or order.index(comp.stage) >= order.index(derived)):
        return comp.stage
    return derived


def set_stage(p, company: str, stage: str, note: str = "") -> dict:
    comp = p.find_company(company) or p.companies.get(company_key(company))
    if not comp:
        return {"error": f"no company called {company!r} in the app"}
    order = stages(p)
    match = next((s for s in order if s.lower() == (stage or "").strip().lower()), None)
    if not match:
        return {"error": f"unknown stage {stage!r}; use one of: {', '.join(order)}"}
    if match == "Rejected":
        res = mark_rejected(p, comp.name)
        comp.stage, comp.stage_updated = "Rejected", today()
        if note:
            comp.stage_note = note
        return res
    comp.rejected = False
    comp.stage, comp.stage_updated = match, today()
    if match == "Applied" and not comp.applied_on:
        comp.applied_on = today()
    if note:
        comp.stage_note = note
    return {"company": comp.name, "stage": match}


def dashboard(p) -> dict:
    groups = _by_company(p)
    order = stages(p)
    counts = {s: 0 for s in order}
    rows = []
    for key, comp in p.companies.items():
        group = groups.get(key, [])
        jobs = [j for j in p.jobs if company_key(j.company) == key]
        st = stage_of(p, comp, group)
        counts[st] = counts.get(st, 0) + 1
        best = max(jobs, key=lambda j: (j.pinned, j.score)) if jobs else None
        rows.append({"company": comp.name, "role": best.title if best else "", "url": (best.apply_url or best.url) if best else "",
                     "roles_open": len(jobs), "stage": st, "note": comp.stage_note, "updated": comp.stage_updated,
                     "contacts": len(group),
                     "ready": sum(1 for c in group if c.status in ("", "READY") and c.email and c.email_body),
                     "drafted": sum(1 for c in group if c.status == "DRAFTED"),
                     "sent": sum(1 for c in group if c.status == "SENT"),
                     "replied": sum(1 for c in group if c.replied)})
    rows.sort(key=lambda r: (-order.index(r["stage"]) if r["stage"] != "Rejected" else 1, r["company"].lower()))
    return {"stages": order, "counts": counts, "rows": rows}


def company_mail(p, company: str, gmail: Gmail | None = None) -> dict:
    """The recent emails exchanged with a company (for reading the thread)."""
    comp = p.find_company(company) or p.companies.get(company_key(company))
    if not comp:
        return {"error": f"no company called {company!r} in the app"}
    domain = (comp.email_domain or "").strip()
    people = [c.email for c in p.contacts if company_key(c.company) == comp.key() and c.email][:8]
    parts = [f'"{comp.name}"'] + ([f"from:{domain}", f"to:{domain}"] if domain else []) + [f"from:{e}" for e in people]
    g = gmail or Gmail()
    with g:
        mails = g.headers(g.search(f"({' OR '.join(parts)}) newer_than:180d -in:drafts"))
    return {"company": comp.name, "current_stage": stage_of(p, comp, _by_company(p).get(comp.key(), [])), "emails": mails}


def summary(p) -> dict:
    groups = _by_company(p)
    count = lambda st: sum(1 for c in p.contacts if c.status == st)  # noqa: E731
    return {"ready": sum(1 for c in p.contacts if c.status in ("", "READY") and c.email and c.email_body),
            "drafted": count("DRAFTED"), "sent": count("SENT"), "bounced": count("BOUNCED"),
            "replied": sum(1 for c in p.contacts if c.replied),
            "companies_contacted": sum(1 for g in groups.values() if contacted(g)),
            "rejected_companies": sorted(c.name for c in p.companies.values() if c.rejected),
            "possible_rejections": getattr(p, "possible_rejections", [])}


def create_drafts(p, company: str = "", include_contacted: bool = False, gmail: Gmail | None = None) -> dict:
    prof = load_profile(p.cfg_dir)
    sig_html = signature.as_html(prof, "cid:sig" if signature.PICTURE.is_file() else "")
    sig_text = signature.as_text(prof)
    pattern = p.settings["candidate"]["cv_filename_pattern"]
    groups = _by_company(p)
    want = company_key(company) if company else ""
    made, skipped, no_cv = 0, [], []
    g = gmail or Gmail()
    with g:
        for key, group in groups.items():
            if want and key != want:
                continue
            comp = p.companies.get(key)
            name = comp.name if comp else group[0].company
            todo = [c for c in group if c.status in ("", "READY") and c.email and c.email_body]
            if not todo:
                continue
            if comp and comp.rejected:
                skipped.append(f"{name}: rejected")
                continue
            if contacted(group) and not (include_contacted or want):
                skipped.append(f"{name}: already contacted, left alone")
                continue
            cv = Path(_cv_path(p.paths["cv_dir"], pattern, name))
            if not cv.is_file():
                no_cv.append(name)
            for c in todo:
                g.create_draft(to=c.email, subject=c.email_subject or f"Application at {name}",
                               text=c.email_body.strip() + "\n\n" + sig_text,
                               html_body=body_html(c.email_body, sig_html),
                               attachment=cv if cv.is_file() else None,
                               picture=signature.PICTURE, label=label_name(name))
                c.status, c.drafted_on = "DRAFTED", today()
                made += 1
                p._progress(f"Creating Gmail drafts ({made})")
    return {"drafts_created": made, "skipped": skipped, "without_cv": no_cv}


def check(p, gmail: Gmail | None = None, notes=None) -> dict:
    """Sent, replies, bounces, mail that looks like a rejection, and mail
    that looks like an invitation to the next step. Everything new is also
    written to the notifications (`notes`), once."""
    def tell(*a, **k):
        if notes is not None:
            notes.add(*a, **k)

    sent = replied = bounced = 0
    possible, steps = [], []
    sent_to: dict[str, list] = {}
    g = gmail or Gmail()
    with g:
        for c in p.contacts:
            if not c.email or c.status not in ("DRAFTED", "SENT"):
                continue
            comp = p.companies.get(company_key(c.company))
            name = comp.name if comp else c.company
            lab = label_name(name, bool(comp and comp.rejected))
            if c.status == "DRAFTED":
                hits = g.search(f"in:sent to:{c.email}")
                if hits:
                    c.status, c.sent_on = "SENT", today()
                    g.add_label(hits, lab)
                    sent += 1
                    sent_to.setdefault(name, []).append(c.first_name)
            if c.status == "SENT":
                if g.search(f"from:mailer-daemon {c.email}") or g.search(f'from:postmaster "{c.email}"'):
                    c.status = "BOUNCED"
                    bounced += 1
                    tell("bounce", f"The email to {c.full_name} at {name} bounced: {c.email} does not exist.", company=name, key=f"bounce:{c.email}")
                    continue
                hits = g.search(f"from:{c.email} -in:sent -in:drafts")
                if hits:
                    if not c.replied:
                        replied += 1
                        tell("reply", f"{c.full_name} at {name} replied.", company=name, key=f"reply:{c.email}")
                    c.replied = True
                    g.add_label(hits, lab)
        if sent_to:
            tell("sent", f"{sent} email{'s' if sent != 1 else ''} went out: " + ", ".join(f"{k} ({len(v)})" for k, v in sent_to.items()) + ".")
        # what the company's recent mail says about the application
        for key, comp in p.companies.items():
            if comp.rejected:
                continue
            domain = (comp.email_domain or "").strip()
            src = f'(from:{domain} OR "{comp.name}")' if domain else f'"{comp.name}"'
            for m in g.headers(g.search(f"{src} newer_than:60d -in:sent -in:drafts")):
                blob = m["subject"] + " " + m["text"]
                hit = REJECTION_RX.search(blob)
                if hit:
                    i = max(0, hit.start() - len(m["subject"]) - 120)
                    item = {"company": comp.name, "from": m["from"], "subject": m["subject"],
                            "date": m["date"], "excerpt": m["text"][i:i + 300]}
                    possible.append(item)
                    tell("rejection", f"This reads like a rejection from {comp.name}: \"{m['subject']}\". Confirm to mark it.",
                         company=comp.name, suggest_stage="Rejected", key=f"rej:{comp.key()}:{m['uid']}")
                    break
                for stage, kind, rx in STAGE_HINTS:
                    if rx.search(blob):
                        steps.append({"company": comp.name, "stage": stage, "subject": m["subject"], "from": m["from"]})
                        tell(kind, f"{comp.name}: \"{m['subject']}\" looks like a step to {stage}. Confirm to update.",
                             company=comp.name, suggest_stage=stage, key=f"{kind}:{comp.key()}:{m['uid']}")
                        break
    p.possible_rejections = possible
    return {"newly_sent": sent, "new_replies": replied, "bounced": bounced,
            "possible_rejections": possible, "possible_next_steps": steps}


def mark_rejected(p, company: str, gmail: Gmail | None = None) -> dict:
    comp = p.find_company(company) if hasattr(p, "find_company") else None
    comp = comp or p.companies.get(company_key(company))
    if not comp:
        return {"error": f"no company called {company!r} in the app"}
    comp.rejected = True
    stopped = 0
    for c in p.contacts:
        if company_key(c.company) == comp.key() and c.status in ("", "READY", "DRAFTED"):
            c.status = "SKIP"
            stopped += 1
    p.possible_rejections = [r for r in getattr(p, "possible_rejections", []) if r["company"] != comp.name]
    moved, note = 0, ""
    g = gmail or Gmail()
    if g.available:
        try:
            with g:
                moved = g.move_label(label_name(comp.name), label_name(comp.name, rejected=True))
        except Exception as exc:  # the company is marked either way
            note = f"Gmail label not moved: {exc}"
    else:
        note = "Gmail is not connected, so no label was moved"
    return {"company": comp.name, "contacts_stopped": stopped, "emails_moved_to": label_name(comp.name, True),
            "emails_moved": moved, "note": note}
