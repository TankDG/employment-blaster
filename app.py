#!/usr/bin/env python3
"""Local web app. Double-click the launcher, it opens in your browser.

Nothing leaves your machine: the server binds to 127.0.0.1 and the only
outbound traffic is the same job-board fetching the CLI does.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import webbrowser
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file
from src.profile import load_config

ROOT = Path(__file__).parent
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass
sys.path.insert(0, str(ROOT))

from src.pipeline import Pipeline  # noqa: E402
from src import setup_api, role_catalog, signature, outbox  # noqa: E402
from src.setup_page import SETUP_PAGE  # noqa: E402
from src.profile import load_profile, save_profile, slug  # noqa: E402

app = Flask(__name__, static_folder=None)


@app.before_request
def _only_this_computer():
    """The app has no password, so it only answers its own pages: a request
    that another website makes from the browser is refused, and so is any
    request that reached it under a name other than localhost."""
    if request.path in ("/api/lookup-next", "/api/format-from-browser") and \
            request.headers.get("Origin", "").startswith("chrome-extension://"):
        return None          # the app's own Chrome extension
    host = (request.host or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost", "[::1]", "::1"):
        return jsonify({"error": "this app only answers on localhost"}), 403
    origin = request.headers.get("Origin", "")
    if origin and origin != "null":
        from urllib.parse import urlparse
        if (urlparse(origin).hostname or "") not in ("127.0.0.1", "localhost", "::1"):
            return jsonify({"error": "cross-site request refused"}), 403
    elif origin == "null" and request.method != "GET":
        return jsonify({"error": "cross-site request refused"}), 403
    if request.method != "GET" and request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        return jsonify({"error": "cross-site request refused"}), 403


def _dirs():
    """Output and contacts folders, from settings.yaml."""
    import yaml
    cfg = load_config(ROOT / "config", "settings")
    out = Path(cfg["paths"]["output_dir"])
    if not out.is_absolute():
        out = ROOT / out
    contacts = out / "contacts"
    out.mkdir(parents=True, exist_ok=True)
    contacts.mkdir(parents=True, exist_ok=True)
    (out / "CVS").mkdir(parents=True, exist_ok=True)
    return out, contacts


OUT_DIR, CONTACTS_DIR = _dirs()

HISTORY: list[str] = []            # last lines, replayed when the Logs page opens
STATE = {"running": False, "stage": "", "pipeline": None, "steps": []}


def log(msg: str = "") -> None:
    HISTORY.append(msg)
    if len(HISTORY) > 4000:
        del HISTORY[:1000]


def progress(label: str) -> None:
    """Relabel the running step without adding a new line."""
    for st in STATE["steps"]:
        if st["state"] == "running":
            st["label"] = label
            return
    step(label)


def step(label: str) -> None:
    """Checklist shown on the main page: the previous step is ticked, this
    one starts spinning. The detailed lines keep going to the Logs page."""
    for st in STATE["steps"]:
        if st["state"] == "running":
            st["state"] = "done"
    STATE["steps"].append({"label": label, "state": "running"})
    log(f"▸ {label}")


class Tee:
    """Mirror stdout into the browser log without losing the terminal."""

    def __init__(self, original):
        self.original = original

    def write(self, text):
        self.original.write(text)
        for line in text.splitlines():
            if line.strip():
                HISTORY.append(line)
        if len(HISTORY) > 4000:
            del HISTORY[:1000]
        return len(text)

    def flush(self):
        self.original.flush()


def pipeline() -> Pipeline:
    if STATE["pipeline"] is None:
        STATE["pipeline"] = Pipeline(str(ROOT / "config"))
        STATE["pipeline"].load_state()
    return STATE["pipeline"]


def run_async(stage: str, fn) -> None:
    def worker():
        STATE["running"], STATE["stage"], STATE["steps"] = True, stage, []
        p = pipeline()
        p.on_step = step
        p.on_progress = progress
        old = sys.stdout
        sys.stdout = Tee(old)
        try:
            fn()
            for st in STATE["steps"]:
                if st["state"] == "running":
                    st["state"] = "done"
            log(f"\n✓ {stage} finished")
        except Exception as exc:  # surfaced in the browser, not swallowed
            import traceback
            for st in STATE["steps"]:
                if st["state"] == "running":
                    st["state"], st["error"] = "failed", str(exc)
            log(f"\n✗ {stage} failed: {exc}")
            for line in traceback.format_exc().splitlines()[-6:]:
                log("   " + line)
        finally:
            sys.stdout = old
            STATE["running"], STATE["stage"] = False, ""

    threading.Thread(target=worker, daemon=True).start()


# ------------------------------------------------------------------ routes

@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


@app.get("/logs")
def logs_page():
    return Response(LOGS_PAGE, mimetype="text/html")


@app.get("/api/log/history")
def log_history():
    return jsonify(HISTORY[-1500:])


@app.get("/api/status")
def status():
    p = pipeline()
    out = OUT_DIR
    return jsonify({
        "running": STATE["running"],
        "stage": STATE["stage"],
        "steps": STATE["steps"],
        "jobs": len(p.jobs),
        "rejected": len(p.rejected),
        "companies": len(p.companies),
        "contacts": len(p.contacts),
        "to_write": p.texts_waiting(),
        "writer_key": bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()),
        "company_names": sorted(c.name for c in p.companies.values()),
        "files": {
            name: (out / name).exists()
            for name in ("clay_input.csv", "clay_brief.txt", "outreach.xlsx")
        },
        "contact_csvs": [f.name for f in CONTACTS_DIR.glob("*.csv")],
    })


@app.get("/api/log")
def stream():
    """Each open Logs page follows HISTORY with its own cursor, so several
    tabs can watch at once and nothing is lost when none is open."""
    import time
    def gen():
        sent = len(HISTORY)
        idle = 0
        while True:
            if len(HISTORY) < sent:          # trimmed
                sent = max(0, len(HISTORY) - 50)
            if sent < len(HISTORY):
                for line in HISTORY[sent:]:
                    yield f"data: {json.dumps(line)}\n\n"
                sent = len(HISTORY)
                idle = 0
            else:
                time.sleep(0.4)
                idle += 0.4
                if idle >= 20:
                    yield ": keepalive\n\n"
                    idle = 0
    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/collect")
def collect():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(force=True)
    def _lines(v):
        return [l.strip() for l in (v or "").replace(",", "\n").splitlines()
                if l.strip() and not l.strip().startswith("#")]
    sites = _lines(body.get("sites"))
    links = _lines(body.get("links")) + _lines(body.get("others"))
    if not (links or sites):
        return jsonify({"error": "no links"}), 400

    expand = bool(body.get("expand", True))
    do_brief = bool(body.get("brief", True))
    resolve = bool(body.get("resolve", True))

    def work():
        p = pipeline()
        if sites:
            step(f"Reading {len(sites)} company website{'s' if len(sites) > 1 else ''}: careers pages and open roles")
            p.add_company_sites(sites)
        if links:
            step(f"Fetching {len(links)} job link{'s' if len(links) > 1 else ''}")
            p.add_links(links)
        step("Scoring the jobs")
        p.filter_jobs()
        p.save_state()
        step("CV per company")
        p.build_cvs()
        step("Company website and email format")
        p.enrich_company_facts()
        p.save_state()
        # people first: they are what the drafts need
        step("Finding people through Clay")
        n = p.find_people(only_missing=True)
        log(f"  {n} people found")
        p.save_state()
        step("Workbook")
        out = p.write_workbook(build=False)
        log(f"Workbook updated: {out}")
        # the slow, optional parts afterwards
        step("Application links from the company sites")
        p.find_apply_links()
        p.save_state()
        if expand:
            step("Every other open role at the company")
            p.expand_companies()
            p.filter_jobs()
            p.save_state()
        if do_brief:
            p.write_clay_brief(resolve=resolve)
            p.save_state()
        step("Workbook")
        p.write_workbook(build=False)

    run_async("collect", work)
    return jsonify({"ok": True})


@app.post("/api/brief")
def brief():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    resolve = bool((request.get_json(silent=True) or {}).get("resolve", True))

    def work():
        p = pipeline()
        p.write_clay_brief(resolve=resolve)
        p.save_state()
        p.write_workbook()

    run_async("brief", work)
    return jsonify({"ok": True})


@app.post("/api/contacts")
def contacts():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        p = pipeline()
        p.load_contacts(CONTACTS_DIR)
        p.save_state()
        p.write_workbook()
        log("Workbook updated")

    run_async("contacts", work)
    return jsonify({"ok": True})


@app.get("/api/clay-titles")
def clay_titles():
    import yaml
    cfg = load_config(ROOT / "config", "contacts")
    return jsonify(cfg.get("clay_search_titles") or [])


@app.get("/api/pending")
def pending():
    cov = pipeline().contact_coverage()
    return jsonify(cov)


@app.post("/api/upload")
def upload():
    """Accept Clay/Apollo CSV exports and import them straight away."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "no files"}), 400

    dest = CONTACTS_DIR
    saved = []
    for f in files:
        if not f.filename.lower().endswith((".csv", ".tsv")):
            continue
        target = dest / Path(f.filename).name
        n = 1
        while target.exists():
            target = dest / f"{Path(f.filename).stem}_{n}{Path(f.filename).suffix}"
            n += 1
        f.save(target)
        saved.append(target.name)

    if not saved:
        return jsonify({"error": "no CSV files in that upload"}), 400

    def work():
        log(f"Imported {len(saved)} file(s): {', '.join(saved)}")
        p = pipeline()
        p.load_contacts(CONTACTS_DIR)
        p.save_state()
        cov = p.contact_coverage()
        if cov["pending"]:
            log(f"Still missing contacts for {len(cov['pending'])} compan"
                f"{'y' if len(cov['pending']) == 1 else 'ies'}")
        else:
            log("Every company has contacts.")
        step("CV per company")
        p.build_cvs()
        step("Workbook")
        p.write_workbook(build=False)
        log("Workbook updated")

    run_async("contacts", work)
    return jsonify({"ok": True, "saved": saved})


@app.post("/api/diagnose")
def diagnose():
    """Is the proxy alive, is it rotating, will LinkedIn talk to us?"""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        from src.http import Session
        log("Checking your connection")

        direct = Session(str(ROOT / "config"), stage="aggregator")
        log(f"  your own IP        {direct.exit_ip()}")

        li = Session(str(ROOT / "config"), stage="linkedin_guest")
        if not li.proxies:
            log("  proxy              OFF for LinkedIn, check .env")
        else:
            ip1 = li.exit_ip()
            log(f"  proxy IP           {ip1}")
            li.rotate()
            ip2 = li.exit_ip()
            log(f"  after rotating     {ip2}")
            if ip1 == ip2 and not ip1.startswith("error"):
                log("  ! same IP twice. This endpoint may not be a rotating pool.")
                log("    Check the Decodo dashboard for a rotating endpoint and port.")
            elif not ip1.startswith("error"):
                log("  rotation works")

        log("\nAsking LinkedIn for a job posting")
        r = li.get("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4482140492",
                   retries=3, backoff=0)
        if r is None:
            log("  LinkedIn refused every attempt.")
            log("  Either the pool is exhausted or these IPs are already flagged.")
        else:
            log(f"  LinkedIn answered, {len(r.text)} bytes")

    run_async("diagnose", work)
    return jsonify({"ok": True})


