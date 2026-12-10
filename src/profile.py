"""The user's profile, and how it shapes every other config file.

config/profile.yaml is the one file a person fills in (by hand, in the app's
setup page, or through Claude and the MCP server). Everything personal lives
there: who they are, up to five cities, up to five target roles, languages,
experience level and how the outreach should sound.

The other files in config/ (settings, filters, roles, writer, templates,
contacts) are generic defaults. `load_config` reads one of them and lays the
profile on top, so the rest of the code never knows a profile exists.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import yaml

MAX_CITIES = 5
MAX_ROLES = 5

# code -> (English name, native names, main countries)
LANGUAGES = {
    "en": ("english", ["english"], ["united kingdom", "uk", "ireland", "united states", "usa", "canada", "australia"]),
    "de": ("german", ["deutsch", "deutschkenntnisse"], ["germany", "deutschland", "austria", "switzerland"]),
    "fr": ("french", ["français", "francais"], ["france", "belgium", "switzerland"]),
    "es": ("spanish", ["español", "espanol", "castellano"], ["spain", "mexico", "argentina", "colombia", "chile"]),
    "it": ("italian", ["italiano"], ["italy", "italia"]),
    "pt": ("portuguese", ["português", "portugues"], ["portugal", "brazil", "brasil"]),
    "nl": ("dutch", ["nederlands"], ["netherlands", "belgium"]),
    "pl": ("polish", ["polski"], ["poland"]),
    "sv": ("swedish", ["svenska"], ["sweden"]),
    "da": ("danish", ["dansk"], ["denmark"]),
}

# country (lowercase) -> language spoken at work there by default
COUNTRY_LANGUAGE = {
    "germany": "de", "deutschland": "de", "austria": "de", "switzerland": "de",
    "france": "fr", "spain": "es", "italy": "it", "portugal": "pt", "brazil": "pt",
    "netherlands": "nl", "poland": "pl", "sweden": "sv", "denmark": "da",
    "united kingdom": "en", "uk": "en", "ireland": "en", "united states": "en", "usa": "en",
}

# Extra phrasings that only exist in one language's postings.
NATIVE_REQUIRED = {
    "de": [
        "verhandlungssicher", "muttersprach", "flie(ß|ss)end\\w* deutsch",
        "deutschkenntnisse.{0,30}(erforderlich|voraussetzung|notwendig)",
        "sehr gute deutschkenntnisse", "deutsch.{0,15}(c1|c2|flie(ß|ss)end|verhandlungssicher)",
        # postings written in German hire German speakers
        "(deine aufgaben|dein profil|das bringst du mit|ihre aufgaben|ihr profil|was wir dir bieten|wir suchen dich)",
    ],
    "fr": ["fran(ç|c)ais (courant|natif|exig)", "(vos missions|votre profil|nous recherchons)"],
    "es": ["espa(ñ|n)ol (nativo|fluido|imprescindible)", "(tus funciones|requisitos|buscamos)\\b.{0,40}espa(ñ|n)ol"],
    "it": ["italiano (madrelingua|fluente|richiesto)", "(il tuo profilo|cosa cerchiamo|requisiti)\\b.{0,40}italiano"],
    "pt": ["portugu(ê|e)s (nativo|fluente|obrigat)"],
    "nl": ["vloeiend nederlands", "(jouw profiel|wat wij vragen|wij zoeken)"],
}

DEFAULT_PROFILE = {
    "candidate": {"name": "", "title": "", "email": "", "phone": "", "linkedin": "", "github": "",
                  "portfolio": "", "home_city": "", "cv_file": ""},
    "cities": [],            # [{city, country}]
    "remote": {"accept": True, "regions": ["europe", "emea", "eu"]},
    "roles": [],             # [{id, name, weight, titles: [regex]}]
    "keywords": {"strong": [], "medium": [], "weak": []},
    "experience": {"max_years_required": 3, "exclude_senior_titles": True,
                   "accept_internships": True, "accept_working_student": False},
    "languages": {"speaks": ["en"]},
    "exclude": {"title_patterns": [], "body_patterns": [], "companies": []},
    "language_exempt_companies": [],
    "outreach": {
        "write_in_local_language": True,
        "facts": "", "voice": "", "rules": "",
        "email_subject": "{role} at {company}",
        "email_template": "", "linkedin_note": "", "linkedin_message": "",
        "translations": {},   # {"de": {email_subject, email_template, linkedin_note, linkedin_message}}
        "examples": [],
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        elif v is not None:
            out[k] = v
    return out


def profile_path(cfg_dir: str | Path = "config") -> Path:
    return Path(cfg_dir) / "profile.yaml"


def ensure_user_files(cfg_dir: str | Path = "config") -> None:
    """First run: the CV library starts as a copy of the example, so the app
    opens before anything is filled in. The profile is NOT copied: an empty
    profile is how the app knows setup has not happened yet."""
    cfg = Path(cfg_dir)
    blocks, example = cfg / "cv_blocks.yaml", cfg / "cv_blocks.example.yaml"
    if not blocks.exists() and example.exists():
        blocks.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")


def load_profile(cfg_dir: str | Path = "config") -> dict:
    ensure_user_files(cfg_dir)
    p = profile_path(cfg_dir)
    data = {}
    if p.is_file():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    prof = _merge(DEFAULT_PROFILE, data)
    prof["cities"] = [c for c in (prof.get("cities") or []) if (c or {}).get("city")][:MAX_CITIES]
    prof["roles"] = [r for r in (prof.get("roles") or []) if (r or {}).get("name")][:MAX_ROLES]
    for r in prof["roles"]:
        r.setdefault("id", slug(r["name"]))
        r.setdefault("weight", 1.0)
        if not r.get("titles"):
            r["titles"] = default_title_patterns(r["name"])
    return prof


def save_profile(prof: dict, cfg_dir: str | Path = "config") -> Path:
    errors = validate(prof)
    if errors:
        raise ValueError("; ".join(errors))
    p = profile_path(cfg_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(prof, sort_keys=False, allow_unicode=True, width=100), encoding="utf-8")
    return p


def validate(prof: dict) -> list[str]:
    errs = []
    if len(prof.get("cities") or []) > MAX_CITIES:
        errs.append(f"at most {MAX_CITIES} cities")
    if len(prof.get("roles") or []) > MAX_ROLES:
        errs.append(f"at most {MAX_ROLES} roles")
    for r in prof.get("roles") or []:
        for pat in r.get("titles") or []:
            try:
                re.compile(pat)
            except re.error as exc:
                errs.append(f"role {r.get('name')}: bad pattern {pat!r} ({exc})")
    for band in ("strong", "medium", "weak"):
        for pat in (prof.get("keywords") or {}).get(band) or []:
            try:
                re.compile(pat)
            except re.error as exc:
                errs.append(f"keyword {pat!r}: {exc}")
    for code in (prof.get("languages") or {}).get("speaks") or []:
        if code not in LANGUAGES:
            errs.append(f"unknown language code {code!r} (use one of {', '.join(LANGUAGES)})")
    return errs


def missing(prof: dict) -> list[str]:
    """What still has to be filled in before a first run, in plain words."""
    out = []
    c = prof["candidate"]
    if not c.get("name"):
        out.append("your name")
    if not c.get("email"):
        out.append("your email address")
    if not prof["cities"]:
        out.append("at least one city (up to 5)")
    if not prof["roles"]:
        out.append("at least one target role (up to 5)")
    if not prof["outreach"].get("facts"):
        out.append("the facts about you the outreach may use (taken from your CV)")
    return out


# --------------------------------------------------------------- helpers

def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")


def default_title_patterns(name: str) -> list[str]:
    """A plain role name as a forgiving title pattern: "Product Manager"
    also matches "Product & Growth Manager". Claude replaces these with a
    fuller list of synonyms during setup."""
    words = [re.escape(w) for w in re.findall(r"[A-Za-z0-9+#]+", name.lower())]
    if not words:
        return []
    return [r"\b" + r"\b.{0,25}\b".join(words) + r"\b"]


def city_names(prof: dict) -> list[str]:
    return [c["city"].strip() for c in prof["cities"]]


def countries(prof: dict) -> list[str]:
    seen = []
    for c in prof["cities"]:
        k = (c.get("country") or "").strip()
        if k and k.lower() not in [s.lower() for s in seen]:
            seen.append(k)
    return seen


def home_city(prof: dict) -> str:
    return (prof["candidate"].get("home_city") or (city_names(prof)[0] if prof["cities"] else "")).strip()


def _alt(words: list[str]) -> str:
    return "|".join(re.escape(w.lower()) for w in words if w)


def near_regex(prof: dict) -> re.Pattern:
    """A place the user accepts: one of their cities or countries, or remote
    in one of their regions."""
    words = city_names(prof) + countries(prof)
    for c in countries(prof):
        if c.lower() == "germany":
            words += ["deutschland", "dach"]
    if prof["remote"].get("accept"):
        words += ["remote"] + list(prof["remote"].get("regions") or [])
    return re.compile(r"\b(" + (_alt(words) or "$^") + r")\b", re.I)


def anchor_regex(prof: dict) -> re.Pattern:
    """One of the user's own cities or countries (no remote, no region)."""
    words = city_names(prof) + countries(prof)
    return re.compile(r"\b(" + (_alt(words) or "$^") + r")\w*\b", re.I)


