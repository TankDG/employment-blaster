"""Setup shared by the app's setup page and the MCP server.

Keys are only ever written to .env on this computer. Nothing here returns
a key's value: status calls say "set" or "missing" and nothing more.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

from .profile import (load_profile, save_profile, missing, validate, MAX_CITIES, MAX_ROLES,
                      DEFAULT_PROFILE, _merge, profile_path)

ROOT = Path(__file__).resolve().parent.parent

# name -> (what it is for, where to get it, required?)
KEYS = {
    "ANTHROPIC_API_KEY": (
        "Optional. With it the app writes the personal emails and LinkedIn notes by itself, with "
        "Claude Sonnet (Sonnet is fine, nothing bigger is needed). Without it, nothing is lost: "
        "connect Claude to this app and say \"write my outreach\", and Claude writes them in the chat "
        "and saves them here.",
        "console.anthropic.com > API keys > Create key. Pay as you go: add a few euros of credit "
        "under Billing. One email costs about one cent.", False),
    "CLAY_API_KEY": (
        "Required. Clay is how the app finds the people to contact at each company: founders, the "
        "heads of your department, recruiters. Without it there is nobody to write to.",
        "Sign up at app.clay.com (the free plan is enough to start). Then Settings > API keys > "
        "Create new key, and copy it. The app only uses people search, at most 50 people per company.",
        True),
    "SMARTPROXY_USER": (
        "Optional. Only helps when many LinkedIn job links are read in a row, to avoid rate limits.",
        "Any rotating residential proxy sold pay as you go (for example Decodo, formerly Smartproxy). "
        "Put its host in config/settings.yaml under proxy.host.", False),
    "SMARTPROXY_PASS": ("Password of the proxy above.", "Same place as the proxy username.", False),
    "GMAIL_ADDRESS": (
        "Your Gmail address. With the app password below, the app sends the emails you tick under "
        "Outreach (at most 20 a day, with signature and CV), can put them in your Drafts instead, files "
        "everything under the label Jobs/Company, sees who replied, and moves rejected companies to "
        "Jobs Rejected/Company. Nothing is sent unless you tick it and press Send.",
        "The address you send applications from.", False),
    "GMAIL_APP_PASSWORD": (
        "A password made only for this app. Not your normal Google password.",
        "1) Turn on 2-Step Verification at myaccount.google.com/security. 2) Open "
        "myaccount.google.com/apppasswords, type a name such as Employment Blaster, press Create. "
        "3) Paste the 16 letters here. You can delete it there at any time to cut the app off.", False),
}


def env_path() -> Path:
    return ROOT / ".env"


def _read_env() -> dict[str, str]:
    out: dict[str, str] = {}
    p = env_path()
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def key_status() -> list[dict]:
    have = _read_env()
    return [{"name": k, "set": bool(have.get(k)), "required": bool(req), "what_for": what, "where_to_get_it": where}
            for k, (what, where, req) in KEYS.items()]


def set_keys(values: dict[str, str]) -> list[str]:
    """Write keys to .env (creating it from .env.example). Empty values are
    ignored, so a blank field never erases a stored key. Returns the names written."""
    values = {k: (v or "").strip() for k, v in values.items() if k in KEYS and (v or "").strip()}
    if not values:
        return []
    p = env_path()
    if not p.exists():
        example = ROOT / ".env.example"
        p.write_text(example.read_text(encoding="utf-8") if example.exists() else "", encoding="utf-8")
    lines = p.read_text(encoding="utf-8").splitlines()
    done = set()
    for i, line in enumerate(lines):
        k = line.partition("=")[0].strip()
        if k in values and not line.strip().startswith("#"):
            lines[i] = f"{k}={values[k]}"
            done.add(k)
    for k, v in values.items():
        if k not in done:
            lines.append(f"{k}={v}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    for k, v in values.items():
        os.environ[k] = v
    return sorted(values)


def status(cfg_dir: str | Path = "config") -> dict:
    prof = load_profile(cfg_dir)
    keys = key_status()
    have_key = any(k["name"] == "ANTHROPIC_API_KEY" and k["set"] for k in keys)
    blocks = Path(cfg_dir) / "cv_blocks.yaml"
    cv_is_example = blocks.exists() and "ALEX EXAMPLE" in blocks.read_text(encoding="utf-8")
    todo = list(missing(prof))
    if not any(k["name"] == "CLAY_API_KEY" and k["set"] for k in keys):
        todo.append("your Clay key, which finds the people to contact (Setup, Keys)")
    if cv_is_example:
        todo.append("your CV content (config/cv_blocks.yaml still holds the example person)")
    return {
        "ready": not todo,
        "still_missing": todo,
        "profile_file": str(profile_path(cfg_dir)),
        "candidate": prof["candidate"].get("name", ""),
        "cities": [f"{c['city']}, {c.get('country', '')}".strip(", ") for c in prof["cities"]],
        "roles": [r["name"] for r in prof["roles"]],
        "personal_texts_written_by": "the app (API key set)" if have_key else
                                     "Claude, through outreach_to_write and save_outreach (no API key set)",
        "languages": prof["languages"].get("speaks", []),
        "limits": {"cities": MAX_CITIES, "roles": MAX_ROLES},
        "keys": [{"name": k["name"], "set": k["set"]} for k in keys],
        "cv_library_is_still_the_example": cv_is_example,
    }


def update_profile(section: str, data, cfg_dir: str | Path = "config") -> dict:
    """Replace one top-level section of the profile, validate, save."""
    if section not in DEFAULT_PROFILE:
        raise ValueError(f"unknown section {section!r}; use one of {', '.join(DEFAULT_PROFILE)}")
    prof = load_profile(cfg_dir)
    if isinstance(DEFAULT_PROFILE[section], dict) and isinstance(data, dict):
        prof[section] = _merge(prof.get(section) or {}, data)
    else:
        prof[section] = data
    if section == "cities" and len(data) > MAX_CITIES:
        raise ValueError(f"at most {MAX_CITIES} cities")
    if section == "roles" and len(data) > MAX_ROLES:
        raise ValueError(f"at most {MAX_ROLES} roles")
    save_profile(prof, cfg_dir)
    return status(cfg_dir)


def save_profile_yaml(text: str, cfg_dir: str | Path = "config") -> dict:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError("the profile must be a YAML mapping")
    prof = _merge(DEFAULT_PROFILE, data)
    errs = validate(prof)
    if errs:
        raise ValueError("; ".join(errs))
    save_profile(prof, cfg_dir)
    return status(cfg_dir)


def profile_yaml(cfg_dir: str | Path = "config") -> str:
    p = profile_path(cfg_dir)
    if p.exists():
        return p.read_text(encoding="utf-8")
    return (Path(cfg_dir) / "profile.example.yaml").read_text(encoding="utf-8")


def cv_text(cfg_dir: str | Path = "config") -> str:
    """The text of the user's CV file (PDF, .txt or .md), for reading."""
    prof = load_profile(cfg_dir)
    f = prof["candidate"].get("cv_file") or ""
    if not f:
        return ""
    p = Path(f)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return ""
    if p.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        return "\n".join((page.extract_text() or "") for page in PdfReader(str(p)).pages).strip()
    return p.read_text(encoding="utf-8", errors="replace")