@app.post("/api/company")
def set_company_field():
    """Values typed in the table: domain, email format, LinkedIn page.
    Marks the company manual and runs only what depends on the change."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(force=True)
    from src.models import company_key
    key = company_key(body.get("company", ""))
    p = pipeline()
    comp = p.companies.get(key)
    if not comp:
        return jsonify({"error": "unknown company"}), 404
    fields = {k: (body.get(k) or "").strip() for k in ("domain", "format", "linkedin") if k in body}
    # legacy single-field shape
    if "field" in body:
        fields = {body["field"]: (body.get("value") or "").strip()}
    if not fields:
        return jsonify({"error": "nothing to set"}), 400

    def work():
        step(f"{comp.name}: applying what you typed")
        p.set_company_manual(comp, domain=fields.get("domain"), fmt=fields.get("format"),
                             linkedin=fields.get("linkedin"),
                             source=(body.get("source") or "manual"),
                             rocketreach_url=(body.get("rocketreach_url") or ""))
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)
        log(f"{comp.name}: domain {comp.email_domain or '(blank)'}, format {comp.email_format or '(blank)'}")

    run_async("edit", work)
    return jsonify({"ok": True})


@app.post("/api/relookup")
def relookup():
    """Fix pass over what is already collected, without redoing what is
    done: re-read the postings (location, apply link), rescore, rebuild
    the CVs, look up website and format only where missing, sync."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(silent=True) or {}
    from src.models import company_key
    name = body.get("company", "")

    def work():
        p = pipeline()
        if name:
            comp = p.companies.get(company_key(name))
            if comp and not comp.manual:
                comp.about_tried = False
                comp.email_domain, comp.email_format, comp.website = "", "", ""
                comp.format_confirmed = False
            step(f"{name}: website and email format")
            p.enrich_company_facts(only_missing=True)
        else:
            step("Company names")
            p.rename_companies()
            step("Refreshing the postings (location, application link)")
            n = p.refresh_postings()
            log(f"  {n} postings updated")
            step("Scoring the jobs")
            p.filter_jobs()
            step("CV per company")
            p.build_cvs()
            for c in p.companies.values():
                if not c.manual and not (c.email_domain and c.email_format):
                    c.about_tried = False
            step("Website and email format for the companies still missing one")
            p.enrich_company_facts(only_missing=True)
            step("Email formats from RocketReach, replacing any the mail server had changed")
            p.refresh_formats(only_overridden=True)
            step("Application links from the company sites")
            p.find_apply_links(only_missing=True)
            step("Finding people through Clay for companies without any")
            n = p.find_people(only_missing=True)
            log(f"  {n} people found")
            step("Writing the personalised texts still missing")
            p.write_personal_texts()
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)

    run_async("lookup", work)
    return jsonify({"ok": True})


@app.post("/api/clay-test")
def clay_test():
    """Search one company through Clay's API and print what comes back,
    next to the Clay CSV export if one is loaded for that company."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(silent=True) or {}
    name = body.get("company") or "Almedia"

    def work():
        from src.clay_api import ClayAPI
        from src.models import Company, company_key
        p = pipeline()
        clay = ClayAPI(str(ROOT / "config"))
        if not clay.available:
            log("CLAY_API_KEY not set in .env")
            return
        step("Fetching Clay's query reference")
        try:
            log(f"  reference saved to {clay.reference()}")
        except Exception as exc:  # noqa: BLE001
            log(f"  reference fetch failed: {exc}")
        comp = p.companies.get(company_key(name)) or Company(
            name="Almedia", email_domain="almedia.co", linkedin_url="https://www.linkedin.com/company/almedia")
        step(f"Searching people at {comp.name} through Clay")
        default_filter = 'company.domain = "{domain}"'
        log("  query: " + clay._query(comp, clay.memo.get("company_filter") or default_filter))
        people, note = clay.search_people(comp)
        log(f"  {note}")
        for c in people:
            log(f"    {c.first_name} {c.last_name} | {c.title} | {c.location} | {c.linkedin_url}")
        import json as _json
        (p.cache / "clay_test.json").write_text(_json.dumps(
            [{"first": c.first_name, "last": c.last_name, "title": c.title, "location": c.location,
              "linkedin": c.linkedin_url} for c in people], indent=1, ensure_ascii=False))
        mine = [c for c in p.contacts if company_key(c.company) == comp.key()]
        if mine:
            have = {(c.first_name.lower(), c.last_name.lower()) for c in mine}
            got = {(c.first_name.lower(), c.last_name.lower()) for c in people}
            log(f"  compared with the loaded export: {len(got & have)} in both, "
                f"{len(got - have)} only from the API, {len(have - got)} only in the export")

    run_async("clay test", work)
    return jsonify({"ok": True})


@app.post("/api/clay-formats")
def clay_formats():
    """Learn email formats from real Clay emails: every company whose
    guessed addresses fail (default), or one named company (force)."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(silent=True) or {}
    name = body.get("company") or None
    force = bool(body.get("force") or name)
    skip = list(body.get("skip") or [])

    def work():
        p = pipeline()
        step(f"Email formats from real Clay emails{': ' + name if name else ''}")
        n = p.learn_formats_from_clay(company=name, force=force, skip=skip)
        log(f"  {n} formats learned")
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)

    run_async("clay formats", work)
    return jsonify({"ok": True})


@app.post("/api/clay-routines")
def clay_routines():
    """Log what Clay's API lists as runnable routines for this key."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        from src.clay_api import ClayAPI
        step("Clay routines for this key")
        for line in ClayAPI(str(ROOT / "config")).probe_routines():
            log("  " + line)

    run_async("clay routines", work)
    return jsonify({"ok": True})


@app.post("/api/people")
def people():
    """Pull people through Clay: every company without any (default), or
    one named company again."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(silent=True) or {}
    name = body.get("company") or None
    replace_all = bool(body.get("replace_all"))
    local = bool(body.get("local"))

    def work():
        p = pipeline()
        step(f"Finding people through Clay{': ' + name if name else ''}")
        n = p.find_people(only_missing=not (name or replace_all), company=name, replace=replace_all, local=local)
        log(f"  {n} people found")
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)

    run_async("people", work)
    return jsonify({"ok": True})


@app.post("/api/debug-posting")
def debug_posting():
    """Save the raw HTML LinkedIn serves for one posting, both routes, so
    the parser can be checked against the real thing."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    jid = str((request.get_json(silent=True) or {}).get("job_id") or "")
    if not jid.isdigit():
        return jsonify({"error": "job_id needed"}), 400

    def work():
        p = pipeline()
        f = p.fetcher
        step(f"Saving posting {jid} as served")
        out = p.cache
        urls = [f.sources["linkedin_guest"]["posting_url"].format(job_id=jid),
                f"https://www.linkedin.com/jobs/view/{jid}"]
        for i, u in enumerate(urls):
            r = f.li.get(u, retries=3, backoff=0)
            if r is None:
                log(f"  {u}: no answer")
                continue
            path = out / f"debug_posting_{jid}_{i}.html"
            path.write_text(r.text, encoding="utf-8")
            apply_url, easy = f._apply_link(r.text)
            log(f"  {u}: HTTP {r.status_code}, {len(r.text)} bytes -> {path.name}; parser says apply={apply_url or '-'} easy={easy}")

    run_async("debug", work)
    return jsonify({"ok": True})


@app.post("/api/write-texts")
def write_texts():
    """Write the personalised texts for top contacts that have none."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        p = pipeline()
        step("Writing the personalised texts")
        n = p.write_personal_texts()
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)
        log(f"  {n} texts written")

    run_async("texts", work)
    return jsonify({"ok": True})



@app.get("/api/writing-queue")
def writing_queue():
    """Personal texts still to write, with everything a writer needs.
    Used by Claude through the MCP server when no API key is set."""
    limit = int(request.args.get("limit", 5))
    return jsonify(pipeline().writing_queue(limit=limit))


@app.post("/api/writing-save")
def writing_save():
    if STATE["running"]:
        return jsonify({"error": "a stage is running, try again in a moment"}), 409
    body = request.get_json(force=True) or {}
    p = pipeline()
    res = p.save_texts(body.get("items") or [])
    p.save_state()
    try:
        p.write_workbook(build=False)
    except Exception as exc:  # the texts are saved either way
        res["workbook"] = f"not refreshed: {exc}"
    res["still_waiting"] = p.texts_waiting()
    return jsonify(res)



@app.post("/api/writer-test")
def writer_test():
    """One personalised text, with the raw model answer in the log."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        import time as _t
        from src.writer import Writer
        from src.models import company_key
        from src.build_cv import CVBuilder
        p = pipeline()
        w = Writer(str(ROOT / "config"))
        log(f"  key present: {w.available}, model: {w.model}")
        c = next((c for c in p.contacts if c.priority == "top" and c.email), None)
        if not c:
            log("  no top contact to write for")
            return
        comp = p.companies.get(company_key(c.company))
        jobs = [j for j in p.jobs if company_key(j.company) == company_key(c.company)]
        job = max(jobs, key=lambda j: (j.pinned, j.score))
        variant, _ = CVBuilder.choose_variant(jobs)
        step(f"Writing one text for {c.full_name} ({comp.name})")
        t0 = _t.time()
        try:
            out = w.write(c, comp, job, variant)
            log(f"  took {_t.time() - t0:.1f}s, stop={getattr(w, 'last_stop', '')}, keys={list(out)}")
            log(f"  subject: {out.get('subject')}")
            log(f"  body: {(out.get('body') or '')[:300]}")
        except Exception as exc:  # noqa: BLE001
            log(f"  failed after {_t.time() - t0:.1f}s: {type(exc).__name__}: {exc}")
        raw = getattr(w, "last_raw", "")
        log(f"  raw answer ({len(raw)} chars): {raw[:400]!r}")

    run_async("writer test", work)
    return jsonify({"ok": True})


@app.post("/api/formats")
def formats():
    """RocketReach format for every company, rebuild every address."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        p = pipeline()
        step("Email formats from RocketReach")
        n = p.refresh_formats(only_overridden=False)
        log(f"  {n} formats changed")
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)

    run_async("formats", work)
    return jsonify({"ok": True})