def unspoken_languages(prof: dict) -> list[str]:
    """Languages of the user's target countries (plus the big ones postings
    ask for) that the user does not speak."""
    speaks = set((prof["languages"].get("speaks") or []))
    wanted = []
    for c in countries(prof):
        code = COUNTRY_LANGUAGE.get(c.lower())
        if code and code not in speaks and code not in wanted:
            wanted.append(code)
    return wanted


def language_required_patterns(code: str) -> list[str]:
    eng, native, _ = LANGUAGES[code]
    L = "(" + "|".join([eng] + [n for n in native if " " not in n]) + ")"
    pats = [
        f"fluent {L}", f"native {L}", f"{L}.{{0,20}}\\b(b2|c1|c2)\\b", f"{L} is a must",
        f"{L}.{{0,15}}(mandatory|required|is required|essential)",
        f"(business|full professional)[ -]?fluen\\w* (in |level )?(in )?{L}",
        f"(strong|excellent|very good|professional) (command of |skills in )?{L}",
        f"speak (both )?{L}",
        f"fluen\\w* (in )?(both )?({L}\\s*(&|and)\\s*\\w+|\\w+\\s*(&|and)\\s*{L})",
        f"({L}\\s*(&|and)\\s*\\w+|\\w+\\s*(&|and)\\s*{L}).{{0,40}}(fluent|fluency|required|must|c1|business|skills|proficien)",
        f"(skills|communication|communicate) in (both )?(\\w+\\s*(&|and)\\s*{L}|{L}\\s*(&|and)\\s*\\w+)",
    ]
    return pats + NATIVE_REQUIRED.get(code, [])


