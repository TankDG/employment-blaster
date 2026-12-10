"""Polite HTTP layer: rotating user agents, pacing, backoff, optional proxy.

Every outbound request in this project goes through Session.get so the
pacing and block-detection rules are applied in exactly one place.
"""

from __future__ import annotations

import os
import random
import threading
import time
from urllib.parse import urlparse
from pathlib import Path
from typing import Optional

import requests
import yaml
from .profile import load_config


def load_env(root: Path | None = None) -> None:
    """Read .env into the environment if present. No dependency needed."""
    root = root or Path(__file__).resolve().parent.parent
    f = root / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        # .env is authoritative: a restart inherits the old process's
        # environment, so a key changed in .env must replace the old value
        if v:
            os.environ[k] = v

BLOCK_MARKERS = (
    "cf-browser-verification",
    "just a moment",
    "unusual traffic",
    "captcha",
    "are you a robot",
    "access denied",
    "rate limit",
    "too many requests",
    # DuckDuckGo
    "bots use duckduckgo",
    "select all squares",
    "complete the following challenge",
    "anomaly-modal",
    # Bing / Google interstitials
    "verify you are human",
    "our systems have detected unusual",
    "before you continue to google",
)


class Blocked(Exception):
    """The remote end served a challenge or rate-limit page instead of content."""


# Direct (unproxied) requests from several threads share one exit IP, so
# they share one pace gate too: at most one direct request per interval,
# whichever thread it comes from.
_DIRECT_GATE = threading.Lock()
_DIRECT_LAST = [0.0]

# Sites that block a home IP for asking too often share the slow gate above.
# Everything else (company websites, ATS job boards and their APIs) is paced
# per host: one request per second to the same site, many sites at once.
_SENSITIVE = ("linkedin.", "google.", "bing.", "duckduckgo.", "rocketreach.",
              "web.archive.org", "startpage.", "yahoo.", "brave.")
_HOST_GATE = threading.Lock()
_HOST_LAST: dict = {}