@app.post("/api/drafts")
def make_drafts():
    """Create Gmail drafts for every READY contact, with the CV and the
    signature, filed under Jobs/<Company>. Never sends."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    from src.http import load_env
    from src.gmail import Gmail
    load_env()
    body = request.get_json(silent=True) or {}
    if not Gmail().available:
        return jsonify({"error": "Gmail is not connected yet. Open Setup, Keys, and fill in GMAIL_ADDRESS and GMAIL_APP_PASSWORD."}), 400
    p = pipeline()
    try:
        res = outbox.create_drafts(p, company=body.get("company", ""), include_contacted=bool(body.get("include_contacted")),
                                   ids=body.get("ids") or None)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502
    p.save_state()
    msg = f"{res['drafts_created']} drafts created in Gmail, each under Jobs/<Company>."
    if res["skipped"]:
        msg += " Left alone: " + "; ".join(res["skipped"]) + "."
    if res["without_cv"]:
        msg += " No CV file found for: " + ", ".join(res["without_cv"]) + "."
    log("Gmail drafts: " + msg)
    return jsonify({"ok": True, "message": msg, **res})


@app.get("/api/outreach")
def outreach_list():
    return jsonify(outbox.outreach_rows(pipeline()))


@app.post("/api/outreach/text")
def outreach_text():
    b = request.get_json(force=True) or {}
    p = pipeline()
    res = outbox.save_text(p, b.get("id", ""), b.get("subject", ""), b.get("body", ""))
    if res.get("error"):
        return jsonify(res), 400
    p.save_state()
    return jsonify(res)


@app.post("/api/outreach/send")
def outreach_send():
    """Send the emails ticked in the app. Only a person pressing the button
    reaches this: there is no assistant tool for sending."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    ids = (request.get_json(force=True) or {}).get("ids") or []
    if not ids:
        return jsonify({"error": "tick at least one row"}), 400
    p = pipeline()
    try:
        res = outbox.send_selected(p, ids)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502
    p.save_state()
    log(f"Sent {len(res['sent'])} emails ({res['sent_today']} of {res['daily_limit']} today)"
        + (f", {len(res['held_for_tomorrow'])} held for tomorrow" if res["held_for_tomorrow"] else "")
        + (f", {len(res['failed'])} failed" if res["failed"] else ""))
    return jsonify({"ok": True, **res})


@app.get("/api/gmail")
def gmail_state():
    from src.gmail import Gmail
    from src.http import load_env
    load_env()
    return jsonify({"connected": Gmail().available, **outbox.summary(pipeline())})


@app.post("/api/gmail/check")
def gmail_check():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    p = pipeline()
    try:
        res = outbox.check(p, notes=notes())
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502
    p.save_state()
    log(f"Gmail check: {res['newly_sent']} sent, {res['new_replies']} replies, {res['bounced']} bounced, "
        f"{len(res['possible_rejections'])} possible rejections, {len(res['possible_next_steps'])} possible next steps")
    return jsonify({"ok": True, **res})


@app.post("/api/gmail/rejected")
def gmail_rejected():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    company = (request.get_json(force=True) or {}).get("company", "").strip()
    if not company:
        return jsonify({"error": "which company?"}), 400
    p = pipeline()
    res = outbox.mark_rejected(p, company)
    if res.get("error"):
        return jsonify(res), 404
    p.save_state()
    log(f"Rejected: {res['company']} ({res['contacts_stopped']} contacts stopped, {res['emails_moved']} emails moved)")
    return jsonify({"ok": True, **res})


@app.get("/api/lookup-next")
def lookup_next():
    """The Chrome extension waits here for the next page to read. It opens
    the page as a background tab, so lookups never take over the screen."""
    from src.enrich import next_lookup
    return jsonify({"url": next_lookup(20)})


@app.post("/api/format-from-browser")
def format_from_browser():
    """The Chrome reader extension posts the Google results here."""
    from src.enrich import deliver_browser_answer
    body = request.get_json(silent=True) or {}
    key = (body.get("company") or "").strip()
    if key:
        deliver_browser_answer(key, body)
        log(f"    chrome: results received for {key} ({len(body.get('items') or [])} RocketReach links)")
        if body.get("captcha"):
            notes().add("info", "A website asked for a human check during an email format lookup. "
                                "The tab was left open in Chrome: solve it there and run the lookup again.",
                        key=f"captcha:{time.strftime('%Y-%m-%d %H')}")
    return jsonify({"ok": True})


@app.post("/api/format-test")
def format_test():
    """Show what the format parser sees for one domain, per query and engine."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(silent=True) or {}
    domain = body.get("domain") or "aircall.io"
    name = body.get("name") or domain.split(".")[0]
    queries = body.get("queries") or [
        f'rocketreach {name} email format',
        f'{name} email format rocketreach',
        f'"{domain}" email format',
        f'site:rocketreach.co {name} email format',
    ]
    engines = body.get("engines")

    def work():
        from src.company_about import AboutFetcher
        p = pipeline()
        e = p.enricher
        if engines:
            e.engines = engines
        step(f"Format test for {domain}")
        if body.get("real"):
            from src.models import Company
            fmt, src = e.find_email_format(Company(name=name, email_domain=domain))
            log(f"  RESULT {name}: {fmt or '-'} ({src or 'nothing'})")
            return
        for q in queries:
            e._blocks = {}
            pages = e._search_html(q)
            log(f"  {len(pages)} page(s) for: {q}")
            for i, html in enumerate(pages):
                (p.cache / f"format_test_{domain}_{i}.html").write_text(html, encoding="utf-8")
                for url, snip in e._snippets(html):
                    real = AboutFetcher._unwrap_result_link(url) or url
                    if "rocketreach" not in (real + " " + snip).lower():
                        continue
                    log(f"    {real[:100]}")
                    log(f"      {snip[:300]!r}")
                    log(f"      parser: {e._best_format_in_text(snip.lower()) or '-'}")

    run_async("format test", work)
    return jsonify({"ok": True})


@app.post("/api/clear-contacts")
def clear_contacts():
    for f in CONTACTS_DIR.glob("*.csv"):
        f.unlink()
    p = pipeline()
    p.contacts = []
    p.save_state()
    log("Contacts cleared.")
    return jsonify({"ok": True})


@app.post("/api/enrich")
def enrich():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    verify = bool((request.get_json(silent=True) or {}).get("verify", True))

    def work():
        p = pipeline()
        if not p.contacts:
            log("No contacts loaded yet. Import the Clay export first.")
            return
        p.enrich_contacts(verify=verify)
        p.save_state()
        p.write_workbook()
        log("Workbook updated")

    run_async("enrich", work)
    return jsonify({"ok": True})


@app.post("/api/workbook")
def workbook():
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409

    def work():
        p = pipeline()
        out = p.write_workbook()
        log(f"Workbook written: {out}")

    run_async("workbook", work)
    return jsonify({"ok": True})


# ------------------------------------------------------------------- setup

def _reload_pipeline() -> None:
    """The profile shapes every config file, so a saved profile means a
    fresh pipeline (state on disk is kept)."""
    if not STATE["running"]:
        STATE["pipeline"] = None


@app.get("/setup")
def setup_page():
    return Response(SETUP_PAGE, mimetype="text/html")


@app.get("/api/setup")
def setup_get():
    return jsonify({"profile": load_profile(ROOT / "config"),
                    "status": setup_api.status(ROOT / "config"),
                    "keys": setup_api.key_status(),
                    "role_menu": role_catalog.menu(ROOT / "config")})


@app.post("/api/setup/profile")
def setup_profile():
    """Save the form. Fields the form does not show (title patterns,
    contact titles, keywords, translations, examples) are kept, so what
    Claude wrote through the MCP server survives a save from the page."""
    body = request.get_json(force=True) or {}
    prof = load_profile(ROOT / "config")
    try:
        prof["candidate"].update(body.get("candidate") or {})
        if "cities" in body:
            prof["cities"] = body["cities"]
        if "roles" in body:
            # Roles come from the menu. Each one brings its department, its
            # title patterns and the people to contact. A role that is
            # already in the profile keeps what it has (Claude may have
            # refined it).
            old = {r["name"].lower(): r for r in prof["roles"]}
            roles = []
            for r in body["roles"]:
                name = (r.get("name") if isinstance(r, dict) else str(r)).strip()
                if not name or any(x["name"].lower() == name.lower() for x in roles):
                    continue
                entry = old.get(name.lower()) or role_catalog.role(name, ROOT / "config")
                if not entry:
                    return jsonify({"error": f"{name!r} is not in the role menu"}), 400
                roles.append(dict(entry))
            prof["roles"] = roles
        for sec in ("remote", "experience", "languages", "outreach"):
            if isinstance(body.get(sec), dict):
                prof[sec].update(body[sec])
        save_profile(prof, ROOT / "config")
        signature.write_file(prof, OUT_DIR)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    _reload_pipeline()
    return jsonify({"ok": True, "status": setup_api.status(ROOT / "config")})


@app.post("/api/setup/keys")
def setup_keys():
    body = request.get_json(force=True) or {}
    saved = setup_api.set_keys({k: str(v) for k, v in body.items()})
    _reload_pipeline()
    return jsonify({"saved": saved})   # names only, never values


@app.post("/api/setup/cv")
def setup_cv():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "no file"}), 400
    ext = Path(f.filename).suffix.lower()
    if ext not in (".pdf", ".txt", ".md"):
        return jsonify({"error": "the CV must be a PDF, .txt or .md file"}), 400
    dest = ROOT / "workspace" / f"my_cv{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    f.save(dest)
    prof = load_profile(ROOT / "config")
    prof["candidate"]["cv_file"] = f"workspace/my_cv{ext}"
    save_profile(prof, ROOT / "config")
    return jsonify({"ok": True, "cv_file": prof["candidate"]["cv_file"]})


@app.get("/api/setup/signature")
def setup_signature():
    """The signature as it will look, for the preview in the setup page."""
    prof = load_profile(ROOT / "config")
    pic = "/signature.jpg?t=%d" % signature.PICTURE.stat().st_mtime if signature.PICTURE.is_file() else ""
    return jsonify({"html": signature.as_html(prof, pic), "has_picture": bool(pic)})


@app.post("/api/setup/signature-picture")
def setup_signature_picture():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "no file"}), 400
    try:
        signature.save_picture(f.read())
        signature.write_file(load_profile(ROOT / "config"), OUT_DIR)
    except Exception as exc:
        return jsonify({"error": f"that file is not a picture I can read ({exc})"}), 400
    return jsonify({"ok": True})


@app.get("/signature.jpg")
def signature_jpg():
    if not signature.PICTURE.is_file():
        return ("", 404)
    return send_file(signature.PICTURE, mimetype="image/jpeg")



@app.post("/api/discover")
def discover():
    """Every run does two things: looks for new companies hiring for the
    user's roles in their cities, and re-checks the companies already known
    for new roles."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    st = setup_api.status(ROOT / "config")
    if not st["roles"] or not st["cities"]:
        return jsonify({"error": "add at least one role and one city in Setup first"}), 400
    body = request.get_json(silent=True) or {}
    days = int(body.get("days", 14))
    limit = min(int(body.get("limit", 150)), 400)

    def work():
        p = pipeline()
        step(f"Searching open roles: {', '.join(st['roles'])} in {', '.join(st['cities'])}")
        before = {c.name for c in p.companies.values()}
        from src.models import company_key
        # the companies you were already following: those with a kept role
        following = {company_key(j.company) for j in p.jobs if j.passed} & set(p.companies)
        n = p.discover(days=days, limit=limit)
        log(f"  {n} new postings read")
        if following:
            step(f"Checking the {len(following)} companies you already follow for new roles")
            try:
                p.expand_companies(only=following)
            except Exception as exc:  # one bad careers page must not stop the run
                log(f"  could not re-check every company: {exc}")
        step("Scoring the jobs")
        p.filter_jobs()
        p.save_state()
        step("CV per company")
        p.build_cvs()
        step("Company website and email format")
        p.enrich_company_facts()
        p.save_state()
        step("Finding people through Clay")
        n = p.find_people(only_missing=True)
        log(f"  {n} people found")
        p.save_state()
        step("Workbook")
        p.write_workbook(build=False)
        new = sorted({c.name for c in p.companies.values()} - before)
        if new:
            notes().add("jobs", f"{len(new)} new compan{'ies' if len(new) > 1 else 'y'} with a role for you: {', '.join(new[:12])}{'...' if len(new) > 12 else ''}.")
        else:
            notes().add("jobs", "Searched again: no new companies this time.")

    run_async("discover", work)
    return jsonify({"ok": True})



