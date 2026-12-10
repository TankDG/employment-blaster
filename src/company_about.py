"""Company facts from the LinkedIn About page, with a fallback chain.

This is the two-pool pattern: fetch the
company page through the residential proxy, and when LinkedIn refuses,
fall back to the Wayback Machine, then Bing, then Google.

What we want off it: the website (which gives us the email domain),
headcount, industry and HQ.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from urllib.parse import quote_plus, urlparse, parse_qs, unquote

import yaml
from .profile import load_config, load_profile, home_city


def _home() -> str:
    return home_city(load_profile("config"))
from bs4 import BeautifulSoup

from .enrich import SEARCH_ENGINES
from .http import Session, Blocked
from .models import Company

WAYBACK_CDX = "https://web.archive.org/cdx/search/cdx"
MAX_SNAPSHOT_AGE_MONTHS = 56          # snapshots older than this are ignored

# Words that are part of a company's legal or display name but never of
# its domain. Stripped before guessing or searching.
NAME_NOISE = re.compile(
    r"\b(gmbh|ag|se|ug|kg|inc|llc|ltd|limited|corp|plc|bv|sas|srl|spa|oy|ab|"
    r"makers of [\w ]+|yc\s*[swf]\d{2}|y\s*combinator)\b", re.I)


def clean_name(name: str) -> str:
    """'Acme (YC F24)' -> 'Acme'; 'acme, makers of Rocket' -> 'acme'."""
    n = re.sub(r"\(.*?\)|\[.*?\]", " ", name or "")
    n = n.split(",")[0].split(" | ")[0].split(" - ")[0]
    n = NAME_NOISE.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip(" .-")

JUNK_HOSTS = {
    "linkedin.com", "lnkd.in", "bit.ly", "goo.gl", "facebook.com", "twitter.com",
    "x.com", "instagram.com", "youtube.com", "crunchbase.com", "glassdoor.com",
    "indeed.com", "wikipedia.org", "github.com", "apple.com", "google.com",
    "play.google.com", "apps.apple.com", "medium.com", "notion.so",
}


SUBDOMAIN_NOISE = {"www", "careers", "career", "jobs", "job", "join", "apply", "app", "web",
                   "de", "en", "eu", "us", "uk", "blog", "news", "shop", "my", "get", "go",
                   "hire", "hiring", "work", "team", "about", "info", "home", "m", "mobile"}
SECOND_LEVEL = {"co.uk", "com.au", "co.nz", "com.br", "co.jp", "co.in", "com.mx", "org.uk"}


def root_domain(host: str) -> str:
    """careers.platotech.com -> platotech.com, jobs.x.co.uk -> x.co.uk.
    Only well-known noise prefixes are stripped, so a real brand subdomain
    like rocket.acme.ai is left alone."""
    h = (host or "").lower().strip(".")
    parts = h.split(".")
    if len(parts) < 3:
        return h
    base_len = 3 if ".".join(parts[-2:]) in SECOND_LEVEL else 2
    while len(parts) > base_len and parts[0] in SUBDOMAIN_NOISE:
        parts = parts[1:]
    return ".".join(parts)


def host_of(url: str) -> str:
    if not url:
        return ""
    try:
        h = urlparse(url if "//" in url else f"https://{url}").netloc.lower()
    except ValueError:
        return ""
    h = h.split(":")[0]
    h = root_domain(h)
    return "" if any(h == j or h.endswith("." + j) for j in JUNK_HOSTS) else h


class AboutFetcher:
    """Two pools, per company:

    Pool 1  the LinkedIn About page through the residential proxy, a new
            exit IP per attempt, two attempts per host.
    Pool 2  direct, no proxy, from the laptop's own IP: Wayback CDX
            snapshot of that About page, then Bing, then Google, looking
            for the company's own site. The domain guess is the last resort
            and only counts when the page names the company.

    Sessions are per thread so several companies can run at once. Route
    hit rates are kept in the cache and decide the order for the next
    company, so what works gets tried first.
    """

    ROUTES = ("linkedin", "search", "wayback", "guess")

    def __init__(self, config_dir: str | Path = "config"):
        cfg = Path(config_dir)
        self.cfg_dir = config_dir
        self.settings = load_config(cfg, "settings")
        search = self.settings.get("search") or {}
        self.engines = [e for e in search.get("domain_engines", ["bing", "google"])
                        if e in SEARCH_ENGINES]
        self._local = threading.local()
        cache = Path(self.settings["paths"].get("cache_dir", ".cache"))
        self.stats_path = cache / "route_stats.json"
        self._stats_lock = threading.Lock()
        self.stats = self._load_stats()

    # per-thread sessions
    @property
    def li(self) -> Session:
        if not hasattr(self._local, "li"):
            self._local.li = Session(self.cfg_dir, stage="linkedin_guest", proxied=True)
        return self._local.li

    @property
    def direct(self) -> Session:
        if not hasattr(self._local, "direct"):
            self._local.direct = Session(self.cfg_dir, stage="direct", proxied=False)
        return self._local.direct

    # ------------------------------------------------------- route stats

    def _load_stats(self) -> dict:
        try:
            return json.loads(self.stats_path.read_text())
        except Exception:
            # priors: LinkedIn and search are the workhorses
            return {"linkedin": [1, 2], "search": [1, 2], "wayback": [0, 1], "guess": [0, 1]}

    def _record(self, route: str, hit: bool) -> None:
        with self._stats_lock:
            h, t = self.stats.get(route, [0, 0])
            self.stats[route] = [h + (1 if hit else 0), t + 1]
            try:
                self.stats_path.parent.mkdir(parents=True, exist_ok=True)
                self.stats_path.write_text(json.dumps(self.stats))
            except Exception:
                pass

    def route_order(self) -> list[str]:
        def rate(r):
            h, t = self.stats.get(r, [0, 1])
            return (h + 0.5) / (t + 1)
        order = sorted(self.ROUTES[:3], key=rate, reverse=True)
        return order + ["guess"]          # the guess is always last

    # ------------------------------------------------------ pool 1: direct

    WEBSITE_PATTERNS = (
        # the About page's Website row, wrapped in LinkedIn's redirect
        r'about_website[^>]{0,400}?href="https://www\.linkedin\.com/redir/redirect\?url=([^"&]+)',
        r'href="https://www\.linkedin\.com/redir/redirect\?url=([^"&]+)[^"]*"[^>]{0,400}?about_website',
        # the same link without the wrapper
        r'about_website[^>]{0,400}?href="(https?://[^"?]+)',
        # any redirect-wrapped outbound link near the word Website
        r'Website[\s\S]{0,600}?redir/redirect\?url=([^"&]+)',
    )

    @classmethod
    def _website_from_raw(cls, html: str) -> str:
        """Regex straight over the markup, before and after HTML-unescaping,
        because LinkedIn sometimes ships the About block inside an escaped
        <code> element that a DOM parser reads as plain text."""
        import html as html_mod
        for text in (html, html_mod.unescape(html)):
            for pat in cls.WEBSITE_PATTERNS:
                for m in re.finditer(pat, text, re.IGNORECASE):
                    raw = unquote(m.group(1))
                    h = host_of(raw)
                    if h:
                        return h
        return ""

    def _parse_about(self, html: str) -> dict:
        """Read what we need off a LinkedIn company page."""
        out: dict = {}
        if d := self._website_from_raw(html):
            out["domain"] = d
        soup = BeautifulSoup(html, "html.parser")

        # Structured data first
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            for node in (data if isinstance(data, list) else [data]):
                if not isinstance(node, dict):
                    continue
                if node.get("@type") in ("Organization", "Corporation"):
                    if url := node.get("url") or node.get("sameAs"):
                        if isinstance(url, list):
                            url = url[0] if url else ""
                        if h := host_of(str(url)):
                            out["domain"] = h
                    if nm := node.get("name"):
                        out["name"] = nm
                    if addr := node.get("address"):
                        if isinstance(addr, dict):
                            out["hq"] = addr.get("addressLocality", "")

        # The visible "Website" row on the About page. Prefer a link that
        # actually sits under a Website label, then any outbound link.
        if "domain" not in out:
            labelled, other = [], []
            for a in soup.find_all("a", href=True):
                href = a["href"]
                # LinkedIn wraps outbound links in a redirect
                if "/redir/redirect?url=" in href or "/redir/general-malware-page" in href:
                    q = parse_qs(urlparse(href).query)
                    href = unquote(q.get("url", [""])[0])
                h = host_of(href)
                if not h:
                    continue
                context = " ".join(filter(None, [
                    a.get_text(" ", strip=True),
                    (a.find_parent(["dd", "div", "li", "section"]) or a).get_text(" ", strip=True)[:120],
                ])).lower()
                (labelled if "website" in context else other).append(h)
            if labelled or other:
                out["domain"] = (labelled or other)[0]

        # The numeric company id. This is what the guest job search needs
        # (f_C=...), so pulling it here is what unlocks the full job list.
        for pat in (r"urn:li:organization:(\d+)", r"urn:li:fsd_company:(\d+)",
                    r"f_C=(\d+)", r'"companyId":\s*"?(\d+)'):
            if m := re.search(pat, html):
                out["company_id"] = m.group(1)
                break

        text = soup.get_text(" ", strip=True)
        if m := re.search(r"([\d,]+[-–]?[\d,]*\+?)\s*employees", text, re.I):
            out["employees"] = m.group(1)
        if m := re.search(r"Industry\s*([A-Za-z &,/-]{3,45})", text):
            out["industry"] = m.group(1).strip()
        if m := re.search(r"Headquarters\s*([A-Za-z ,.-]{3,45})", text):
            out["hq"] = m.group(1).strip()
        return out

    @staticmethod
    def _is_wall(r) -> bool:
        """Login or authwall page, in any language LinkedIn serves."""
        url = (r.url or "").lower()
        if "authwall" in url or "sessionredirect" in url or "/login" in url or "/uas/" in url:
            return True
        head = r.text[:6000].lower()
        if "<title>" in head:
            title = head.split("<title>", 1)[1].split("</title>", 1)[0]
            if any(w in title for w in ("login", "einloggen", "anmelden", "sign in",
                                        "iniciar sesión", "se connecter", "accedi")):
                return True
        return "about_website" not in r.text and ('name="session_key"' in head
                                                  or "join now" in head)

    def from_linkedin(self, comp: Company) -> dict:
        """Pool 1: the company About page through the proxy.

        LinkedIn serves the public page to some logged-out requests and a
        login wall to others, by IP. So a wall is not a failure, it is a
        reason to come back from a different IP. We try a few, on both
        hosts, before giving up on this route.
        """
        slugs: list[str] = []
        if comp.linkedin_url:
            m = re.search(r"/company/([\w%.\-]+)", comp.linkedin_url)
            if m:
                slugs.append(unquote(m.group(1)).rstrip("/"))
        if comp.linkedin_company_id:
            slugs.append(comp.linkedin_company_id)
        if not slugs and comp.name:
            slugs += self._slug_guesses(comp.name)
        if not slugs:
            return {}

        urls = [f"https://{host}/company/{slug}/about/"
                for slug in slugs for host in ("www.linkedin.com", "de.linkedin.com")]

        best: dict = {}
        walls = 0
        max_walls = int((self.settings.get("enrichment") or {}).get("linkedin_wall_attempts", 3))
        for u in urls:
            for attempt in range(1, 3):
                r = self.li.get(u, retries=1, backoff=0,
                                headers={"Accept-Language": "en-US,en;q=0.9"})
                if r is None:
                    print(f"    {u}: no answer")
                    break
                if r.status_code == 999 or len(r.text) < 2000:
                    walls += 1
                    print(f"    {u}: HTTP {r.status_code}, blocked from this IP ({walls}/{max_walls}), rotating")
                    if walls >= max_walls:
                        return best
                    self.li.rotate()
                    continue
                if self._is_wall(r):
                    walls += 1
                    print(f"    {u}: login wall from this IP ({walls}/{max_walls}), rotating")
                    if walls >= max_walls:
                        return best
                    self.li.rotate()
                    continue
                info = self._parse_about(r.text)
                print(f"    {u}: HTTP {r.status_code}, {len(r.text)} bytes, "
                      f"found {sorted(info) or 'nothing'}")
                if not info.get("domain") and len(r.text) > 5000:
                    dbg = Path(self.settings["paths"].get("output_dir", "output")) / ".debug"
                    dbg.mkdir(parents=True, exist_ok=True)
                    slug = re.sub(r"[^a-z0-9]+", "-", comp.name.lower()).strip("-")
                    (dbg / f"{slug}_about.html").write_text(r.text, encoding="utf-8")
                    print(f"    saved page to .debug/{slug}_about.html")
                if info:
                    if not comp.linkedin_url:
                        comp.linkedin_url = u.replace("/about/", "")
                    best = {**info, **best} if best else info
                    if best.get("domain"):
                        return best
                break
        return best

    @staticmethod
    def _slug_guesses(name: str) -> list[str]:
        base = re.sub(r"[^\w\s-]", "", name.lower()).strip()
        compact = re.sub(r"[\s_]+", "", base)
        hyphen = re.sub(r"[\s_]+", "-", base)
        out = []
        for s in (compact, hyphen):
            if s and s not in out:
                out.append(s)
        return out[:2]

    # --------------------------------------------------- pool 2: fallbacks

    def from_wayback(self, comp: Company) -> dict:
        """Latest archived snapshot of the About page via the CDX API, direct."""
        if not comp.linkedin_url:
            return {}
        target = comp.linkedin_url.rstrip("/") + "/about"
        from datetime import datetime, timedelta
        since = (datetime.utcnow() - timedelta(days=30.4 * MAX_SNAPSHOT_AGE_MONTHS)).strftime("%Y%m%d")
        r = self.direct.get(WAYBACK_CDX, params={
            "url": target.replace("https://", "").replace("http://", ""),
            "output": "json", "filter": "statuscode:200", "from": since,
            "limit": "-3", "fl": "timestamp,original"}, retries=1, backoff=0, quiet=True)
        if r is None:
            return {}
        try:
            rows = r.json()
        except ValueError:
            return {}
        snaps = [row for row in rows[1:] if len(row) >= 2] if isinstance(rows, list) and rows else []
        for ts, original in reversed(snaps):
            page = self.direct.get(f"https://web.archive.org/web/{ts}id_/{original}", retries=1, backoff=0, quiet=True)
            if page is not None and len(page.text) > 2000:
                info = self._parse_about(page.text)
                if info.get("domain"):
                    print(f"    wayback snapshot {ts[:8]}: {info['domain']}")
                    return info
        return {}

    @staticmethod
    def _unwrap_result_link(href: str) -> str:
        """Search engines wrap result links: DuckDuckGo in ?uddg=, Bing in
        /ck/a?u=a1<base64>. Return the real URL."""
        if "uddg=" in href:
            return unquote(parse_qs(urlparse(href).query).get("uddg", [""])[0])
        if "bing.com/ck/a" in href or href.startswith("/ck/a"):
            u = parse_qs(urlparse(href).query).get("u", [""])[0]
            if u.startswith("a1"):
                import base64
                raw = u[2:]
                raw += "=" * (-len(raw) % 4)
                try:
                    return base64.urlsafe_b64decode(raw).decode("utf-8", "ignore")
                except Exception:
                    return ""
        return href

    SEARCH_JUNK = ("bing.com", "microsoft.com", "duckduckgo.com", "google.com", "rocketreach.co",
                   "zoominfo.com", "apollo.io", "xing.com", "kununu.com", "stepstone.de", "join.com",
                   "welcometothejungle.com", "trustpilot.com", "g2.com", "capterra.com", "pitchbook.com",
                   "ycombinator.com", "northdata.de", "dealroom.co", "tracxn.com", "cbinsights.com")

    def from_search(self, comp: Company) -> dict:
        """Bing and Google, direct. Candidate sites from the result list are
        opened and the first that links back to the company's own LinkedIn
        page is confirmed. A site whose name matches the company is kept as
        a fallback when nothing links back."""
        name = clean_name(comp.name) or comp.name
        stem = re.sub(r"[^a-z0-9]", "", name.lower())[:5]
        fallback = ""
        seen: list[str] = []
        for q in (f'{name} official website', f'"{name}" {_home()} startup',
                  f'{name} company website careers'):
            for engine in self.engines:
                try:
                    r = self.direct.get(SEARCH_ENGINES[engine].format(q=quote_plus(q)),
                                        allow_block=True, retries=1, backoff=0, quiet=True)
                except Blocked:
                    print(f"    {engine}: challenged")
                    continue
                if r is None:
                    print(f"    {engine}: no answer")
                    continue
                markers = {"duckduckgo": ('class="result', "web-result"), "bing": ("b_algo",),
                           "google": ('id="search"', "data-hveid")}.get(engine, ())
                if not any(m in r.text for m in markers):
                    print(f"    {engine}: no result list")
                    continue
                soup = BeautifulSoup(r.text, "html.parser")
                hosts: list[str] = []
                for a in soup.find_all("a", href=True):
                    href = self._unwrap_result_link(a["href"])
                    if not href.startswith("http"):
                        continue
                    h = host_of(href)
                    if h and h not in hosts and h not in seen and not any(h.endswith(j) for j in self.SEARCH_JUNK):
                        hosts.append(h)
                # name matches first, then the rest of the top results
                hosts.sort(key=lambda h: 0 if stem and stem[:4] in h.replace("-", "").replace(".", "") else 1)
                for h in hosts[:8]:
                    seen.append(h)
                    if self.links_back(h, comp):
                        print(f"    {engine}: {h} links back to the company's LinkedIn page, confirmed")
                        return {"domain": h}
                    if not fallback and stem and stem[:4] in h.replace("-", "").replace(".", ""):
                        fallback = h
                if hosts:
                    break
        if fallback:
            print(f"    search: {fallback} matches the name but does not link back to "
                  f"{comp.linkedin_url or 'the company LinkedIn page'}; shown as a suggestion")
            return {"candidate": fallback}
        return {}

    # ------------------------------------------- verification by backlink

    @staticmethod
    def _li_slug(url: str) -> str:
        m = re.search(r"linkedin\.com/company/([\w%.\-]+)", url or "", re.I)
        return unquote(m.group(1)).lower().rstrip("/") if m else ""

    def links_back(self, host: str, comp: Company) -> bool:
        """Open the candidate site and look for a link to the company's own
        LinkedIn page (same slug, or the numeric id). Checks the home page
        and, if needed, a contact/about/imprint page."""
        want = self._li_slug(comp.linkedin_url)
        if not want and not comp.linkedin_company_id:
            return False
        pages = [f"https://{host}", f"https://{host}/en", f"https://{host}/de",
                 f"https://{host}/about", f"https://{host}/about-us", f"https://{host}/contact",
                 f"https://{host}/imprint", f"https://{host}/impressum", f"https://{host}/legal"]
        home_links: list[str] = []
        for i, u in enumerate(pages):
            r = self.direct.get(u, retries=1, backoff=0, quiet=True)
            if r is None or not r.ok:
                if i == 0:
                    return False
                continue
            text = r.text
            found = {unquote(m).lower().rstrip("/") for m in re.findall(r"linkedin\.com/company/([\w%.\-]+)", text, re.I)}
            if want and want in found:
                return True
            if comp.linkedin_company_id and comp.linkedin_company_id in found:
                return True
            if i == 0:
                # Follow a few internal pages the home page itself links to
                # (footer "Imprint", "About", "Contact"), in case the fixed
                # paths above are not where this site keeps them.
                for m in re.finditer(r'href="(/[^"#?]{1,40})"', text):
                    path = m.group(1).lower()
                    if any(k in path for k in ("impress", "imprint", "about", "contact", "legal", "team", "company")):
                        u2 = f"https://{host}{m.group(1)}"
                        if u2 not in pages and u2 not in home_links:
                            home_links.append(u2)
                pages = pages[:1] + home_links[:4] + pages[1:]
        return False

    # ------------------------------------------------- last resort: guess

    GUESS_TLDS = ("com", "io", "ai", "de", "co")

    PARKED = ("domain is for sale", "buy this domain", "parked", "sedo", "godaddy", "hugedomains",
              "domain expired", "this domain", "namecheap", "afternic", "dan.com")

    def from_guess(self, comp: Company) -> dict:
        """Last resort: <cleaned name>.<tld>, direct, kept only when the
        page answers, is not a parked page, and names the company."""
        name = clean_name(comp.name)
        base = re.sub(r"[^a-z0-9]", "", name.lower())
        if not base or len(base) < 3 or len(base) > 20:
            return {}
        words = [w for w in re.findall(r"[a-z]{3,}", name.lower()) if w != "ai"]
        hosts = [f"{base}.{tld}" for tld in self.GUESS_TLDS]
        if base.endswith("ai") and len(base) > 5:
            hosts.insert(0, f"{base[:-2]}.ai")           # "Higgsfield AI" -> higgsfield.ai
        for host in hosts:
            r = self.direct.get(f"https://{host}", retries=1, backoff=0, quiet=True)
            if r is None or not r.ok:
                continue
            page = r.text[:30000].lower()
            if any(k in page[:5000] for k in self.PARKED):
                continue
            title = ""
            if "<title>" in page:
                title = page.split("<title>", 1)[1].split("</title>", 1)[0]
            h = host_of(r.url) or host
            if self.links_back(h, comp):
                print(f"    guessed {h}: links back to the company's LinkedIn page, confirmed")
                return {"domain": h}
            print(f"    guessed {h}: answers but does not link back to the company's LinkedIn page, rejected")
        print(f"    guess: none of {', '.join(hosts)} confirmed")
        return {}

    @staticmethod
    def domain_in_text(comp: Company, text: str) -> str:
        """A domain written in the company's own text (job posting, About
        description) whose name matches the company: confirmed by the
        company itself."""
        if not text:
            return ""
        name = clean_name(comp.name) or comp.name
        stem = re.sub(r"[^a-z0-9]", "", name.lower())
        if len(stem) < 3:
            return ""
        for m in re.finditer(r"\b(?:https?://)?(?:www\.)?([a-z0-9][a-z0-9-]{1,40}\.(?:com|io|ai|de|co|eu|app|tech|net|org|dev))\b",
                             text.lower()):
            host = root_domain(m.group(1))
            if any(host == j or host.endswith("." + j) for j in JUNK_HOSTS):
                continue
            label = re.sub(r"[^a-z0-9]", "", host.split(".")[0])
            if label == stem or (len(stem) >= 4 and (label.startswith(stem[:5]) or stem.startswith(label[:5]))):
                return host
        return ""

    # -------------------------------------------------------------- public

    def enrich(self, comp: Company) -> Company:
        """Fill in what is missing, trying the routes in the order that has
        been working. Stops as soon as there is a website."""
        if comp.email_domain:
            return comp
        if getattr(comp, "manual", False):
            return comp
        if getattr(comp, "about_tried", False):
            return comp
        comp.about_tried = True
        fns = {"linkedin": self.from_linkedin, "wayback": self.from_wayback,
               "search": self.from_search, "guess": self.from_guess}
        allow_guess = bool((self.settings.get("enrichment") or {}).get("allow_guess", False))
        for name in self.route_order():
            if name == "guess" and not allow_guess:
                continue
            print(f"  [{comp.name}] trying {name}")
            try:
                info = fns[name](comp) or {}
            except Exception as exc:  # noqa: BLE001
                print(f"  [{comp.name}] {name} failed: {exc}")
                info = {}
            hit = bool(info.get("domain"))
            self._record(name, hit)
            if info.get("candidate") and not comp.candidate_domain:
                comp.candidate_domain = info["candidate"]
            if info.get("domain") and not comp.email_domain:
                comp.email_domain = info["domain"]
                comp.website = comp.website or f"https://{info['domain']}"
                comp.domain_source = name + (" (unverified)" if info.get("unverified") else "")
            if info.get("company_id") and not comp.linkedin_company_id:
                comp.linkedin_company_id = info["company_id"]
            if info.get("employees") and not comp.employees:
                comp.employees = info["employees"]
            if info.get("industry") and not comp.sector:
                comp.sector = info["industry"]
            if comp.email_domain:
                print(f"  [{comp.name}] {comp.email_domain} (via {name})")
                return comp
        print(f"  [{comp.name}] no website found on any route; type it in the Domain cell")
        return comp
