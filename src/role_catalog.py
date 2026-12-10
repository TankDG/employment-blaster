"""The menu of roles (config/role_catalog.yaml) and what each one implies."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def catalog(cfg_dir: str | Path = "config") -> dict:
    return _load(str(Path(cfg_dir) / "role_catalog.yaml")).get("departments") or {}


def menu(cfg_dir: str | Path = "config") -> list[dict]:
    """[{department, label, roles: [name, ...]}] for the dropdown."""
    return [{"department": d, "label": v.get("label", d.title()), "roles": [r["name"] for r in v.get("roles") or []]}
            for d, v in catalog(cfg_dir).items()]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def role(name: str, cfg_dir: str | Path = "config") -> dict | None:
    """The full profile entry for a catalog role: id, name, titles,
    departments, contact_titles. None when the name is not in the catalog."""
    want = (name or "").strip().lower()
    for dep, v in catalog(cfg_dir).items():
        for r in v.get("roles") or []:
            if r["name"].lower() == want:
                for pat in r["titles"]:
                    re.compile(pat)
                return {"id": _slug(re.sub(r"\(.*?\)", "", r["name"])), "name": r["name"], "weight": 1.0,
                        "titles": list(r["titles"]), "department": dep,
                        "departments": list(v.get("words") or [dep]),
                        "contact_titles": list(r.get("contacts") or v.get("contacts") or [])}
    return None