@app.post("/api/open-folder")
def open_folder():
    """Show one of the app's folders in Finder / Explorer."""
    which = (request.get_json(silent=True) or {}).get("which", "workspace")
    p = pipeline()
    target = {"cvs": Path(p.paths["cv_dir"]), "contacts": CONTACTS_DIR, "workspace": OUT_DIR}.get(which, OUT_DIR)
    target.mkdir(parents=True, exist_ok=True)
    import subprocess
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        elif os.name == "nt":
            os.startfile(str(target))  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception as exc:
        return jsonify({"error": str(exc), "path": str(target)}), 500
    return jsonify({"ok": True, "path": str(target)})


@app.post("/api/quit")
def quit_app():
    """Stops the app, also in the middle of a run: what was found so far is saved."""
    try:
        pipeline().save_state()
    except Exception:
        pass

    def go():
        import time
        time.sleep(0.4)
        try:
            (ROOT / ".app.pid").unlink()
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=go, daemon=True).start()
    return jsonify({"ok": True})



# ------------------------------------------------------- dashboard, stages

def notes():
    from src.notify import Notifications
    return Notifications(pipeline().cache)


@app.get("/api/dashboard")
def dashboard():
    d = outbox.dashboard(pipeline())
    d["notifications"] = notes().open()[:40]
    return jsonify(d)


@app.post("/api/stage")
def set_stage():
    """Move a company's application to another step (Applied, Interview,
    Business case, Offer, Rejected...)."""
    if STATE["running"]:
        return jsonify({"error": "already running"}), 409
    body = request.get_json(force=True) or {}
    p = pipeline()
    res = outbox.set_stage(p, body.get("company", ""), body.get("stage", ""), body.get("note", ""))
    if res.get("error"):
        return jsonify(res), 400
    p.save_state()
    if body.get("notification"):
        notes().dismiss(int(body["notification"]))
    return jsonify({"ok": True, **res})


@app.post("/api/notifications/dismiss")
def notifications_dismiss():
    ident = (request.get_json(silent=True) or {}).get("id")
    notes().dismiss(int(ident) if ident else None)
    return jsonify({"ok": True})


@app.post("/api/notify")
def notify_add():
    """A notification from Claude (through the MCP server)."""
    b = request.get_json(force=True) or {}
    if not (b.get("text") or "").strip():
        return jsonify({"error": "empty"}), 400
    notes().add(b.get("kind") or "info", b["text"].strip()[:500], company=b.get("company", ""),
                suggest_stage=b.get("suggest_stage", ""), source="claude")
    return jsonify({"ok": True})


@app.get("/api/mail")
def company_mail():
    """Recent emails exchanged with one company, for reading the thread."""
    try:
        return jsonify(outbox.company_mail(pipeline(), request.args.get("company", "")))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


def _on_start() -> None:
    """Once, a few seconds after the app is up: open the assistant, look in
    Gmail for what changed, and let Claude read the threads if it can."""
    import shutil, subprocess, time
    time.sleep(1.5)
    if os.environ.get("EB_OPEN_BROWSER"):
        try:
            webbrowser.open(f"http://127.0.0.1:{_port()}")
        except Exception:
            pass
    time.sleep(1.5)
    try:
        cfg = load_config(ROOT / "config", "settings").get("assistant") or {}
    except Exception:
        cfg = {}
    if os.environ.get("EB_NO_AUTOSTART"):
        return
    which = str(cfg.get("open_on_start") or "none").lower()
    names = {"claude": "Claude", "chatgpt": "ChatGPT"}
    if which in names and sys.platform == "darwin":
        try:
            subprocess.Popen(["open", "-g", "-a", names[which]], stderr=subprocess.DEVNULL)
        except Exception:
            pass
    if not setup_api.status(ROOT / "config")["ready"]:
        return
    from src.gmail import Gmail
    if cfg.get("check_on_start", True) and Gmail().available and not STATE["running"]:
        try:
            p = pipeline()
            res = outbox.check(p, notes=notes())
            p.save_state()
            log(f"Start-up Gmail check: {res['newly_sent']} sent, {res['new_replies']} replies, {res['bounced']} bounced, "
                f"{len(res['possible_rejections'])} possible rejections, {len(res['possible_next_steps'])} possible next steps")
        except Exception as exc:
            log(f"Start-up Gmail check failed: {exc}")
    if not (cfg.get("claude_check_on_start", True) and Gmail().available):
        return
    # Let the assistant read the threads and update the stages, unattended.
    # Claude Code if it is installed, otherwise Codex (ChatGPT's local agent).
    prompt = "Run the check-job-status procedure for Employment Blaster (see AGENTS.md)."
    order = ["codex", "claude"] if which == "chatgpt" else ["claude", "codex"]
    for name in order:
        cli = shutil.which(name)
        if not cli:
            continue
        cmd = [cli, "-p", prompt, "--allowedTools", "mcp__employment-blaster"] if name == "claude" else [cli, "exec", prompt]
        try:
            subprocess.Popen(cmd, cwd=str(ROOT), stdout=open(ROOT / ".claude-check.log", "ab"),
                             stderr=subprocess.STDOUT, start_new_session=True)
            log(f"{'Claude' if name == 'claude' else 'ChatGPT (Codex)'} is reading the email threads in the background.")
        except Exception as exc:
            log(f"Could not start {name} for the status check: {exc}")
        break


@app.post("/api/restart")
def restart():
    """Reload the server so code changes take effect. A helper process
    waits until this one has exited (and released the port), then starts
    app.py again with the same arguments. The page reconnects by itself."""
    if STATE["running"]:
        return jsonify({"error": "a stage is running"}), 409
    log("Restarting to load the latest code…")
    os.environ.pop("EB_OPEN_BROWSER", None)   # the open page reloads itself
    import os, subprocess

    def go():
        import time; time.sleep(0.6)
        ppid = os.getpid()
        helper = (
            "import os, sys, time\n"
            f"while True:\n"
            f"    try: os.kill({ppid}, 0)\n"
            f"    except OSError: break\n"
            f"    time.sleep(0.2)\n"
            f"time.sleep(0.3)\n"
            f"os.chdir({str(ROOT)!r})\n"
            f"os.execv({sys.executable!r}, {[sys.executable] + sys.argv!r})\n"
        )
        logf = open(ROOT / ".app.log", "ab")
        subprocess.Popen([sys.executable, "-c", helper], close_fds=True, start_new_session=True,
                         stdout=logf, stderr=subprocess.STDOUT, cwd=str(ROOT))
        time.sleep(0.3)
        os._exit(0)

    threading.Thread(target=go, daemon=True).start()
    return jsonify({"ok": True})


@app.post("/api/reset")
def reset():
    cache = OUT_DIR / ".cache" / "state.json"
    if cache.exists():
        cache.unlink()
    STATE["pipeline"] = None
    log("Cleared. Previous run forgotten.")
    return jsonify({"ok": True})


@app.get("/download/<path:name>")
def download(name):
    f = OUT_DIR / name
    if not f.exists():
        return "not found", 404
    return send_file(f, as_attachment=True)


@app.get("/api/jobs")
def jobs():
    p = pipeline()
    return jsonify({
        "passed": [{"company": j.company, "title": j.title, "score": j.score,
                    "cluster": j.cluster, "url": j.url} for j in p.jobs],
        "rejected": [{"company": j.company, "title": j.title,
                      "reason": j.reject_reason} for j in p.rejected],
    })


PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="color-scheme" content="light only"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Employment Blaster</title>
<style>
:root{
  --bg:#faf9f7; --panel:#fff; --ink:#1a1a1a; --muted:#6b6b6b; --line:#e4e1dc;
  --accent:#c4502a; --accent-soft:#fdf1ec; --ok:#2d6a4f; --warn:#9a6700;
  --mono:ui-monospace,"SF Mono",Menlo,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 16px 64px}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:25px;margin:0;letter-spacing:-.02em}
.sub{color:var(--muted);font-size:13px}
.grid{display:grid;grid-template-columns:1.15fr .85fr;gap:18px}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.09em;
  color:var(--muted);margin:0 0 12px;font-weight:600}
textarea{width:100%;min-height:148px;resize:vertical;padding:12px;border-radius:9px;
  border:1px solid var(--line);background:var(--bg);color:var(--ink);
  font:13px/1.6 var(--mono)}
textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
.row{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin-top:12px}
button{font:inherit;font-size:14px;padding:9px 16px;border-radius:8px;cursor:pointer;
  border:1px solid var(--line);background:var(--panel);color:var(--ink);transition:.12s}
