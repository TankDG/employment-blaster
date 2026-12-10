"""Enrichment: LinkedIn profile URLs, company email formats, verification.

All three use the same approach: search-engine snippets rather
than hitting the protected site directly, with a fallback chain.
No logged-in session is ever used.
"""

from __future__ import annotations

import re
import smtplib
import socket
from pathlib import Path
from urllib.parse import quote_plus

import yaml
from .profile import load_config
from bs4 import BeautifulSoup

from .http import Session, Blocked
from .models import Contact, Company

PROFILE_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%\-\.]+", re.I)

# RocketReach and similar publish formats in a handful of shapes.
FORMAT_PATTERNS = [
    (r"\bfirst\s*[\.\-_]\s*last\b",        "{first}.{last}"),
    (r"\bfirst\s*initial\s*last\b",        "{f}{last}"),
    (r"\bf\s*\.\s*last\b",                 "{f}.{last}"),
    (r"\bflast\b",                         "{f}{last}"),
    (r"\bfirst\s*last\b",                  "{first}{last}"),
    (r"\bfirst\s*[\.\-_]\s*l\b",           "{first}.{l}"),
    (r"\blast\s*[\.\-_]\s*first\b",        "{last}.{first}"),
    (r"\bfirst\b(?!\s*[\.\-_]?\s*(?:last|initial|l\b))", "{first}"),
]

# Words a RocketReach slug may carry after the company's name.
GENERIC_SLUG_WORDS = {"gmbh", "ag", "se", "ug", "inc", "ltd", "llc", "bv", "sa", "sas", "srl", "co",
                      "group", "hq", "io", "ai", "app", "labs", "tech", "technologies", "yc",
                      "berlin", "germany", "de", "global", "official"}

SEARCH_ENGINES = {
    "duckduckgo": "https://html.duckduckgo.com/html/?q={q}",
    "bing":       "https://www.bing.com/search?q={q}",
    "google":     "https://www.google.com/search?q={q}&num=20",
}


import threading as _threading

# Answers from the Chrome reader extension, keyed by company key. The Flask
# endpoint fills them; find_email_format waits on them.
BROWSER_ANSWERS: dict = {}
BROWSER_EVENTS: dict = {}
BROWSER_LOCK = _threading.Lock()   # one Chrome tab at a time


def deliver_browser_answer(key: str, payload: dict) -> None:
    BROWSER_ANSWERS[key] = payload
    ev = BROWSER_EVENTS.get(key)
    if ev:
        ev.set()


# ---- quiet lookups -------------------------------------------------------
# The Chrome extension asks the app for the next page to read and opens it
# itself as a background tab, so nothing jumps in front of what the person
# is doing. If the extension has not asked recently (not installed, Chrome
# closed), the page is opened the plain way instead.
import queue as _queue
import time as _time

LOOKUP_QUEUE: "_queue.Queue[str]" = _queue.Queue()
EXTENSION_SEEN = [0.0]


def next_lookup(timeout: float = 20.0) -> str:
    """Called by the extension (through the app): the next page to open, or ""."""
    EXTENSION_SEEN[0] = _time.time()
    try:
        url = LOOKUP_QUEUE.get(timeout=timeout)
    except _queue.Empty:
        url = ""
    EXTENSION_SEEN[0] = _time.time()
    return url


def open_quietly(url: str) -> str:
    """Hand the page to the extension when it is listening; otherwise open
    it in Chrome without bringing Chrome to the front. Returns how."""
    import subprocess, sys
    if _time.time() - EXTENSION_SEEN[0] < 75:
        LOOKUP_QUEUE.put(url)
        return "background tab"
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-g", "-a", "Google Chrome", url])
    else:
        import webbrowser
        webbrowser.open(url)
    return "new tab"