def language_allow_patterns(code: str) -> list[str]:
    eng = LANGUAGES[code][0]
    return [f"{eng} is a plus", f"{eng}.{{0,15}}nice to have", f"{eng}.{{0,15}}(is )?(a )?bonus",
            f"no {eng} required", "english is our (working|company) language"]


def outreach_language(prof: dict, country: str = "", location: str = "") -> str:
    """Language to write to someone in: the local language of their country
    when the user speaks it and asked for that, otherwise English (or the
    first language the user speaks)."""
    speaks = list(prof["languages"].get("speaks") or ["en"])
    fallback = "en" if "en" in speaks else speaks[0]
    if not prof["outreach"].get("write_in_local_language", True):
        return fallback
    hay = f"{country} {location}".lower()
    for name, code in COUNTRY_LANGUAGE.items():
        if re.search(rf"\b{re.escape(name)}\b", hay) and code in speaks:
            return code
    for c in prof["cities"]:
        if c["city"].lower() in hay:
            code = COUNTRY_LANGUAGE.get((c.get("country") or "").lower())
            if code in speaks:
                return code
    return fallback


def language_name(code: str) -> str:
    return LANGUAGES.get(code, (code, [], []))[0].capitalize()


# ------------------------------------------------------- config overlays

def _settings(cfg: dict, prof: dict, root: Path) -> dict:
    c = prof["candidate"]
    name = c.get("name") or "Candidate"
    cand = cfg.setdefault("candidate", {})
    cand.update({"name": name, "email": c.get("email", ""), "phone": c.get("phone", ""),
                 "linkedin": c.get("linkedin", "")})
    cand["cv_filename_pattern"] = "{company}/" + re.sub(r"[^A-Za-z0-9]", "", name) + "_{company_slug}.pdf"
    cfg.setdefault("email", {})["from_address"] = c.get("email", "")
    # paths in the repo's settings are relative to the project folder
    paths = cfg.setdefault("paths", {})
    for k, v in list(paths.items()):
        if isinstance(v, str) and v and not Path(v).is_absolute():
            paths[k] = str(root / v)
    # the city-specific job sites only make sense for their city
    cities = [x.lower() for x in city_names(prof)]
    for src in (cfg.get("sources") or {}).values():
        only = (src or {}).get("only_for_city") if isinstance(src, dict) else None
        if only and only.lower() not in cities:
            src["enabled"] = False
    return cfg