button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:550}
button.primary:hover:not(:disabled){opacity:.88;color:#fff}
button:disabled{opacity:.4;cursor:not-allowed}
label.chk{display:inline-flex;gap:6px;align-items:center;font-size:13px;color:var(--muted);
  cursor:pointer;user-select:none}
.steps{display:flex;flex-direction:column;gap:9px}
.step{display:flex;gap:11px;align-items:flex-start;padding:11px 12px;border-radius:9px;
  border:1px solid var(--line);background:var(--bg)}
.step .n{width:21px;height:21px;border-radius:50%;background:var(--line);color:var(--ink);
  display:grid;place-items:center;font-size:11px;font-weight:650;flex:none;margin-top:1px}
.step.done .n{background:var(--ok);color:#fff}
.step.active .n{background:var(--accent);color:#fff}
.step .t{font-size:13.5px;font-weight:550}
.step .d{font-size:12.5px;color:var(--muted);margin-top:2px}
.step .body{flex:1;min-width:0}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:9px;margin-bottom:14px}
.stat{background:var(--bg);border:1px solid var(--line);border-radius:9px;
  padding:10px 11px;text-align:center}
.stat b{display:block;font-size:21px;line-height:1.25;font-variant-numeric:tabular-nums}
.stat span{font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.055em}
#log{background:#141317;color:#d8d4cd;border-radius:9px;padding:13px;height:calc(100vh - 140px);
  overflow:auto;font:12px/1.65 var(--mono);white-space:pre-wrap;word-break:break-word}
.checks{display:flex;flex-direction:column;gap:6px;margin-top:4px}
.chk-row{display:flex;gap:10px;align-items:center;font-size:13.5px;padding:7px 10px;
  border-radius:8px;background:var(--bg);border:1px solid var(--line)}
.chk-row .ic{width:20px;height:20px;border-radius:50%;display:grid;place-items:center;
  font-size:12px;font-weight:700;flex:none;background:var(--line);color:var(--muted)}
.chk-row.done .ic{background:var(--ok);color:#fff}
.chk-row.failed .ic{background:#c0392b;color:#fff}
.chk-row.running .ic{background:var(--accent);color:#fff;animation:pulse 1.1s infinite}
.chk-row .err{font-size:12px;color:#c0392b;margin-left:auto}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.45}}
header .tools{margin-left:auto;display:flex;gap:8px}
header .tools a{font-size:13px;text-decoration:none;color:var(--ink);border:1px solid var(--line);
  padding:7px 13px;border-radius:8px;background:var(--panel)}
header .tools a:hover{border-color:var(--accent);color:var(--accent)}
#log .err{color:#ff9b8a}
#log .ok{color:#8fd9ae}
#log .warn{color:#e9c46a}
.files{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.files a{font-size:13px;text-decoration:none;color:var(--accent);border:1px solid var(--line);
  padding:7px 12px;border-radius:8px;background:var(--bg)}
.files a:hover{border-color:var(--accent)}
.files a.off{opacity:.35;pointer-events:none;color:var(--muted)}
details{margin-top:12px}
details.card{margin-top:18px}
details.card > summary{list-style:none}
details.card > summary::-webkit-details-marker{display:none}
summary{cursor:pointer;font-size:13px;color:var(--muted)}
.hint{font-size:12.5px;color:var(--muted);margin-top:9px;line-height:1.5}
.pill{display:inline-block;background:var(--accent-soft);color:var(--accent);
  padding:2px 8px;border-radius:99px;font-size:11px;font-weight:600;margin-left:7px}
.companies{font:12px/1.7 var(--mono);color:var(--muted);max-height:120px;overflow:auto;
  margin-top:9px}
table.pend{width:100%;border-collapse:collapse;font-size:13px;margin-top:4px}
table.pend th{text-align:left;font-size:10.5px;text-transform:uppercase;
  letter-spacing:.055em;color:var(--muted);font-weight:600;padding:5px 8px;
  border-bottom:1px solid var(--line)}
table.pend td{padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
table.pend tr:last-child td{border-bottom:none}
table.pend td.num{text-align:right;font-variant-numeric:tabular-nums;color:var(--muted);
  width:1%;white-space:nowrap}
table.pend .dom{font:11.5px var(--mono);color:var(--muted)}
table.pend td.edit{cursor:text;border-bottom:1px dashed var(--line)}
table.pend td.edit:hover{color:var(--accent)}
.tick{color:var(--ok);font-weight:600}
.scroll{max-height:290px;overflow:auto;border:1px solid var(--line);border-radius:9px}
.drop{border:1.5px dashed var(--line);border-radius:10px;padding:20px;text-align:center;
  color:var(--muted);font-size:13.5px;cursor:pointer;transition:.12s;background:var(--bg)}
.drop:hover,.drop.over{border-color:var(--accent);color:var(--accent);
  background:var(--accent-soft)}
.cols{font:12px/1.9 var(--mono);background:var(--bg);border:1px solid var(--line);
  border-radius:8px;padding:11px 13px;margin-top:10px;color:var(--ink)}
.cols b{color:var(--accent)}
.empty{color:var(--muted);font-size:13px;padding:14px 2px}
table.pend tr.miss td{background:#fff4e8}
table.pend .src{font-size:10.5px;color:var(--muted);margin-left:4px}
table.pend td.dom a{color:var(--accent);text-decoration:none}
table.pend td.dom a:hover{text-decoration:underline}
table.pend button.mini{font-size:12px;padding:3px 9px}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.45);display:grid;place-items:center;z-index:9}
.modal-box{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:20px;width:min(520px,92vw)}
.modal-box h3{margin:0 0 12px;font-size:16px}
.modal-box label{display:block;font-size:12.5px;color:var(--muted);margin-top:10px}
.modal-box input{display:block;width:100%;margin-top:4px;padding:8px 10px;border-radius:8px;border:1px solid var(--line);
  background:var(--bg);color:var(--ink);font:13px var(--mono)}
  .boxlabel { display:block; font-weight:600; margin:10px 0 4px; font-size:13px; }
  .boxlabel .hint { font-weight:400; color:#777; font-size:12px; }
  textarea.small { min-height:64px; height:64px; }
</style></head><body>
<div class="wrap">
  <header>
    <h1>Employment Blaster</h1>
    <span class="sub">find the jobs, reach the people</span>
    <span id="badge" class="pill" style="display:none"></span>
    <div class="tools">
      <a href="/setup">Setup</a>
      <a href="#" id="b-discover" title="Finds new companies hiring for your roles in your cities, and checks the companies you already have for new roles">Find jobs for my profile</a>
      <a href="/logs" target="_blank">Logs</a>
      <a href="#" id="b-restart">Reload app</a>
      <a href="#" id="b-quit" title="Stop Employment Blaster">Quit</a>
    </div>
  </header>

  <div class="stats">
    <div class="stat"><b id="s-companies">0</b><span>Companies</span></div>
    <div class="stat"><b id="s-jobs">0</b><span>Roles kept</span></div>
    <div class="stat"><b id="s-rejected">0</b><span>Filtered out</span></div>
    <div class="stat"><b id="s-contacts">0</b><span>Contacts</span></div>
  </div>

  <div class="card" style="margin-bottom:18px">
    <h2>Notifications <a href="#" id="n-clear" style="float:right;text-transform:none;letter-spacing:0;font-weight:400">clear all</a></h2>
    <div id="notes"><div class="empty">Nothing new.</div></div>
  </div>

  <div class="card" style="margin-bottom:18px">
    <h2>Applications</h2>
    <div id="funnel" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px"></div>
    <div style="overflow:auto"><table id="apps" style="width:100%;border-collapse:collapse;font-size:13.5px"></table></div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Add companies and jobs</h2>
      <label class="boxlabel">Company websites <span class="hint">home page or any page of the site: it is cut to the root domain, the careers section is read, every open role is saved and the closest one gets the CV</span></label>
      <textarea id="sites" class="small" spellcheck="false" placeholder="https://example-company.com"></textarea>
      <label class="boxlabel">LinkedIn job links</label>
      <textarea id="links" class="small" spellcheck="false" placeholder="https://www.linkedin.com/jobs/view/4298765432"></textarea>
      <label class="boxlabel">Other job postings <span class="hint">YC Work at a Startup, Ashby, Greenhouse, Personio, JOIN, a /careers/&lt;role&gt; page...</span></label>
      <textarea id="others" class="small" spellcheck="false" placeholder="https://jobs.ashbyhq.com/company/1234-abcd"></textarea>
      <div class="row">
        <button class="primary" id="b-collect">Collect</button>
        <label class="chk"><input type="checkbox" id="expand"> also pull every other role at the company</label>
      </div>
      <div class="companies" id="company-list"></div>
    </div>

    <div class="card">
      <h2>What is happening <span id="stage-pill" class="pill" style="display:none"></span></h2>
      <div class="checks" id="checks"><div class="empty">Nothing running. Paste a link and press Collect.</div></div>
      <p class="hint" id="next-hint"></p>
    </div>
  </div>

  <div class="card" style="margin-top:18px">
    <h2>Outreach <span id="o-count" class="pill"></span></h2>
    <div style="font-size:13.5px;color:var(--muted);margin-bottom:10px">Tick the people you want to write to. Click a row to read or change the email. Nothing goes out unless you tick it and press Send. The app sends at most <b id="o-limit" style="color:var(--ink)">20</b> emails a day.</div>
    <div class="row" style="margin:0 0 10px">
      <button id="o-send" class="primary">Send selected</button>
      <button id="o-draft" title="Puts the selected emails in your Gmail Drafts instead of sending">Make Gmail drafts of selected</button>
      <label class="chk"><input type="checkbox" id="o-all"> select all ready</label>
      <label class="chk"><input type="checkbox" id="o-done"> show sent and skipped</label>
    </div>
    <div style="overflow:auto;max-height:520px"><table id="o-table" style="width:100%;border-collapse:collapse;font-size:13.5px"></table></div>
  </div>

  <div class="card" style="margin-top:18px">
    <h2>Gmail</h2>
    <div id="gm-line" style="font-size:13.5px;color:var(--muted)"></div>
    <div class="row">
      <button id="b-gcheck" title="Looks in your Gmail for drafts you sent, replies, bounces and mail that reads like a rejection">Check sent, replies and rejections</button>
      <select id="gm-company" style="padding:9px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font:inherit;font-size:14px"></select>
      <button id="b-reject" title="Stops outreach to this company and moves its mail to Jobs Rejected/Company">Mark as rejected</button>
    </div>
    <div id="gm-possible" style="margin-top:10px;font-size:13.5px"></div>
  </div>

  <div class="card" style="margin-top:18px">
    <h2>Your files</h2>
    <div style="font-size:13.5px;color:var(--muted)">Everything the app produces is in the <b style="color:var(--ink)">workspace</b> folder inside the app folder.
      One CV is built per company, aimed at the role that matched best, in <b style="color:var(--ink)">CVs / company name</b>.
      Contact lists you export yourself (CSV) go in <b style="color:var(--ink)">contacts</b>.</div>
    <div class="row">
      <button onclick="openFolder('cvs')">Open the CVs folder</button>
      <button onclick="openFolder('contacts')">Open the contacts CSV folder</button>
      <button onclick="openFolder('workspace')">Open the workspace (workbook, signature)</button>
    </div>
  </div>

  <details class="card" style="margin-top:18px" id="details-box">
    <summary style="font-size:12px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);font-weight:600;cursor:pointer">
      Details and fixes <span id="pend-count" class="pill"></span>
    </summary>
    <div class="row" style="margin-top:12px;margin-bottom:10px">
      <button id="b-relookup" title="Re-read the postings, rescore, rebuild CVs, look up what is still missing">Look up again</button>
      <button id="b-people" title="Ask Clay's API for the people at every company that has none yet">Find people</button>
      <button id="b-copy-dom">Copy domains</button>
      <button id="b-copy-names">Copy company names</button>
      <button id="b-copy-titles">Copy roles for Clay</button>
    </div>
    <div class="scroll"><table class="pend" id="pend-table"></table></div>
    <p class="hint">Rows in orange still miss a website or an email format. <b>Edit</b> lets you type them
    (a typed value is never overwritten), <b>Accept</b> takes the suggested site, <b>Retry</b> looks the
    company up again, <b>People</b> pulls its people through Clay again.</p>
    <div class="grid" style="margin-top:14px">
      <div>
        <h2 style="font-size:12px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);font-weight:600">Clay export, fallback</h2>
        <div class="drop" id="drop">
          Drop a Clay CSV here, or click to choose<br>
          <span style="font-size:12px;opacity:.75">Only needed if the API found nobody for a company</span>
        </div>
        <input type="file" id="file" accept=".csv,.tsv" multiple hidden>
        <details><summary>Loaded files</summary>
          <div class="companies" id="csv-list"></div>
          <div class="row"><button id="b-clear-contacts">Remove all contacts</button></div>
        </details>
      </div>
      <div>
        <h2 style="font-size:12px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);font-weight:600">Start over</h2>
        <div class="row" style="margin-top:4px"><button id="b-reset">Forget the last run</button></div>
        <p class="hint">Clears collected jobs and contacts here. The CV folder is untouched.</p>
      </div>
    </div>
  </details>
</div>

<div id="modal" class="modal" style="display:none">
  <div class="modal-box">
    <h3 id="m-title">Edit company</h3>
    <label>Website domain<input id="m-domain" placeholder="almedia.co"></label>
    <label>Email format <a id="m-google" href="#" target="_blank" rel="noopener" style="font-weight:normal;margin-left:8px">check on RocketReach (Google)</a>
      <select id="m-format-pick">
        <option value="">pick the RocketReach pattern…</option>
        <option value="{first}.{last}">[first].[last]  (jane.doe@)</option>
        <option value="{first}">[first]  (jane@)</option>
        <option value="{f}{last}">[first_initial][last]  (jdoe@)</option>
        <option value="{f}.{last}">[first_initial].[last]  (j.doe@)</option>
        <option value="{first}{last}">[first][last]  (janedoe@)</option>
        <option value="{first}.{l}">[first].[last_initial]  (jane.d@)</option>
        <option value="{first}{l}">[first][last_initial]  (janed@)</option>
        <option value="{first}_{last}">[first]_[last]  (jane_doe@)</option>
        <option value="{first}-{last}">[first]-[last]  (jane-doe@)</option>
        <option value="{last}.{first}">[last].[first]  (doe.jane@)</option>
        <option value="{last}{first}">[last][first]  (doejane@)</option>
        <option value="{last}">[last]  (doe@)</option>
        <option value="{f}{l}">[first_initial][last_initial]  (jd@)</option>
      </select>
      <input id="m-format" placeholder="or type it: first.last, jane.doe@, [first]. [last], {f}{last}…"></label>
    <label>LinkedIn company page<input id="m-linkedin" placeholder="https://www.linkedin.com/company/…"></label>
    <div class="row" style="justify-content:flex-end">
      <button id="m-cancel">Cancel</button>
      <button class="primary" id="m-save">Save and continue</button>
    </div>
    <p class="hint">Saving a domain runs the RocketReach lookup for this company. Saving a format
    (picked or typed in any spelling) rebuilds every address of its Clay contacts, checks each one with
    the mail server, and writes the missing texts. Both are marked manual and never overwritten.</p>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
let busy = false;
document.addEventListener('DOMContentLoaded', () => {
  $('m-format-pick').addEventListener('change', () => { if ($('m-format-pick').value) $('m-format').value = $('m-format-pick').value; });
});

function setBusy(b, stage){
  busy = b;
  document.querySelectorAll('button').forEach(x => x.disabled = b);
  const badge = $('badge');
  badge.style.display = b ? 'inline-block' : 'none';
  badge.textContent = stage ? stage + ' running…' : '';
}

function renderChecks(steps, running, s){
  const box = $('checks');
  if(!steps.length){
    box.innerHTML = '<div class="empty">Nothing running. Paste a link and press Collect.</div>';
  } else {
    box.innerHTML = steps.map(st => {
      const ic = st.state === 'done' ? '✓' : st.state === 'failed' ? '!' : '…';
      const err = st.error ? `<span class="err">${esc(st.error).slice(0,80)}</span>` : '';
      return `<div class="chk-row ${st.state}"><span class="ic">${ic}</span><span>${esc(st.label)}</span>${err}</div>`;
    }).join('');
  }
  const hint = $('next-hint');
  if(running) hint.textContent = '';
  else if(s.jobs && !s.contacts) hint.textContent = 'No people yet: open Details and fixes, check the rows in orange, then Find people.';
  else if(s.contacts && s.to_write && !s.writer_key) hint.textContent = s.to_write + ' personal emails are waiting. No API key is set, so ask Claude: "write my outreach".';
  else if(s.contacts) hint.textContent = 'Next: tick the people under Outreach and press Send, or make Gmail drafts of them.';
  else hint.textContent = '';
}

async function refresh(){
  const s = await (await fetch('/api/status')).json();
  setBusy(s.running, s.stage);
  $('s-companies').textContent = s.companies;
  $('s-jobs').textContent = s.jobs;
  $('s-rejected').textContent = s.rejected;
  $('s-contacts').textContent = s.contacts;
  renderChecks(s.steps || [], s.running, s);
  $('company-list').textContent = s.company_names.length ? s.company_names.join(' · ') : '';
  const sel = $('gm-company'); if(sel && sel.options.length !== s.company_names.length + 1){ const cur = sel.value; sel.innerHTML = '<option value="">Company…</option>' + s.company_names.map(n => `<option>${esc(n)}</option>`).join(''); sel.value = cur; }
  $('csv-list').textContent = s.contact_csvs.length ? s.contact_csvs.join(' · ') : 'none yet';
  await refreshPending();
}

let PENDING = {pending: [], done: []};
let TITLES = [];
fetch('/api/clay-titles').then(r => r.json()).then(t => { TITLES = t; });

async function refreshPending(){
  PENDING = await (await fetch('/api/pending')).json();
  const t = $('pend-table');
  const n = PENDING.pending.length;
  const miss = [...PENDING.pending, ...PENDING.done].filter(c => !c.domain || !c.format).length;
  $('pend-count').textContent = miss ? miss + ' need a hand' : (n ? n + ' without people' : '');
  $('pend-count').style.display = (miss || n) ? 'inline-block' : 'none';
  if(miss && !busy) $('details-box').open = true;
  if(!PENDING.pending.length && !PENDING.done.length){
    t.innerHTML = '<tr><td class="empty">Collect a job first.</td></tr>';
    return;
  }
  let html = '<tr><th>Company</th><th>Domain</th><th>Email format</th><th class="num">Roles</th><th class="num">People</th><th></th></tr>';
  const row = (c, done) => {
    const miss = !c.domain || !c.format;
    const src = c.source ? `<span class="src">${esc(c.source)}</span>` : '';
    return `<tr class="${miss ? 'miss' : ''}" style="${done ? 'opacity:.6' : ''}">`
      + `<td>${esc(c.name)}${done ? ' <span class="tick">✓</span>' : ''}</td>`
      + `<td class="dom">${c.domain
            ? `<a href="https://${esc(c.domain)}" target="_blank" rel="noopener" title="open the site">${esc(c.domain)}</a>${src}`
            : (c.candidate
            ? `suggested: <a href="https://${esc(c.candidate)}" target="_blank" rel="noopener" title="open the site to check">${esc(c.candidate)}</a> <button class="mini" data-accept="${esc(c.name)}" data-domain="${esc(c.candidate)}">Accept</button>`
            : 'missing')}</td>`
      + `<td class="dom">${esc(c.format || 'missing')}</td>`
      + `<td class="num">${c.roles}</td><td class="num">${done ? c.contacts : '—'}</td>`
      + `<td><button class="mini" data-edit="${esc(c.name)}">Edit</button> `
      + `<button class="mini" data-retry="${esc(c.name)}" title="look this company up again">Retry</button> `
      + `<button class="mini" data-people="${esc(c.name)}" title="pull this company's people through Clay again">People</button></td></tr>`;
  };
  const order = [...PENDING.pending].sort((a, b) => (!a.domain || !a.format ? 0 : 1) - (!b.domain || !b.format ? 0 : 1));
  for(const c of order) html += row(c, false);
  for(const c of PENDING.done) html += row(c, true);
  t.innerHTML = html;
  t.querySelectorAll('button[data-edit]').forEach(b => b.onclick = () => openEdit(b.dataset.edit));
  t.querySelectorAll('button[data-people]').forEach(b => b.onclick = () => post('/api/people', {company: b.dataset.people}));
  t.querySelectorAll('button[data-accept]').forEach(b => b.onclick = () => post('/api/company', {company: b.dataset.accept, domain: b.dataset.domain}));
  t.querySelectorAll('button[data-retry]').forEach(b => b.onclick = () => post('/api/relookup', {company: b.dataset.retry}));
}

let EDITING = '';
function openEdit(name){
  const c = [...PENDING.pending, ...PENDING.done].find(x => x.name === name);
  if(!c) return;
  EDITING = name;
  $('m-title').textContent = 'Edit ' + name;
  $('m-domain').value = c.domain || '';
  $('m-format').value = c.format || '';
  $('m-google').href = 'https://www.google.com/search?q=' + encodeURIComponent('rocketreach ' + c.name + ' email format');
  $('m-format-pick').value = [...$('m-format-pick').options].some(o => o.value === (c.format || '')) ? (c.format || '') : '';
  $('m-linkedin').value = c.linkedin || '';
  $('modal').style.display = 'grid';
  $('m-domain').focus();
}
$('m-cancel').onclick = () => $('modal').style.display = 'none';
$('m-save').onclick = async () => {
  const body = {company: EDITING, domain: $('m-domain').value, format: $('m-format').value, linkedin: $('m-linkedin').value};
  $('modal').style.display = 'none';
  await post('/api/company', body);
};

function esc(x){ return String(x ?? '').replace(/[&<>"]/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m])); }

async function copyText(text, btn){
  try { await navigator.clipboard.writeText(text); }
  catch { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); }
  const was = btn.textContent; btn.textContent = 'Copied'; setTimeout(() => btn.textContent = was, 1300);
}
$('b-copy-dom').onclick = e => copyText(PENDING.pending.map(c => c.domain).filter(Boolean).join(', '), e.target);
$('b-copy-names').onclick = e => copyText(PENDING.pending.map(c => c.name).join(', '), e.target);
$('b-copy-titles').onclick = e => copyText(TITLES.join(', '), e.target);

const drop = $('drop'), fileInput = $('file');
drop.onclick = () => fileInput.click();
drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
drop.ondragleave = () => drop.classList.remove('over');
drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); sendFiles(e.dataTransfer.files); };
fileInput.onchange = () => sendFiles(fileInput.files);

async function sendFiles(list){
  if(!list || !list.length || busy) return;
  const fd = new FormData();
  for(const f of list) fd.append('files', f);
  setBusy(true, 'import');
  const r = await fetch('/api/upload', {method:'POST', body: fd});
  if(!r.ok){ alert((await r.json()).error || r.statusText); setBusy(false, ''); }
  fileInput.value = '';
  setTimeout(refresh, 400);
}

async function post(url, body){
  if(busy) return;
  setBusy(true, '');
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body || {})});
  if(!r.ok){ alert((await r.json()).error || r.statusText); setBusy(false,''); }
  setTimeout(refresh, 400);
}

async function gmail(){
  const g = await (await fetch('/api/gmail')).json();
  $('gm-line').innerHTML = g.connected
    ? `Connected. ${g.ready} ready to draft · ${g.drafted} drafts waiting for you to send · ${g.sent} sent · ${g.replied} replied · ${g.bounced} bounced` +
      (g.rejected_companies.length ? ` · rejected: ${g.rejected_companies.map(esc).join(', ')}` : '') +
      `<br>Drafts and sent mail are filed under the Gmail label <b style="color:var(--ink)">Jobs / Company</b>. A rejected company moves to <b style="color:var(--ink)">Jobs Rejected / Company</b>. Emails go out only when you tick them under Outreach and press Send.`
    : 'Not connected. Open <a href="/setup">Setup</a>, Keys, and add your Gmail address and an app password. The app then creates drafts, files them per company and tracks replies.';
  $('gm-possible').innerHTML = (g.possible_rejections || []).map(r =>
    `<div style="border:1px solid var(--line);border-radius:8px;padding:9px 11px;margin-bottom:6px">Looks like a rejection from <b>${esc(r.company)}</b>: ${esc(r.subject)}<br><span style="color:var(--muted)">${esc(r.excerpt)}</span><br><button style="margin-top:6px" onclick="reject('${esc(r.company).replace(/'/g, "\\'")}')">Yes, mark ${esc(r.company)} as rejected</button></div>`).join('');
}
async function reject(company){
  if(!company) return;
  const r = await (await fetch('/api/gmail/rejected', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({company})})).json();
  alert(r.error || `${r.company} marked as rejected. ${r.contacts_stopped} contacts stopped, ${r.emails_moved} emails moved to "${r.emails_moved_to}". ${r.note || ''}`);
  gmail();
}
$('b-reject').onclick = () => reject($('gm-company').value);
$('b-gcheck').onclick = async () => {
  $('b-gcheck').disabled = true; $('b-gcheck').textContent = 'Checking Gmail…';
  try {
    const r = await (await fetch('/api/gmail/check', {method: 'POST'})).json();
    alert(r.error || `${r.newly_sent} newly sent, ${r.new_replies} new replies, ${r.bounced} bounced, ${r.possible_rejections.length} possible rejections.`);
  } finally { $('b-gcheck').disabled = false; $('b-gcheck').textContent = 'Check sent, replies and rejections'; gmail(); }
};
gmail();
const KIND = {reply:'Reply', sent:'Sent', bounce:'Bounced', rejection:'Rejection?', interview:'Interview?', case:'Business case?', offer:'Offer?', jobs:'Jobs', info:'Note'};
async function dash(){
  const d = await (await fetch('/api/dashboard')).json();
  $('funnel').innerHTML = d.stages.map(st => `<div class="stat" style="flex:1;min-width:92px"><b>${d.counts[st]||0}</b><span>${esc(st)}</span></div>`).join('');
  $('notes').innerHTML = d.notifications.length ? d.notifications.map(n =>
    `<div style="display:flex;gap:10px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--line)">
       <span class="pill" style="flex:none">${KIND[n.kind]||'Note'}</span>
       <div style="flex:1"><div>${esc(n.text)}</div><div style="color:var(--muted);font-size:12px">${esc(n.time)}${n.source==='claude'?' · from Claude':''}</div></div>
       ${n.suggest_stage ? `<button onclick="setStage(${JSON.stringify(n.company).replace(/"/g,'&quot;')}, '${esc(n.suggest_stage)}', ${n.id})">Yes, set to ${esc(n.suggest_stage)}</button>` : ''}
       <button onclick="dismiss(${n.id})">Dismiss</button></div>`).join('') : '<div class="empty">Nothing new.</div>';
  const th = 'text-align:left;padding:6px 8px;color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em;border-bottom:1px solid var(--line)';
  const td = 'padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle';
  $('apps').innerHTML = d.rows.length ? `<tr><th style="${th}">Company</th><th style="${th}">Role</th><th style="${th}">Stage</th><th style="${th}">Emails</th><th style="${th}">Updated</th></tr>` +
    d.rows.map(r => `<tr style="${r.stage==='Rejected'?'opacity:.55':''}"><td style="${td}"><b>${esc(r.company)}</b></td>
      <td style="${td}">${r.url?`<a href="${esc(r.url)}" target="_blank" style="color:inherit">${esc(r.role)}</a>`:esc(r.role)}${r.roles_open>1?` <span style="color:var(--muted)">+${r.roles_open-1}</span>`:''}</td>
      <td style="${td}"><select onchange="setStage(${JSON.stringify(r.company).replace(/"/g,'&quot;')}, this.value)" style="padding:5px 7px;border-radius:7px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font:inherit;font-size:13px">${d.stages.map(st=>`<option ${st===r.stage?'selected':''}>${esc(st)}</option>`).join('')}</select></td>
      <td style="${td};color:var(--muted)">${r.contacts} contacts · ${r.drafted} drafts · ${r.sent} sent · ${r.replied} replied</td>
      <td style="${td};color:var(--muted)">${esc(r.updated||'')}</td></tr>`).join('')
    : '<tr><td class="empty">No companies yet. Press Find jobs for my profile, or paste a link below.</td></tr>';
}
async function setStage(company, stage, note){
  const r = await (await fetch('/api/stage', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({company, stage, notification: note||0})})).json();
  if(r.error) alert(r.error);
  dash(); gmail();
}
async function dismiss(id){ await fetch('/api/notifications/dismiss', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({id})}); dash(); }
$('n-clear').onclick = e => { e.preventDefault(); dismiss(0); };
dash(); setInterval(dash, 15000);
let OUT = {rows: []}, PICKED = new Set(), OPEN = '';
async function outreach(){
  OUT = await (await fetch('/api/outreach')).json();
  $('o-limit').textContent = OUT.daily_limit;
  $('o-count').textContent = `${OUT.sent_today} of ${OUT.daily_limit} sent today`;
  drawOutreach();
}
function drawOutreach(){
  const th = 'text-align:left;padding:6px 8px;color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--panel)';
  const td = 'padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top';
  const rows = OUT.rows.filter(r => $('o-done').checked || r.selectable || r.status === 'READY' || r.status === 'DRAFTED');
  $('o-table').innerHTML = rows.length ? `<tr><th style="${th}"></th><th style="${th}">Company</th><th style="${th}">Person</th><th style="${th}">Email</th><th style="${th}">Subject</th><th style="${th}">Status</th></tr>` +
    rows.map(r => { const id = esc(r.id); const open = OPEN === r.id;
      return `<tr style="cursor:pointer;${r.selectable?'':'opacity:.6'}" onclick="toggleRow('${id}')">
        <td style="${td}" onclick="event.stopPropagation()"><input type="checkbox" ${r.selectable?'':'disabled'} ${PICKED.has(r.id)?'checked':''} onchange="pick('${id}', this.checked)"></td>
        <td style="${td}"><b>${esc(r.company)}</b><div style="color:var(--muted);font-size:12px">${esc(r.role)}</div></td>
        <td style="${td}">${esc(r.name)}<div style="color:var(--muted);font-size:12px">${esc(r.title)}</div></td>
        <td style="${td};font-family:var(--mono);font-size:12px">${esc(r.email)}<div style="color:var(--muted)">${esc(r.email_status||'')}</div></td>
        <td style="${td}">${esc(r.subject||'')}</td>
        <td style="${td}">${esc(r.status)}${r.replied?' · replied':''}${r.sent_on?`<div style="color:var(--muted);font-size:12px">${esc(r.sent_on)}</div>`:''}${!r.selectable&&r.why_not?`<div style="color:var(--muted);font-size:12px">${esc(r.why_not)}</div>`:''}</td></tr>` +
        (open ? `<tr><td></td><td colspan="5" style="padding:8px 8px 14px" onclick="event.stopPropagation()">
          <input type="text" id="e-subject" value="${esc(r.subject||'')}" style="width:100%;padding:8px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--ink);font:inherit;margin-bottom:6px" ${r.selectable?'':'disabled'}>
          <textarea id="e-body" style="min-height:190px;font:13.5px/1.55 inherit" ${r.selectable?'':'disabled'}>${esc(r.body||'')}</textarea>
          ${r.linkedin_note?`<div style="color:var(--muted);font-size:12.5px;margin-top:6px">LinkedIn note: ${esc(r.linkedin_note)} ${r.linkedin?`<a href="${esc(r.linkedin)}" target="_blank">open profile</a>`:''}</div>`:''}
          ${r.selectable?`<div class="row"><button onclick="saveText('${id}')">Save changes</button><span style="color:var(--muted);font-size:12.5px">Your signature and CV are added when it is sent.</span></div>`:''}</td></tr>` : ''); }).join('')
    : '<tr><td class="empty">No one to write to yet. Find jobs first, then the people appear here.</td></tr>';
  const n = [...PICKED].length; $('o-send').textContent = n ? `Send selected (${n})` : 'Send selected';
}
function pick(id, on){ on ? PICKED.add(id) : PICKED.delete(id); drawOutreach(); }
function toggleRow(id){ OPEN = OPEN === id ? '' : id; drawOutreach(); }
async function saveText(id){
  const r = await (await fetch('/api/outreach/text', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({id, subject: $('e-subject').value, body: $('e-body').value})})).json();
  if(r.error) alert(r.error); await outreach();
}
$('o-all').onchange = e => { PICKED = new Set(e.target.checked ? OUT.rows.filter(r => r.selectable).map(r => r.id) : []); drawOutreach(); };
$('o-done').onchange = drawOutreach;
$('o-send').onclick = async () => {
  const ids = [...PICKED]; if(!ids.length){ alert('Tick the people you want to write to first.'); return; }
  const left = OUT.daily_limit - OUT.sent_today;
  if(!confirm(`Send ${Math.min(ids.length, Math.max(left,0))} email${ids.length===1?'':'s'} now from your Gmail?` + (ids.length > left ? ` Today's limit is ${OUT.daily_limit}: ${Math.max(ids.length-Math.max(left,0),0)} will wait for tomorrow.` : '') + ' This cannot be undone.')) return;
  $('o-send').disabled = true; $('o-send').textContent = 'Sending…';
  try {
    const r = await (await fetch('/api/outreach/send', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ids})})).json();
    alert(r.error || `${r.sent.length} sent (${r.sent_today} of ${r.daily_limit} today).` + (r.held_for_tomorrow.length ? ` ${r.held_for_tomorrow.length} wait for tomorrow.` : '') + (r.failed.length ? ` Failed: ${r.failed.join('; ')}` : ''));
  } finally { $('o-send').disabled = false; PICKED = new Set(); $('o-all').checked = false; await outreach(); dash(); gmail(); }
};
$('o-draft').onclick = async () => {
  const ids = [...PICKED]; if(!ids.length){ alert('Tick the people first.'); return; }
  const r = await (await fetch('/api/drafts', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ids})})).json();
  alert(r.message || r.error); PICKED = new Set(); await outreach(); gmail();
};
outreach();
$('b-collect').onclick = () => post('/api/collect', {sites: $('sites').value, links: $('links').value, others: $('others').value, expand: $('expand').checked, resolve: true});
$('b-clear-contacts').onclick = async () => { if(busy) return; await fetch('/api/clear-contacts', {method:'POST'}); setTimeout(refresh, 300); };
$('b-restart').onclick = async e => { e.preventDefault(); await post('/api/restart'); setTimeout(() => location.reload(), 4000); };
$('b-quit').onclick = async e => { e.preventDefault(); const r = await fetch('/api/quit', {method:'POST'}); if(r.ok) document.body.innerHTML = '<div style="padding:60px;font:16px system-ui">Employment Blaster is stopped. Start it again from the icon on your Desktop.</div>'; else alert((await r.json()).error); };
function openFolder(which){ fetch('/api/open-folder', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({which})}); }
$('b-discover').onclick = async e => { e.preventDefault(); await post('/api/discover'); };
fetch('/api/setup').then(r => r.json()).then(r => { if(!r.status.ready){ const h = $('next-hint'); if(h) h.innerHTML = 'Setup is not finished: <a href="/setup">open Setup</a> (' + r.status.still_missing.length + ' things missing).'; } });
$('b-relookup').onclick = () => post('/api/relookup', {});
$('b-people').onclick = () => post('/api/people', {});
$('b-reset').onclick = async () => { await post('/api/reset'); setTimeout(refresh, 300); };