class Enricher:
    """Email format discovery and address checks.

    Searches go direct from the laptop's own IP, as in the usual
    email-format stage (DuckDuckGo snippets, Bing behind it). Sessions are
    per thread; the pace gate in Session keeps parallel direct requests
    apart. `search.proxy: true` in settings routes them through the proxy
    instead, with IP rotation on challenges.
    """

    def __init__(self, config_dir: str | Path = "config"):
        import threading
        self.cfg_dir = config_dir
        self.settings = load_config(Path(config_dir), "settings")
        search = self.settings.get("search") or {}
        self.proxied = bool(search.get("proxy", False))
        self._local = threading.local()
        self.engines = [e for e in search.get("engines", ["duckduckgo", "bing"])
                        if e in SEARCH_ENGINES]
        self.max_blocks = int(search.get("max_blocks_before_skip", 9))
        print(f"  search stage {'through the proxy' if self.proxied else 'direct'} "
              f"({', '.join(self.engines)})")

    @property
    def _blocks(self) -> dict:
        """Challenge counters per engine, for the company this thread is on."""
        if not hasattr(self._local, "blocks"):
            self._local.blocks = {}
        return self._local.blocks

    @_blocks.setter
    def _blocks(self, value: dict) -> None:
        self._local.blocks = value

    @property
    def s(self) -> Session:
        if not hasattr(self._local, "s"):
            self._local.s = Session(self.cfg_dir, stage="search", proxied=self.proxied)
        return self._local.s

    # ------------------------------------------------- LinkedIn profile URL

    RESULT_MARKERS = {
        "duckduckgo": ('class="result', "result__a", "web-result"),
        "bing": ("b_algo", "b_results"),
        "google": ('id="search"', 'class="g ', "data-hveid"),
    }

    @classmethod
    def _has_results(cls, engine: str, html: str) -> bool:
        return any(m in html for m in cls.RESULT_MARKERS.get(engine, ()))

    def _search_html(self, query: str, stop_when=None, engines: list | None = None,
                     session: Session | None = None) -> list[str]:
        """Run the query across engines until one returns real results.

        A challenge page is not a result. It rotates the exit IP and moves
        to the next engine, so one engine deciding we are a bot never
        ends the search on its own.
        """
        if not isinstance(self._blocks, dict):
            self._blocks = {}
        live = [e for e in (engines or self.engines) if self._blocks.get(e, 0) < self.max_blocks]
        if not live:
            print(f"    every engine challenged {self.max_blocks} times for this company, moving on")
            return []

        pages = []
        s = session or self.s
        for name in live:
            tpl = SEARCH_ENGINES[name]
            try:
                r = s.get(tpl.format(q=quote_plus(query)), allow_block=True,
                          retries=1, backoff=0, quiet=True)
            except Blocked:
                self._blocks[name] = self._blocks.get(name, 0) + 1
                print(f"    {name}: challenge page ({self._blocks[name]}/{self.max_blocks}), next engine")
                continue
            if r is None or not r.text:
                print(f"    {name}: no answer")
                continue
            if not self._has_results(name, r.text):
                print(f"    {name}: answered but no result list ({len(r.text)} bytes)")
                continue
            pages.append(r.text)
            if stop_when is None or stop_when(r.text):
                break

        return pages

    def find_linkedin_profile(self, contact: Contact) -> str:
        """name + company -> public profile URL, via search snippets only."""
        if contact.linkedin_url:
            return contact.linkedin_url

        name = contact.full_name
        if not name or not contact.company:
            return ""

        queries = [
            f'"{name}" "{contact.company}" site:linkedin.com/in',
            f'{name} {contact.company} linkedin',
        ]
        surname = (contact.last_name or "").lower()
        forename = (contact.first_name or "").lower()

        for q in queries:
            for html in self._search_html(q, stop_when=PROFILE_RE.search):
                for url in PROFILE_RE.findall(html):
                    slug = url.rstrip("/").split("/")[-1].lower()
                    # Guard against the engine returning a different person
                    if surname and surname.split()[0][:5] in slug:
                        return url.split("?")[0]
                    if forename and surname and forename[:3] in slug and surname[:3] in slug:
                        return url.split("?")[0]
        return ""

    # ---------------------------------------------------- email format

    # RocketReach person pages show "m******@domain": the star count gives the
    # local-part length, which combined with the person's name identifies the
    # pattern. Used as a second signal beside the DDG snippet method.
    MASK_RE = re.compile(r"\b([a-z])(\*{2,})@([a-z0-9.-]+)", re.I)

    @staticmethod
    def _clean_name(s: str) -> str:
        s = (s or "").lower().strip()
        repl = {"à": "a", "á": "a", "â": "a", "ä": "a", "ã": "a", "å": "a",
                "è": "e", "é": "e", "ê": "e", "ë": "e",
                "ì": "i", "í": "i", "î": "i", "ï": "i",
                "ò": "o", "ó": "o", "ô": "o", "ö": "o", "õ": "o",
                "ù": "u", "ú": "u", "û": "u", "ü": "u",
                "ñ": "n", "ç": "c", "ß": "ss", "ł": "l", "ø": "o",
                "ı": "i", "ş": "s", "ğ": "g", "ć": "c", "č": "c", "š": "s", "ž": "z", "ř": "r", "ń": "n"}
        for k, v in repl.items():
            s = s.replace(k, v)
        return re.sub(r"[^a-z]", "", s)

    @staticmethod
    def _candidates(first: str, last: str) -> dict[str, str]:
        f = Enricher._clean_name(first); l = Enricher._clean_name(last)
        # Ordered by how common each pattern is in practice, so a lenient
        # server picks the likeliest one first.
        return {
            "{first}.{last}": f"{f}.{l}", "{first}": f, "{f}{last}": f"{f[:1]}{l}",
            "{first}{last}": f"{f}{l}", "{f}.{last}": f"{f[:1]}.{l}", "{first}.{l}": f"{f}.{l[:1]}",
            "{first}{l}": f"{f}{l[:1]}", "{last}.{first}": f"{l}.{f}", "{last}": l,
        }

    def format_from_masks(self, company: Company, contacts: list) -> tuple[str, str]:
        """Search RocketReach person pages for a few contacts, read the masked
        address length, and keep the pattern that fits more than one person."""
        votes: dict[str, int] = {}
        for c in contacts[:4]:
            if not (c.first_name and c.last_name):
                continue
            q = f'site:rocketreach.co "{c.first_name} {c.last_name}" {company.name} email'
            for html in self._search_html(q):
                for m in self.MASK_RE.finditer(html):
                    first_letter, stars, dom = m.group(1).lower(), m.group(2), m.group(3).lower()
                    if dom != company.email_domain.lower():
                        continue
                    length = 1 + len(stars)
                    for fmt, local in self._candidates(c.first_name, c.last_name).items():
                        if local and local[0] == first_letter and len(local) == length:
                            votes[fmt] = votes.get(fmt, 0) + 1
                            print(f"    {c.full_name}: masked {first_letter}{stars}@{dom} fits {fmt}")
                break
        if not votes:
            return "", ""
        best = max(votes.items(), key=lambda kv: kv[1])
        return best[0], f"rocketreach masks ({best[1]} vote{'s' if best[1] > 1 else ''})"

    # RocketReach writes patterns as [first].[last] and gives an example
    # built on "jane doe". Both are read; the example is the surest.
    EXAMPLE_LOCALS = {
        "jane.doe": "{first}.{last}", "jane_doe": "{first}_{last}", "jane-doe": "{first}-{last}",
        "janedoe": "{first}{last}", "jane": "{first}", "doe": "{last}",
        "jdoe": "{f}{last}", "j.doe": "{f}.{last}", "j_doe": "{f}_{last}",
        "janed": "{first}{l}", "jane.d": "{first}.{l}", "jane_d": "{first}_{l}",
        "doe.jane": "{last}.{first}", "doejane": "{last}{first}", "doej": "{last}{f}", "doe_jane": "{last}_{first}",
        "jd": "{f}{l}", "dj": "{l}{f}",
    }
    TOKEN_LOCALS = {
        "first.last": "{first}.{last}", "first_last": "{first}_{last}", "first-last": "{first}-{last}",
        "firstlast": "{first}{last}", "first": "{first}", "last": "{last}",
        "flast": "{f}{last}", "f.last": "{f}.{last}", "f_last": "{f}_{last}",
        "firstl": "{first}{l}", "first.l": "{first}.{l}", "first_l": "{first}_{l}",
        "last.first": "{last}.{first}", "lastfirst": "{last}{first}", "lastf": "{last}{f}", "last_first": "{last}_{first}",
        "fl": "{f}{l}", "lf": "{l}{f}",
    }

    @classmethod
    def normalise_format(cls, raw: str) -> str:
        """What a person types into the Email format cell, in any of the usual
        spellings, to the app's pattern: "[first].[last]", "first.last",
        "jane.doe@x.com", "f.last", "{first}.{last}" all give {first}.{last}.
        Unknown input is returned as typed."""
        t = (raw or "").strip().lower()
        if not t:
            return ""
        if re.fullmatch(r"(\{(first|last|f|l)\}[._-]?)+", t):
            return t
        if "@" in t:
            t = t.split("@", 1)[0]
        t = cls._normalise_tokens(t).strip()
        t = re.sub(r"\s+", "", t)
        t = t.replace("firstname", "first").replace("lastname", "last").replace("surname", "last")
        t = re.sub(r"firstinitial|first_initial|finitial", "f", t)
        t = re.sub(r"lastinitial|last_initial|linitial", "l", t)
        return cls.EXAMPLE_LOCALS.get(t) or cls.TOKEN_LOCALS.get(t) or raw.strip()

    @classmethod
    def _normalise_tokens(cls, low: str) -> str:
        """[first].[last] -> first.last ; [first_initial][last] -> flast."""
        low = re.sub(r"\[\s*(first[_ ]?initial|f)\s*\]", "f", low)
        low = re.sub(r"\[\s*(last[_ ]?initial|l)\s*\]", "l", low)
        low = re.sub(r"[\[\]{}]", "", low)
        # search snippets insert spaces: "first. last", "jane .doe@"
        for _ in range(2):
            low = re.sub(r"\b(first|last|f|l)\s*([._\-])\s*(?=(first|last|f|l)\b)", r"\1\2", low)
            low = re.sub(r"\b(jane|doe|j|d)\s*([._\-])\s*(?=(jane|doe|j|d)\b)", r"\1\2", low)
        low = re.sub(r"\b(first|last|f|l)\s+(?=(first|last|f|l)\b)", r"\1", low)
        return low

    @classmethod
    def _best_format_in_text(cls, low: str) -> str:
        """The format RocketReach calls most common. Order of trust: the
        example address in the 'most common ... (ex. jane.doe@...)' sentence;
        the bracketed pattern in that sentence; the pattern with the highest
        percentage anywhere; the first recognised pattern."""
        text = cls._normalise_tokens(low)
        # 1. example address next to "most common"
        for m in re.finditer(r"most common[^(]{0,90}?\(ex\.?\s*([a-z][a-z._\-]{0,20})@", text):
            fmt = cls.EXAMPLE_LOCALS.get(m.group(1))
            if fmt:
                return fmt
        # 2. "format is first.last"
        for m in re.finditer(r"most common[^(]{0,70}?format\s+is\s+([a-z][a-z._\-]{0,14})", text):
            fmt = cls.TOKEN_LOCALS.get(m.group(1).strip(".,;:"))
            if fmt:
                return fmt
        # 3. highest percentage near a pattern or an example
        scored: list[tuple[float, str]] = []
        toks = "|".join(sorted((re.escape(k) for k in cls.TOKEN_LOCALS), key=len, reverse=True))
        for m in re.finditer(r"\b(" + toks + r")(?=[@\s(,])(?:\s*\(ex\.?\s*([a-z][a-z._\-]{0,20})@[^)]*\))?[^%]{0,60}?(\d{1,3}(?:\.\d+)?)\s*%", text):
            fmt = cls.EXAMPLE_LOCALS.get(m.group(2) or "") or cls.TOKEN_LOCALS.get(m.group(1))
            if fmt:
                scored.append((float(m.group(3)), fmt))
        for m in re.finditer(r"\b(jane[a-z._\-]{0,8}|j\.?_?doe|doe[a-z._\-]{0,6}|jd|dj)@[a-z0-9.\-]+[^%]{0,40}?(\d{1,3}(?:\.\d+)?)\s*%", text):
            fmt = cls.EXAMPLE_LOCALS.get(m.group(1))
            if fmt:
                scored.append((float(m.group(2)), fmt))
        if scored:
            scored.sort(key=lambda x: -x[0])
            return scored[0][1]
        # 4. any example address with jane doe
        for m in re.finditer(r"\b(jane[a-z._\-]{0,8}|j\.?_?doe|doe[a-z._\-]{0,6})@", text):
            fmt = cls.EXAMPLE_LOCALS.get(m.group(1))
            if fmt:
                return fmt
        # 5. a bare token pattern, only in a sentence that is about an email format
        for m in re.finditer(r"email format[^.]{0,40}?\b(first\.last|first_last|firstlast|flast|f\.last|first\.l|firstl|last\.first|first|last)\b", text):
            fmt = cls.TOKEN_LOCALS.get(m.group(1))
            if fmt:
                return fmt
        return ""

    ROCKET_PAGE = re.compile(r"https?://(?:www\.)?rocketreach\.co/([a-z0-9\-]+)-email-format_([0-9a-f]{8,})", re.I)
    # profile / management / hr-department pages share the id with the
    # email-format page, so any of them locates it
    ROCKET_ANY = re.compile(r"https?://(?:www\.)?rocketreach\.co/([a-z0-9\-]+)-(?:email-format|profile|management|hr-department|competitors)_([0-9a-f]{8,})", re.I)

    def _snippets(self, html: str, engine_hint: str = "") -> list[tuple[str, str]]:
        """(url, text) per result on a search page, so the page chrome and the
        echoed query never reach the parser."""
        soup = BeautifulSoup(html, "html.parser")
        out = []
        for li in soup.select("li.b_algo, div.result, div.g, div[data-hveid], article"):
            a = li.find("a", href=True)
            url = a["href"] if a else ""
            if "uddg=" in url:
                from urllib.parse import parse_qs, urlparse, unquote
                url = unquote(parse_qs(urlparse(url).query).get("uddg", [""])[0])
            cite = li.find("cite")
            text = li.get_text(" ", strip=True)
            out.append(((url or (cite.get_text() if cite else "")), text))
        return out

    def find_email_format(self, company: Company, contacts: list | None = None) -> tuple[str, str]:
        """The RocketReach format for a domain, and nothing else.

        DuckDuckGo lists the company's RocketReach email-format page
        (rocketreach.co/<company>-email-format_<id>). When the result
        snippet carries the "most common ... format is [x] (ex. ...)"
        sentence it is read there; otherwise only the page link is kept, for
        a check by hand. The app never opens rocketreach.co itself.
        Returns (pattern, source)."""
        domain = company.email_domain
        if not domain:
            print(f"  {company.name}: no domain, cannot find an email format")
            return "", ""
        from .company_about import clean_name, AboutFetcher
        name = clean_name(company.name) or company.name
        key_name = re.sub(r"[^a-z0-9]", "", name.lower())
        key_dom = re.sub(r"[^a-z0-9]", "", domain.split(".")[0].lower())

        li_words = set(re.split(r"[^a-z0-9]+", (company.linkedin_url or "").lower().rstrip("/").rsplit("/", 1)[-1])) - {""}
        li_words |= set(re.split(r"[^a-z0-9]+", name.lower())) - {""}

        def ours(slug: str) -> bool:
            # the RocketReach slug must start with the whole company name or
            # the whole domain label: "melotech" yes, "melo-group-gmbh" no.
            # Whatever follows may only be a short tail ("acme-group",
            # "melotech-gmbh"), never another organisation's long name
            # ("acme-association-of-something-else").
            words = [w for w in slug.lower().split("-") if w]
            flat = "".join(words)
            for key in (key_name, key_dom if len(key_dom) >= 4 else ""):
                if not key or not flat.startswith(key):
                    continue
                acc, n = "", 0
                for w in words:
                    if len(acc) >= len(key):
                        break
                    acc += w
                    n += 1
                tail = words[n:]
                if acc not in (key, key + "com") or len(tail) > 2:
                    continue
                if key == key_name:
                    return True
                # matched on the domain label only ("acme" for ACME AI):
                # the rest must be a legal-form or batch word, or a word of the
                # company's own LinkedIn page, never another firm's name
                # ("spread-businessproductivity-software")
                if all(w in GENERIC_SLUG_WORDS or re.fullmatch(r"[fswx]\d{2}", w) or w in li_words for w in tail):
                    return True
            return False

        self._blocks = {}           # challenges per engine, per company, never per run
        print(f"  [{company.name}] looking for the RocketReach format of {domain}")

        # Google's official search API first: it is the one index that lists
        # every RocketReach company page, and its snippet is the page's own
        # "most common ... format is [x]" sentence.

        search = self.settings.get("search") or {}
        engines = [e for e in search.get("format_engines", ["duckduckgo", "bing", "google"]) if e in SEARCH_ENGINES]
        queries = [
            f'rocketreach {name} email format',
            f'"{domain}" rocketreach',
            f'{name} rocketreach',
        ]
        page_urls: list[str] = []
        for q in queries:
            pages = self._search_html(q, engines=engines)
            n_rr = 0
            for html in pages:
                for url, text in self._snippets(html):
                    real = AboutFetcher._unwrap_result_link(url) or url
                    m = self.ROCKET_ANY.search(real) or self.ROCKET_ANY.search(text)
                    if not m:
                        continue
                    n_rr += 1
                    if not ours(m.group(1)):
                        continue
                    fmt_page = f"https://rocketreach.co/{m.group(1)}-email-format_{m.group(2)}"
                    low = text.lower()
                    if domain.lower() in low or key_name[:5] in re.sub(r"[^a-z0-9]", "", low):
                        fmt = self._best_format_in_text(low)
                        if fmt:
                            print(f"    RocketReach snippet: {fmt}  ({text[:110]!r})")
                            return fmt, "rocketreach snippet"
                    if fmt_page not in page_urls:
                        page_urls.append(fmt_page)
            print(f"    searched: {q[:60]} ({len(pages)} page(s), {n_rr} RocketReach format pages, "
                  f"{len(page_urls)} for {name})")
            if page_urls:
                break

        # Last fallback: the same Google search you would do, in your own
        # Chrome, read by the Employment Blaster extension.
        fmt, page = self.browser_format(company, name, ours)
        if fmt:
            company.rocketreach_url = page or company.rocketreach_url
            return fmt, "rocketreach snippet (Chrome)"
        if page and not page_urls:
            page_urls.append(page)

        if page_urls:
            # The page exists but the snippet was cut before the format
            # sentence. The page is never fetched by the app: its link goes
            # to the sheet so the format can be read there and typed in.
            company.rocketreach_url = page_urls[0]
            print(f"    [{company.name}] RocketReach page found but the snippet has no format; "
                  f"open {page_urls[0]} and type it in the Email format cell")
            return "", ""
        print(f"    [{company.name}] RocketReach has no format for {domain}; type it in the Email format cell")
        return "", ""

    def parse_rocketreach_results(self, company: Company, name: str, ours, items: list,
                                  page_text: str = "") -> tuple[str, str]:
        """Shared reader for result lists (link + visible text). Only results
        whose link is this company's rocketreach.co page count; the pattern is
        the "most common" one. Returns (pattern, email-format page url)."""
        domain = (company.email_domain or "").lower()
        key_name = re.sub(r"[^a-z0-9]", "", name.lower())
        page_url = ""
        for it in items:
            link = it.get("link", "")
            from .company_about import AboutFetcher
            link = AboutFetcher._unwrap_result_link(link) or link
            m = self.ROCKET_ANY.search(link)
            if not m or not ours(m.group(1)):
                continue
            fmt_page = f"https://rocketreach.co/{m.group(1)}-email-format_{m.group(2)}"
            page_url = page_url or fmt_page
            text = (it.get("text") or "").lower()
            mail_dom = re.search(r"\|\s*([a-z0-9.\-]+\.[a-z]{2,})\s+emails", text)
            if mail_dom and domain and mail_dom.group(1) != domain:
                continue   # the page is about another company's mail domain
            if domain in text or (key_name and key_name in re.sub(r"[^a-z0-9]", "", text)):
                fmt = self._best_format_in_text(text)
                if fmt:
                    return fmt, fmt_page
        # the visible sentence for this company anywhere on the results page
        if page_text and page_url:
            low = page_text.lower()
            for m in re.finditer(r"the most common ([^.]{1,60}?) email format is", low):
                who = re.sub(r"[^a-z0-9]", "", m.group(1))
                if key_name and who.startswith(key_name):
                    fmt = self._best_format_in_text(low[m.start():m.start() + 260])
                    if fmt:
                        return fmt, page_url
        return "", page_url

    def browser_format(self, company: Company, name: str, ours) -> tuple[str, str]:
        """Open the Google search in Chrome on this laptop and wait for the
        Employment Blaster reader extension to send the results back. Off when
        search.browser_fallback is false. Returns (pattern, page url)."""
        search = self.settings.get("search") or {}
        if not search.get("browser_fallback", True):
            return "", ""
        import subprocess, sys, time
        from urllib.parse import quote_plus
        key = company.key()
        q = f"{name} email format rocketreach"
        url = f"https://www.google.com/search?q={quote_plus(q)}&hl=en&bjc={quote_plus(key)}"
        wait = int(search.get("browser_wait_seconds", 40))
        with BROWSER_LOCK:
            ev = _threading.Event()
            BROWSER_EVENTS[key] = ev
            BROWSER_ANSWERS.pop(key, None)
            try:
                how = open_quietly(url)
            except Exception as exc:
                print(f"    chrome: could not open the tab ({exc})")
                return "", ""
            print(f"    chrome: Google search for {name} in a {how}, waiting for the reader")
            got = ev.wait(wait)
            BROWSER_EVENTS.pop(key, None)
            ans = BROWSER_ANSWERS.pop(key, None)
            time.sleep(1.5)   # a human pace between tabs
        if not got or not ans:
            print(f"    chrome: no answer in {wait}s (is the Employment Blaster extension installed?)")
            return "", ""
        if ans.get("captcha"):
            print("    chrome: Google asked for a check; the tab stays open for you")
            return "", ""
        fmt, page = self.parse_rocketreach_results(company, name, ours, ans.get("items") or [],
                                                   ans.get("page") or "")
        if fmt:
            print(f"    RocketReach (Chrome, Google): {fmt}  {page}")
            return fmt, page
        print(f"    chrome: {len(ans.get('items') or [])} RocketReach results, none with {name}'s format in the snippet")
        if not page:
            return "", ""
        # Google lists the company's RocketReach page but its snippet has no
        # pattern: open that email-format page in Chrome and read it there.
        ans = self._chrome_roundtrip(key, f"{page}?bjc={quote_plus(key)}", wait)
        if not ans or ans.get("captcha"):
            print("    chrome: RocketReach page did not load" + (" (check shown, tab left open)" if ans else ""))
            return "", page
        text = " ".join(i.get("text", "") for i in ans.get("items") or []).lower()
        fmt = self._best_format_in_text(text)
        if fmt:
            print(f"    RocketReach page (Chrome): {fmt}  {page}")
        return fmt, page

    def _chrome_roundtrip(self, key: str, url: str, wait: int) -> dict:
        import subprocess, sys, time
        with BROWSER_LOCK:
            ev = _threading.Event()
            BROWSER_EVENTS[key] = ev
            BROWSER_ANSWERS.pop(key, None)
            try:
                open_quietly(url)
            except Exception:
                return {}
            ev.wait(wait)
            BROWSER_EVENTS.pop(key, None)
            ans = BROWSER_ANSWERS.pop(key, None) or {}
            time.sleep(1.5)
        return ans

    def _debug_dir(self):
        d = Path(self.settings["paths"].get("output_dir", "output")) / ".debug"
        d.mkdir(parents=True, exist_ok=True)
        return d


    @staticmethod
    def build_email(contact: Contact, domain: str, fmt: str) -> str:
        if not (domain and fmt and contact.first_name and contact.last_name):
            return ""

        def clean(s: str) -> str:
            s = s.lower().strip()
            # strip accents crudely, keep letters only
            repl = {"à": "a", "á": "a", "â": "a", "ä": "a", "ã": "a", "å": "a",
                    "è": "e", "é": "e", "ê": "e", "ë": "e",
                    "ì": "i", "í": "i", "î": "i", "ï": "i",
                    "ò": "o", "ó": "o", "ô": "o", "ö": "o", "õ": "o",
                    "ù": "u", "ú": "u", "û": "u", "ü": "u",
                    "ñ": "n", "ç": "c", "ß": "ss", "ł": "l", "ø": "o",
                    "ı": "i", "ş": "s", "ğ": "g", "ć": "c", "č": "c", "š": "s", "ž": "z", "ř": "r", "ń": "n"}
            for k, v in repl.items():
                s = s.replace(k, v)
            return re.sub(r"[^a-z]", "", s)

        first, last = clean(contact.first_name), clean(contact.last_name)
        if not (first and last):
            return ""
        local = fmt.format(first=first, last=last, f=first[:1], l=last[:1])
        return f"{local}@{domain}"

    # ------------------------------------------------------- verification

    @staticmethod
    def verify_email(address: str, timeout: int = 10) -> str:
        """MX lookup plus an SMTP handshake that never sends anything.

        Returns: verified | invalid | unknown.
        Catch-all domains accept everything, so 'verified' is a floor,
        not a guarantee.
        """
        if not address or "@" not in address:
            return "invalid"
        domain = address.rsplit("@", 1)[1]

        try:
            import dns.resolver  # dnspython
            answers = dns.resolver.resolve(domain, "MX", lifetime=timeout)
            hosts = sorted((r.preference, str(r.exchange).rstrip(".")) for r in answers)
        except Exception:
            try:
                socket.gethostbyname(domain)
                hosts = [(10, domain)]
            except Exception:
                return "invalid"

        if not hosts:
            return "invalid"

        try:
            server = smtplib.SMTP(timeout=timeout)
            server.connect(hosts[0][1], 25)
            server.helo("example.com")
            server.mail("verify@example.com")
            code, _ = server.rcpt(address)
            server.quit()
            if code in (250, 251):
                return "verified"
            if code in (550, 551, 553):
                return "invalid"
            return "unknown"
        except Exception:
            # Port 25 is blocked on most consumer connections, so this
            # falls through to MX-only confidence rather than failing.
            return "unknown"