def _filters(cfg: dict, prof: dict) -> dict:
    cities, ctrs = city_names(prof), countries(prof)
    loc = cfg.setdefault("location", {})
    if cities:
        loc["geo_id_hint"] = f"{cities[0]}, {ctrs[0] if ctrs else ''}".strip(", ")
        accept = [re.escape(c.lower()) for c in cities]
        for k in ctrs:
            k = re.escape(k.lower())
            accept += [f"remote.*{k}", f"{k}.*remote"]
        if prof["remote"].get("accept"):
            for region in prof["remote"].get("regions") or []:
                accept.append(f"remote.*\\b{re.escape(region.lower())}\\b")
        loc["accept_patterns"] = accept
        loc["remote_requires_anchor"] = True
    hx = cfg.setdefault("hard_exclude", {})
    # languages the postings may demand and the user does not speak
    hx.pop("german_required", None)
    hx.pop("german_title", None)
    pats, allow = [], []
    for code in unspoken_languages(prof):
        pats += language_required_patterns(code)
        allow += language_allow_patterns(code)
    if pats:
        hx["language_required"] = {"scope": "both", "patterns": pats, "allow_if_present": allow}
        # a title that itself names a language the user does not speak
        # ("German-speaking", "deutschsprachig", "native French")
        names = []
        for code in unspoken_languages(prof):
            eng, native, _ = LANGUAGES[code]
            names += [eng] + list(native)
        tpats = []
        if names:
            alt = "|".join(re.escape(n) for n in names)
            tpats += [f"\\b({alt})[- ]?(speaking|speaker|speakers|sprachig\\w*|sprechend\\w*|native|market)\\b",
                      f"\\b(native|fluent|fließend\\w*|muttersprach\\w*)[- ]({alt})\\b",
                      f"\\(({alt})\\)"]
        if "de" in unspoken_languages(prof):
            tpats.append("\\b(dach|vertrieb\\w*|mitarbeiter\\w*|werkstudent\\w*|kundenberat\\w*|referent\\w*|sachbearbeit\\w*|kaufm\\w*|deutschsprach\\w*)\\b")
        if tpats:
            hx["language_title"] = {"scope": "title", "allow_if_present": [], "patterns": tpats}
    # experience
    exp = prof["experience"]
    n = int(exp.get("max_years_required") or 0)
    if n > 0:
        lo = n + 1
        digits = f"[{lo}-9]|1[0-9]" if lo <= 9 else "1[0-9]"
        words = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"][n:]
        hx["too_senior"] = {"scope": "body", "patterns": [
            f"(?<![-–] )(?<![-–])(?<!to )\\b({digits})\\s*\\+?\\s*(-|–|to)?\\s*\\d*\\s*\\+?\\s*years",
            f"(minimum|min\\.?|at least)( of)? ({digits}) years",
            f"\\b({'|'.join(words)})\\+? (or more )?years" if words else "$^",
            f"\\b({digits})\\+?\\s*jahre",
        ]}
    else:
        hx.pop("too_senior", None)
    if not exp.get("exclude_senior_titles", True):
        hx.pop("senior_title", None)
    other = hx.setdefault("other", {"scope": "both", "patterns": []})
    drop = set()
    if exp.get("accept_working_student"):
        drop |= {"werkstudent", "working student"}
    other["patterns"] = [p for p in other.get("patterns", []) if p not in drop]
    ex = prof["exclude"]
    if ex.get("title_patterns"):
        hx["user_title"] = {"scope": "title", "patterns": list(ex["title_patterns"]), "allow_if_present": []}
    if ex.get("body_patterns"):
        hx["user_body"] = {"scope": "body", "patterns": list(ex["body_patterns"]), "allow_if_present": []}
    cfg["company_blocklist"] = list(cfg.get("company_blocklist") or []) + list(ex.get("companies") or [])
    cfg["language_exempt_companies"] = list(prof.get("language_exempt_companies") or [])
    return cfg


