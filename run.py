#!/usr/bin/env python3
"""Employment Blaster pipeline.

  # Mode A and B mixed: paste job links and company links, comma separated
  python run.py collect --links "https://jobs.lever.co/kombo/abc, https://linkedin.com/company/n8n-io"

  # Or from a file, one link per line
  python run.py collect --links-file links.txt

  # Once you have exported contacts from Clay or Apollo
  python run.py contacts --csv contacts/

  # Write the workbook
  python run.py workbook

  # Everything in one go
  python run.py all --links-file links.txt --csv contacts/
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.pipeline import Pipeline  # noqa: E402


def read_links(args) -> list[str]:
    links: list[str] = []
    if args.links:
        links += [p for p in args.links.replace("\n", ",").split(",") if p.strip()]
    if args.links_file:
        links += [l for l in Path(args.links_file).read_text().splitlines() if l.strip()]
    return [l.strip() for l in links if l.strip() and not l.strip().startswith("#")]


def main() -> int:
    ap = argparse.ArgumentParser(description="Employment Blaster")
    ap.add_argument("stage", choices=["collect", "brief", "contacts", "enrich", "workbook", "all"])
    ap.add_argument("--links", help="Comma-separated job or company URLs")
    ap.add_argument("--links-file", help="File with one URL per line")
    ap.add_argument("--csv", help="Contacts CSV file, or a folder of them")
    ap.add_argument("--config", default="config")
    ap.add_argument("--out", help="Workbook path override")
    ap.add_argument("--expand", action="store_true",
                    help="Also pull every other open role at each company (slow)")
    ap.add_argument("--no-verify", action="store_true", help="Skip SMTP verification")
    ap.add_argument("--no-brief", action="store_true",
                    help="Skip the Clay brief after collect")
    ap.add_argument("--no-resolve", action="store_true",
                    help="Build the Clay brief without searching for domains/LinkedIn")
    args = ap.parse_args()

    p = Pipeline(args.config)

    if args.stage in ("collect", "all"):
        links = read_links(args)
        if not links:
            ap.error("collect needs --links or --links-file")
        p.add_links(links)
        p.enrich_company_facts()
        if args.expand:
            p.expand_companies()
        p.filter_jobs()
        p.save_state()
        print(f"\nstate saved, {len(p.jobs)} roles across {len(p.companies)} companies")
    else:
        if not p.load_state():
            print("No cached state. Run `collect` first.")
            return 1

    if args.stage in ("brief", "all") or (args.stage == "collect" and not args.no_brief):
        print("\nResolving company domains and LinkedIn pages for the Clay handoff:")
        files = p.write_clay_brief(resolve=not args.no_resolve)
        p.save_state()
        print(f"\n  {files['csv']}    upload this to Clay")
        print(f"  {files['brief']}   paste-ready lists and the steps")

    if args.stage in ("contacts", "all"):
        if not args.csv:
            print("\nNo --csv given, so no contacts loaded.")
            print("Export from Clay into contacts/, then:")
            print("  python run.py contacts --csv contacts/")
        else:
            p.load_contacts(args.csv)
            p.save_state()

    if args.stage in ("enrich", "all") and p.contacts:
        p.enrich_contacts(verify=not args.no_verify)
        p.save_state()

    if args.stage in ("workbook", "all"):
        out = p.write_workbook(args.out)
        print(f"\nworkbook written: {out.resolve()}")
        print(f"  Outreach: {len(p.contacts)} contacts")
        print(f"  Jobs:     {len(p.jobs)} roles")
        print(f"  Rejected: {len(p.rejected)} filtered out")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