class Session:
    def __init__(self, config_dir: str | Path = "config", stage: str = "default",
                 proxied: Optional[bool] = None):
        """`proxied` overrides settings.proxy.use_for for this session:
        True forces the proxy, False forces direct, None follows the config."""
        cfg = Path(config_dir)
        self.settings = load_config(cfg, "settings")
        self.stage = stage

        self.pacing = self.settings["pacing"]
        self.agents = self.settings["user_agents"]
        self._count = 0
        self._s = requests.Session()

        self.proxies = None
        self._proxy_user = self._proxy_pass = self._proxy_host = ""
        self._use_session_token = False
        load_env()
        p = self.settings.get("proxy") or {}
        want = (p.get("enabled") and stage in (p.get("use_for") or [])) if proxied is None else proxied
        if want and p.get("enabled", True):
            user = os.environ.get(p.get("user_env", ""), "")
            pw = os.environ.get(p.get("pass_env", ""), "")
            if user and pw:
                self._proxy_user, self._proxy_pass = user, pw
                self._proxy_host = p["host"]
                self._use_session_token = bool(p.get("session_token_in_username"))
                self._set_proxy()
            else:
                print(f"  ! proxy on for {stage} but no credentials in .env, going direct")

    # -------------------------------------------------------- IP rotation

    def _set_proxy(self, session_id: Optional[str] = None) -> None:
        """Point at the proxy, optionally pinning a session id.

        Rotating residential pools hand out a new exit IP per connection.
        Some also accept a session token in the username. We try the plain
        form first and only add a token when we need a deliberate change.
        """
        user = self._proxy_user
        if session_id:
            user = f"{self._proxy_user}-session-{session_id}"
        url = f"http://{user}:{self._proxy_pass}@{self._proxy_host}"
        self.proxies = {"http": url, "https": url}

    def rotate(self) -> bool:
        """Get a different exit IP. Returns False when there is no proxy.

        Dropping the TCP session is what actually forces a new IP on a
        rotating pool, so the connection pool is rebuilt either way.
        """
        try:
            self._s.close()
        except Exception:
            pass
        self._s = requests.Session()
        if not self._proxy_host:
            return False
        # Only append a token when the provider wants one. This pool is set
        # to hand out a new IP per connection, and the username already
        # carries parameters that a suffix would corrupt.
        if self._use_session_token:
            self._set_proxy(session_id=f"{random.randrange(16**8):08x}")
        return True

    def exit_ip(self) -> str:
        """What the outside world sees. Used by the diagnostic."""
        try:
            r = self._s.get("https://api.ipify.org", proxies=self.proxies,
                            timeout=20, headers=self.headers())
            return r.text.strip() if r.ok else f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            return f"error: {exc}"

    # ------------------------------------------------------------- helpers

    def headers(self, extra: Optional[dict] = None) -> dict:
        h = {
            "User-Agent": random.choice(self.agents),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": random.choice(
                ["en-US,en;q=0.9", "en-GB,en;q=0.9", "en-US,en;q=0.9,de;q=0.6"]
            ),
            "Accept-Encoding": "gzip, deflate",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Upgrade-Insecure-Requests": "1",
            "Connection": "keep-alive",
        }
        if extra:
            h.update(extra)
        return h

    def _pace(self, url: str = "") -> None:
        self._count += 1
        delay = random.uniform(self.pacing["min_delay_seconds"], self.pacing["max_delay_seconds"])
        host = urlparse(url).netloc.lower() if url else ""
        if host and not self.proxies and not any(k in host for k in _SENSITIVE):
            with _HOST_GATE:
                last = _HOST_LAST.get(host, 0.0)
                slot = max(time.monotonic(), last + 1.0)
                _HOST_LAST[host] = slot
            wait = slot - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            return
        if self.proxies:
            # Fresh exit IP per connection: pacing is per session.
            time.sleep(delay)
        else:
            # One home IP for every direct session in every thread.
            with _DIRECT_GATE:
                wait = _DIRECT_LAST[0] + delay - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                _DIRECT_LAST[0] = time.monotonic()
        n = self.pacing.get("cooldown_every_n_requests", 0)
        if n and self._count % n == 0 and self.proxies:
            lo, hi = self.pacing["cooldown_seconds"]
            nap = random.uniform(lo, hi)
            print(f"  … cooldown {nap:.0f}s after {self._count} requests")
            time.sleep(nap)

    @staticmethod
    def _ensure_decoded(r: requests.Response) -> None:
        """requests decodes gzip and deflate itself, but Brotli only with an
        extra package. If a body still looks compressed, decode it here so
        every parser downstream sees real HTML."""
        enc = (r.headers.get("Content-Encoding") or "").lower()
        raw = r.content
        looks_binary = raw[:2] == b"\x1f\x8b" or (
            raw and b"<" not in raw[:400] and sum(c > 127 for c in raw[:400]) > 60)
        if not looks_binary:
            return
        text = None
        if raw[:2] == b"\x1f\x8b":
            import gzip
            try:
                text = gzip.decompress(raw)
            except Exception:
                pass
        if text is None:
            try:
                import brotli  # type: ignore
                text = brotli.decompress(raw)
            except Exception:
                pass
        if text is None:
            import zlib
            for w in (-15, 15, 31):
                try:
                    text = zlib.decompress(raw, w)
                    break
                except Exception:
                    continue
        if text:
            r._content = text
            r.encoding = r.encoding or "utf-8"
            print(f"  (decoded a {enc or 'compressed'} body by hand)")

    @staticmethod
    def _looks_blocked(text: str, status: int) -> bool:
        if status in (403, 429, 503):
            return True
        head = text[:4000].lower()
        return any(m in head for m in BLOCK_MARKERS)

    # ---------------------------------------------------------------- get

    def get(self, url: str, params: Optional[dict] = None,
            headers: Optional[dict] = None, allow_block: bool = False,
            retries: Optional[int] = None,
            backoff: Optional[int] = None, quiet: bool = False) -> Optional[requests.Response]:
        """Fetch a URL. Returns None on permanent failure rather than raising.

        `allow_block=True` raises Blocked instead of sleeping, which is what
        callers that have another route should pass. `retries` and `backoff`
        override the config for one call: a stage with a cheap alternative
        should fail fast rather than sit in a three-minute sleep.
        """
        tries = self.pacing.get("max_retries", 3) if retries is None else retries
        wait = self.pacing.get("backoff_seconds", 180) if backoff is None else backoff

        last = None
        for attempt in range(1, max(tries, 1) + 1):
            self._pace(url)
            try:
                r = self._s.get(
                    url,
                    params=params,
                    headers=self.headers(headers),
                    proxies=self.proxies,
                    timeout=self.pacing.get("request_timeout", 25),
                )
            except requests.RequestException as exc:
                last = str(exc)
                continue

            if r.status_code == 404:
                return None

            self._ensure_decoded(r)

            if self._looks_blocked(r.text, r.status_code):
                if allow_block:
                    raise Blocked(f"{url} -> {r.status_code}")
                last = f"blocked {r.status_code}"
                if attempt >= tries:
                    break

                # A new exit IP beats waiting. Only fall back to sleeping
                # when there is no proxy to rotate.
                if self.rotate():
                    print(f"  rate-limited, new IP, retry {attempt}/{tries}")
                    continue

                if wait <= 0:
                    continue
                print(f"  ! blocked ({r.status_code}), attempt {attempt}/{tries}, "
                      f"waiting {wait}s")
                time.sleep(wait)
                continue

            if r.ok:
                return r

            last = f"HTTP {r.status_code}"

        if not quiet:
            print(f"  x gave up on {url} ({str(last)[:90]})")
        return None

    def get_json(self, url: str, params: Optional[dict] = None) -> Optional[dict | list]:
        r = self.get(url, params=params, headers={"Accept": "application/json"})
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            return None