def save_cv_blocks(text: str, cfg_dir: str | Path = "config") -> str:
    """Validate and save config/cv_blocks.yaml (the CV content the per-company
    CVs are built from)."""
    data = yaml.safe_load(text)
    need = ["header", "profile", "experience", "experience_variants", "education", "skills"]
    lack = [k for k in need if k not in (data or {})]
    if lack:
        raise ValueError(f"cv_blocks is missing: {', '.join(lack)}")
    if "base" not in data["profile"] or "base" not in data["experience_variants"]:
        raise ValueError('profile and experience_variants both need a "base" variant')
    ids = {r["id"] for r in load_profile(cfg_dir)["roles"]}
    unknown = [v for v in data["profile"] if v != "base" and ids and v not in ids]
    if unknown:
        raise ValueError(f"variants {unknown} are not role ids in the profile ({sorted(ids)})")
    for role in data["experience"]:
        for v, plan in data["experience_variants"].items():
            for b in (plan.get(role["id"]) or []):
                if b not in (role.get("bullets") or {}):
                    raise ValueError(f"variant {v}: role {role['id']} has no bullet {b!r}")
    data.setdefault("projects", [])
    data.setdefault("dates", {})
    data["skills"].setdefault("technical", [])
    data["skills"].setdefault("aliases", {})
    data["skills"].setdefault("languages", "")
    (Path(cfg_dir) / "cv_blocks.yaml").write_text(text, encoding="utf-8")
    return "saved"