refresh();
setInterval(refresh, 2000);
</script>
</body></html>
"""

LOGS_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="color-scheme" content="light only"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Employment Blaster · Logs</title>
<style>
:root{
  --bg:#faf9f7; --panel:#fff; --ink:#1a1a1a; --muted:#6b6b6b; --line:#e4e1dc;
  --accent:#c4502a; --accent-soft:#fdf1ec; --ok:#2d6a4f; --warn:#9a6700;
  --mono:ui-monospace,"SF Mono",Menlo,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 16px 64px}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:25px;margin:0;letter-spacing:-.02em}
.sub{color:var(--muted);font-size:13px}
.grid{display:grid;grid-template-columns:1.15fr .85fr;gap:18px}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.09em;
  color:var(--muted);margin:0 0 12px;font-weight:600}
textarea{width:100%;min-height:148px;resize:vertical;padding:12px;border-radius:9px;
  border:1px solid var(--line);background:var(--bg);color:var(--ink);
  font:13px/1.6 var(--mono)}
textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
.row{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin-top:12px}
button{font:inherit;font-size:14px;padding:9px 16px;border-radius:8px;cursor:pointer;
  border:1px solid var(--line);background:var(--panel);color:var(--ink);transition:.12s}
button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:550}
button.primary:hover:not(:disabled){opacity:.88;color:#fff}
button:disabled{opacity:.4;cursor:not-allowed}
label.chk{display:inline-flex;gap:6px;align-items:center;font-size:13px;color:var(--muted);
  cursor:pointer;user-select:none}
.steps{display:flex;flex-direction:column;gap:9px}
.step{display:flex;gap:11px;align-items:flex-start;padding:11px 12px;border-radius:9px;
  border:1px solid var(--line);background:var(--bg)}
.step .n{width:21px;height:21px;border-radius:50%;background:var(--line);color:var(--ink);
  display:grid;place-items:center;font-size:11px;font-weight:650;flex:none;margin-top:1px}
.step.done .n{background:var(--ok);color:#fff}
.step.active .n{background:var(--accent);color:#fff}
.step .t{font-size:13.5px;font-weight:550}
.step .d{font-size:12.5px;color:var(--muted);margin-top:2px}
.step .body{flex:1;min-width:0}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:9px;margin-bottom:14px}
.stat{background:var(--bg);border:1px solid var(--line);border-radius:9px;
  padding:10px 11px;text-align:center}
.stat b{display:block;font-size:21px;line-height:1.25;font-variant-numeric:tabular-nums}
.stat span{font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.055em}
#log{background:#141317;color:#d8d4cd;border-radius:9px;padding:13px;height:calc(100vh - 140px);
  overflow:auto;font:12px/1.65 var(--mono);white-space:pre-wrap;word-break:break-word}
.checks{display:flex;flex-direction:column;gap:6px;margin-top:4px}
.chk-row{display:flex;gap:10px;align-items:center;font-size:13.5px;padding:7px 10px;
  border-radius:8px;background:var(--bg);border:1px solid var(--line)}
.chk-row .ic{width:20px;height:20px;border-radius:50%;display:grid;place-items:center;
  font-size:12px;font-weight:700;flex:none;background:var(--line);color:var(--muted)}
.chk-row.done .ic{background:var(--ok);color:#fff}
.chk-row.failed .ic{background:#c0392b;color:#fff}
.chk-row.running .ic{background:var(--accent);color:#fff;animation:pulse 1.1s infinite}
.chk-row .err{font-size:12px;color:#c0392b;margin-left:auto}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.45}}
header .tools{margin-left:auto;display:flex;gap:8px}
header .tools a{font-size:13px;text-decoration:none;color:var(--ink);border:1px solid var(--line);
  padding:7px 13px;border-radius:8px;background:var(--panel)}
header .tools a:hover{border-color:var(--accent);color:var(--accent)}
#log .err{color:#ff9b8a}
#log .ok{color:#8fd9ae}
#log .warn{color:#e9c46a}
.files{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.files a{font-size:13px;text-decoration:none;color:var(--accent);border:1px solid var(--line);
  padding:7px 12px;border-radius:8px;background:var(--bg)}
.files a:hover{border-color:var(--accent)}
.files a.off{opacity:.35;pointer-events:none;color:var(--muted)}
details{margin-top:12px}
details.card{margin-top:18px}
details.card > summary{list-style:none}
details.card > summary::-webkit-details-marker{display:none}
summary{cursor:pointer;font-size:13px;color:var(--muted)}
.hint{font-size:12.5px;color:var(--muted);margin-top:9px;line-height:1.5}
.pill{display:inline-block;background:var(--accent-soft);color:var(--accent);
  padding:2px 8px;border-radius:99px;font-size:11px;font-weight:600;margin-left:7px}
.companies{font:12px/1.7 var(--mono);color:var(--muted);max-height:120px;overflow:auto;
  margin-top:9px}
table.pend{width:100%;border-collapse:collapse;font-size:13px;margin-top:4px}
table.pend th{text-align:left;font-size:10.5px;text-transform:uppercase;
  letter-spacing:.055em;color:var(--muted);font-weight:600;padding:5px 8px;
  border-bottom:1px solid var(--line)}
table.pend td{padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
table.pend tr:last-child td{border-bottom:none}
table.pend td.num{text-align:right;font-variant-numeric:tabular-nums;color:var(--muted);
  width:1%;white-space:nowrap}
table.pend .dom{font:11.5px var(--mono);color:var(--muted)}
table.pend td.edit{cursor:text;border-bottom:1px dashed var(--line)}
table.pend td.edit:hover{color:var(--accent)}
.tick{color:var(--ok);font-weight:600}
.scroll{max-height:290px;overflow:auto;border:1px solid var(--line);border-radius:9px}
.drop{border:1.5px dashed var(--line);border-radius:10px;padding:20px;text-align:center;
  color:var(--muted);font-size:13.5px;cursor:pointer;transition:.12s;background:var(--bg)}
.drop:hover,.drop.over{border-color:var(--accent);color:var(--accent);
  background:var(--accent-soft)}
.cols{font:12px/1.9 var(--mono);background:var(--bg);border:1px solid var(--line);
  border-radius:8px;padding:11px 13px;margin-top:10px;color:var(--ink)}
.cols b{color:var(--accent)}
.empty{color:var(--muted);font-size:13px;padding:14px 2px}
</style></head><body>
<div class="wrap" style="max-width:1400px">
  <header>
    <h1>Logs</h1>
    <span class="sub">everything the app does, line by line</span>
    <div class="tools">
      <a href="#" id="b-diagnose">Test the connection</a>
      <a href="#" id="b-claytest">Test Clay API</a>
      <a href="#" id="b-clear">Clear view</a>
      <a href="/">Back</a>
    </div>
  </header>
  <div id="log"></div>
</div>
<script>
const logEl = document.getElementById('log');
function put(line){
  const cls = /^✗|failed|error|!/i.test(line) ? 'err' : /^✓|finished/i.test(line) ? 'ok' : /^\s*[!…▸]/.test(line) ? 'warn' : '';
  const span = document.createElement('span');
  if(cls) span.className = cls;
  span.textContent = line + '\n';
  logEl.appendChild(span);
  logEl.scrollTop = logEl.scrollHeight;
}
fetch('/api/log/history').then(r => r.json()).then(lines => {
  lines.forEach(put);
  new EventSource('/api/log').onmessage = e => { const l = JSON.parse(e.data); if(l !== '__DONE__') put(l); };
});
document.getElementById('b-clear').onclick = e => { e.preventDefault(); logEl.textContent = ''; };
document.getElementById('b-claytest').onclick = async e => { e.preventDefault();
  const r = await fetch('/api/clay-test', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  if(!r.ok) put('✗ ' + ((await r.json()).error || r.statusText)); };
document.getElementById('b-diagnose').onclick = async e => { e.preventDefault();
  const r = await fetch('/api/diagnose', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  if(!r.ok) put('✗ ' + ((await r.json()).error || r.statusText)); };
</script>
</body></html>
"""


def _port() -> int:
    """8731 unless EB_PORT is set or a .port file sits next to app.py."""
    v = os.environ.get("EB_PORT", "").strip()
    f = ROOT / ".port"
    if not v and f.is_file():
        v = "".join(ch for ch in f.read_text() if ch.isdigit())
    return int(v) if v else 8731


def main() -> None:
    port = _port()
    url = f"http://127.0.0.1:{port}"
    try:
        (ROOT / ".app.pid").write_text(str(os.getpid()))
    except Exception:
        pass
    print(f"\n  Employment Blaster is running at {url}")
    print("  Close this window to stop it.\n")
    threading.Thread(target=_on_start, daemon=True).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