def _roles(cfg: dict, prof: dict) -> dict:
    if prof["roles"]:
        cfg["clusters"] = {r["id"]: {"weight": float(r.get("weight", 1.0)), "titles": list(r["titles"])}
                           for r in prof["roles"]}
    sc = cfg.setdefault("scoring", {})
    kw = prof["keywords"]
    if any(kw.get(b) for b in ("strong", "medium", "weak")):
        for band in ("strong", "medium", "weak"):
            sc[f"{band}_patterns"] = list(kw.get(band) or [])
    return cfg


def _writer(cfg: dict, prof: dict) -> dict:
    o, c = prof["outreach"], prof["candidate"]
    name = c.get("name") or "the candidate"
    if o.get("facts"):
        cfg["facts"] = o["facts"]
    if o.get("voice"):
        cfg["voice"] = o["voice"]
    if o.get("rules"):
        cfg["rules"] = o["rules"]
    if o.get("examples"):
        cfg["examples"] = o["examples"]
    fill = {"name": name, "first_name": name.split()[0] if name.split() else name,
            "home_city": home_city(prof) or "their city",
            "languages": ", ".join(language_name(x) for x in prof["languages"].get("speaks") or [])}
    for k in ("facts", "voice", "rules"):
        if isinstance(cfg.get(k), str):
            for a, b in fill.items():
                cfg[k] = cfg[k].replace("{" + a + "}", b)
    for g, t in list((cfg.get("angles") or {}).items()):
        for a, b in fill.items():
            t = t.replace("{" + a + "}", b)
        cfg["angles"][g] = t
    cfg["candidate_name"] = name
    return cfg


def _templates(cfg: dict, prof: dict) -> dict:
    o = prof["outreach"]
    email = cfg.setdefault("email", {})
    if o.get("email_subject"):
        email["subject"] = o["email_subject"]
    if o.get("email_template"):
        email["body"] = o["email_template"]
    if o.get("linkedin_note"):
        cfg["linkedin_note"] = o["linkedin_note"]
    if o.get("linkedin_message"):
        cfg["linkedin_message"] = o["linkedin_message"]
    cfg["translations"] = o.get("translations") or {}
    return cfg


def _contacts(cfg: dict, prof: dict) -> dict:
    words = [w.lower() for w in city_names(prof) + countries(prof)]
    if "germany" in words:
        words.append("deutschland")
    if words:
        cfg.setdefault("location", {})["preferred"] = words
    # who to reach for each role: the department words in their titles, and
    # the titles to search for in Clay
    noise = {"manager", "lead", "senior", "junior", "head", "of", "the", "and", "associate", "intern", "specialist"}
    dept = cfg.get("department_keywords") or {}
    titles = list(cfg.get("clay_search_titles") or [])
    for r in prof["roles"]:
        words = [w.lower() for w in (r.get("departments") or [])] or \
                [w for w in re.findall(r"[a-z]+", r["name"].lower()) if w not in noise and len(w) > 2]
        dept[r["id"]] = words
        extra = list(r.get("contact_titles") or [])
        if not extra:
            for w in words[:2]:
                extra += [f"Head of {w.title()}", f"VP {w.title()}", f"Director of {w.title()}", f"{w.title()} Lead"]
        for t in extra:
            if t not in titles:
                titles.append(t)
    cfg["department_keywords"] = dept
    cfg["clay_search_titles"] = titles
    cfg["title_noise"] = list(cfg.get("title_noise") or []) + [c.lower() for c in city_names(prof)]
    return cfg


def load_config(cfg_dir: str | Path, name: str) -> dict:
    """Read config/<name>.yaml with the profile laid on top."""
    cfg_dir = Path(cfg_dir)
    name = name.removesuffix(".yaml")
    cfg = yaml.safe_load((cfg_dir / f"{name}.yaml").read_text(encoding="utf-8")) or {}
    prof = load_profile(cfg_dir)
    root = cfg_dir.resolve().parent
    if name == "settings":
        return _settings(cfg, prof, root)
    if name == "filters":
        return _filters(cfg, prof)
    if name == "roles":
        return _roles(cfg, prof)
    if name == "writer":
        return _writer(cfg, prof)
    if name == "templates":
        return _templates(cfg, prof)
    if name == "contacts":
        return _contacts(cfg, prof)
    return cfg
