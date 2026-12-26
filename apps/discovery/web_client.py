"""Polite, disk-cached site fetcher + menu-URL discovery orchestration.

Etiquette is a hard requirement (ADR-0010 §3, amended by review session S2):

- **robots.txt** is parsed with ``protego`` (RFC 9309: longest match wins,
  ``*``/``$`` wildcards, Allow wins ties) and checked before every request,
  including each redirect hop. (ADR-0010 Amendment 8) robots.txt is read
  through up to :data:`MAX_REDIRECTS` redirects to any host (RFC 9309 §2.3.1.2);
  a readable 2xx applies its rules, 400, 404 or 410 allows access, and anything
  else (403, 429, 5xx, a timeout, a TLS or other network failure, a challenge,
  an HTML or oversized answer) defers the site. A ``Crawl-delay`` above
  :data:`MAX_CRAWL_DELAY_S` skips the site.
- **Refusals stop the host** (ADR-0010 Amendment 8): after a ``403``, a ``429``
  or a bot challenge, the host is sent nothing more this run, and no page is
  retried in a browser. A ``Retry-After`` on a ``403``, ``429`` or ``503`` holds
  the host until that time, in this run and later ones (:meth:`HostState.stopped`).
- **Redirects** are followed by hand, at most :data:`MAX_REDIRECTS` hops, only
  over http/https, only within the same site (host, ``www.`` ignored), and only
  to hosts that resolve to public addresses, so a site cannot point the
  fetcher at the Pi's LAN. (ADR-0010 Amendment 5) A website whose homepage
  redirects to another host has moved: that one chain is followed to any public
  host, robots.txt obeyed on every hop, and the final host is crawled as the
  website for the attempt (:meth:`SiteFetcher.discover_menu_attempt`).
- **Rate limit:** one request per ``max(min_interval_s, Crawl-delay)`` per
  host, for every hop.
- **Size cap:** bodies are streamed and abandoned past :data:`MAX_BODY_BYTES`.
- **Identity:** the honest User-Agent on every request; with a signer (ADR-0035,
  ``--signed-identity``, off by default) a Web Bot Auth signature as well, never in
  its place.
- **Cache:** every outcome (including failures) is written atomically to disk
  with its fetch time and reused for :data:`CACHE_TTL_S`, so a restarted run
  does not re-fetch and the next monthly run starts fresh.

The httpx client, DNS resolver and clocks are injectable, so tests replay from
a mock transport and CI makes no live network calls.

The pure candidate logic lives in :mod:`apps.discovery.menu_url`; this module
only fetches inputs, verifies which candidate actually resolves, and records
which signal produced it.

Menu-page verification (ADR-0010 Amendment 3, review session S4): a candidate
is accepted only once it is fetched and checked, never on "200 HTML" alone.
:func:`SiteFetcher.discover_menu_url` rejects a candidate that redirects back
to the homepage, probes one random path per site to detect a catch-all/
soft-404 host (which makes a well-known path's URL-path signal worthless), and
requires the fetched page's own title/heading/path to carry a menu word
(:func:`apps.discovery.menu_url.page_menu_signal`) with body content that
actually differs from the homepage's. A website on a known platform host
(Toast, Square, Facebook, …) is never probed at its own well-known paths — the
page itself is the candidate (signal ``"platform"``). An own-site venue's
homepage links into ordering platforms are verified too, whether or not an
own-site menu verifies (review session S6b, ADR-0011 §7): one result per
platform host, each persisted as its own ``<gers>|<host>`` record.

The page check is a :class:`PageVerifier` whose ``name`` is saved with every
menu URL (ADR-0015): own-site candidates and platform pages both pass through
it, and a newer verifier makes the pipeline re-check every URL an older one
saved. A homepage linking several venue pages on one platform (a chain) keeps
only the one page that shows the venue's own street address, else nothing.

Rendering (ADR-0013 §4, Amendments 1–2, session S6f): with a
:class:`PageRenderer`, a page the static fetch can't verify is rendered once
and checked again, so only the rendered verdict can reject it. A platform page
is rendered when its static fetch reads a page that fails the page check (never
after a refusal: ADR-0010 Amendment 8); an own-site page only when it looks
JavaScript-only (:func:`looks_js_only`), at
most :data:`MAX_RENDER_CANDIDATES` per site. Static robots.txt must allow the
page first; the renderer applies its own (browser-read) robots.txt, the same
per-host pacing (:meth:`SiteFetcher.pace`) and skips a bot challenge.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import ipaddress
import json
import math
import os
import socket
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import quote, urljoin, urlsplit

import httpx
from protego import Protego

from apps.discovery.menu_url import (
    MAX_CANDIDATES,
    MAX_CHAIN_CANDIDATES,
    MAX_PLATFORM_CANDIDATES,
    MAX_SITEMAP_CHILDREN,
    address_on_page,
    is_article_path,
    is_deep_link,
    is_excluded_candidate,
    is_platform_venue_page,
    is_product_page,
    menu_links_from_html,
    menu_links_from_sitemap,
    menu_pdf_links,
    ordered_menu_candidates,
    ordering_platform_host,
    page_menu_signal,
    path_candidates,
    platform_links_by_host,
    platform_signal,
    rank_by_address,
    same_resource,
    same_site,
    sitemap_index_children,
)
from packages.helios_parsing.pdf import is_pdf, read_pdf
from packages.helios_parsing.segment import segment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from packages.helios_core.web_bot_auth import WebBotAuthSigner

MAX_REDIRECTS = 5
MAX_BODY_BYTES = 3 * 1024 * 1024  # owner decision D2.4
MAX_CRAWL_DELAY_S = 60.0
# (ADR-0010 Amendment 9) a 400 counts as a missing file: a CDN host with no robots.txt answers it.
ROBOTS_MISSING_STATUSES = frozenset({400, 404, 410})
# (ADR-0010 Amendment 8) a host that answers one of these is sent nothing more this run;
# Retry-After is honoured on RETRY_AFTER_STATUSES, across runs when it reaches past this one.
STOP_STATUSES = frozenset({403, 429})
RETRY_AFTER_STATUSES = frozenset({403, 429, 503})
# robots.txt cache entries carry this; one written under an older policy is read again.
ROBOTS_CACHE_POLICY = "adr-0010-am8"
# Own-site candidates rendered per site when none verifies statically (S6f).
MAX_RENDER_CANDIDATES = 2
# Below this much segmented text a page with scripts is treated as
# JavaScript-only: every spike page labelled `js_only` (32) had < 300 characters.
JS_ONLY_TEXT_CHARS = 300
# Owner decision D2.5: robots.txt and failures expire after 7 days; good pages
# are kept for the run. A Pi run takes a day or two, so one TTL covers all three.
CACHE_TTL_S = 7 * 24 * 60 * 60

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# Reserved and unreserved URL characters plus "%": what a menu PDF link keeps unescaped
_URL_SAFE = ":/?#[]@!$&'()*+,;=~%"


@dataclass(frozen=True, slots=True)
class FetchResult:
    """One cached HTTP response reduced to what discovery needs."""

    url: str  # the final URL after any followed redirects
    status: int
    text: str
    content_type: str
    fetched_at: float
    content_hash: str
    render: str | None = None  # the renderer's name when a browser produced ``text``
    # The response body after HTTP content decoding (what ``content_hash`` hashes)
    # and the charset ``text`` was decoded with; a render has no body.
    body: bytes | None = None
    encoding: str | None = None


@dataclass(frozen=True, slots=True)
class MenuUrlDiscovery:
    """A verified menu URL and the signal that produced it."""

    menu_url: str
    # "well_known" (a known path) | "crawled" (sitemap or anchor) | "platform"
    # (the venue's own site is a shared platform host, or a homepage link
    # into one, D3.5) | "website" (a deep-link website's own page, ADR-0022)
    # | "homepage" (a root website's homepage, when no other own-site page
    # verified, ADR-0026) | "pdf" (a linked menu PDF read by ``pdf-v1``, when no
    # page verified, ADR-0029 D2)
    signal: str
    fetched_at: datetime
    content_hash: str
    found_via: str | None = None
    render: str | None = None  # set when the verified page was rendered (ADR-0013 §4)
    # The verified page's HTML, for the pipeline's wrong-place check (ADR-0015
    # Amendment 2); not part of the result's identity.
    page_html: str | None = field(default=None, repr=False, compare=False)
    # (ADR-0010 Amendment 4) set when the page's robots.txt was unreachable and the
    # 30-day rule allowed the fetch: when it has been unreachable since
    robots_unavailable_since: datetime | None = None
    # (ADR-0010 Amendment 5) the moved website's new homepage, when the page was found
    # by crawling it: the website's homepage redirected to another host
    moved_to: str | None = None
    # The website homepage's HTML the page was found or re-checked from (the moved
    # website's guard reads it); not part of the result's identity.
    site_html: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class CaptureFailure:
    outcome: Literal["failed", "skipped"]
    reason_code: str
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class MenuPdfLinked:
    """No menu page verified, but a fetched page links a menu-named PDF (ADR-0013 Amendment 3)
    that discovery could not take as the menu (ADR-0029 D2).

    ``reason``: ``menu_pdf_only`` when the PDF couldn't be fetched or the page check rejected
    its text; ``not_pdf``, ``pdf_unreadable`` or ``pdf_no_text`` when it was fetched but not read.
    """

    pdf_url: str
    reason: str = "menu_pdf_only"


@dataclass(frozen=True, slots=True)
class PlatformAmbiguous:
    """A homepage linked several venue pages on one platform and none, or more
    than one, showed the venue's address (ADR-0015 item 5): nothing is saved."""

    platform: str


class PageVerifier(Protocol):
    """Decides whether a fetched page is a menu; its ``name`` is saved per URL."""

    @property
    def name(self) -> str: ...

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool: ...


class PageRenderer(Protocol):
    """Renders one page in a browser under the crawler's etiquette (ADR-0013 §4).

    ``pace(host, crawl_delay)`` waits out the host's rate limit and records the
    request; the renderer calls it for every navigation and robots.txt read.
    The result's ``url`` is the final URL; a refused, blocked or failed render
    is a :class:`CaptureFailure`.
    """

    @property
    def name(self) -> str: ...

    def render(
        self, url: str, *, pace: Callable[[str, float], None]
    ) -> FetchResult | CaptureFailure: ...


def looks_js_only(html: str) -> bool:
    """A page with scripts and almost no text: its content needs JavaScript."""
    if "<script" not in html.lower():
        return False
    return sum(len(block.text) for block in segment(html)) < JS_ONLY_TEXT_CHARS


@dataclass(frozen=True, slots=True)
class HeuristicVerifier:
    """The S4 check (ADR-0010 Amendment 3): a menu word in path, title or first heading."""

    name: str = "s4-v1"

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool:
        return page_menu_signal(html, url, trust_path=trust_path)


def _is_html(result: FetchResult) -> bool:
    ctype = result.content_type.lower()
    return "html" in ctype or ctype == ""


def robots_is_html(content_type: str, text: str) -> bool:
    """Recognize HTML interstitials, including common responses with no media type."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    prefix = text[:1024].lstrip("\ufeff \t\r\n").lower()
    return media_type in {"text/html", "application/xhtml+xml"} or prefix.startswith(
        ("<!doctype html", "<html", "<head", "<body", "<script")
    )


# Generic interstitial markers (not per-platform parsing): a challenge page,
# whatever the vendor, names its challenge or CAPTCHA.
_CHALLENGE_MARKERS = ("challenge-platform", "cf-chl", "captcha", "just a moment")


def is_challenge(status: int, headers: Mapping[str, str], text: str) -> bool:
    """A bot challenge: Cloudflare's ``cf-mitigated`` header, or a refusal naming one."""
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    head = text[:20_000].lower()
    return status in STOP_STATUSES | {503} and any(m in head for m in _CHALLENGE_MARKERS)


def stop_reason(status: int) -> str:
    """The Capture reason for a page of a host that ``status`` stopped (ADR-0010 Amendment 8).

    A challenge can come with a success status (a ``200`` with ``cf-mitigated: challenge``),
    which is no ``http_<status>`` failure: it reads ``bot_challenge``.
    """
    return f"http_{status}" if 400 <= status <= 599 else "bot_challenge"  # noqa: PLR2004


def retry_after_s(value: str | None, now: float) -> float | None:
    """Seconds a ``Retry-After`` value asks us to wait (RFC 9110 §10.2.3), or ``None``."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, when.timestamp() - now)


def _write_json_atomic(path: Path, payload: object) -> None:
    """Write via a temp file + ``Path.replace`` so a crash never leaves a torn file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        Path(tmp_name).replace(path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def is_pdf_link(url: str) -> bool:
    """A link to a PDF: its path ends in ``.pdf`` (:func:`menu_pdf_links`'s rule)."""
    try:
        return urlsplit(url).path.lower().endswith(".pdf")
    except ValueError:
        return False


# getaddrinfo's "this name has no address" answers (ADR-0027 Q4: a dead domain), as opposed
# to EAI_AGAIN and other failures of the resolver itself
_NAME_NOT_FOUND = frozenset(
    getattr(socket, name) for name in ("EAI_NONAME", "EAI_NODATA") if hasattr(socket, name)
)


def _resolve_host(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def site_host(host: str) -> str:
    """A host as the robots-unavailable record keys it: lowercased, a leading ``www.`` dropped."""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def retry_after_dir(cache_dir: Path) -> Path:
    """Where a run's Retry-After deadlines are kept, next to its fetch cache (Amendment 8)."""
    return cache_dir / "retry-after"


def _random_token() -> str:
    return uuid.uuid4().hex


def is_public_address(address: str) -> bool:
    """True for a globally routable unicast IP (not private/loopback/link-local/…)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


@dataclass(frozen=True, slots=True)
class _RobotsVerdict:
    """An origin's static robots.txt decision and how fresh the bytes behind it are."""

    rules: Protego | None  # None: the site is skipped this run
    reason: str  # the reason code a refusal under it carries
    unavailable_since: datetime | None  # (ADR-0010 Amendment 4) taken as unavailable
    fetched_at: float  # the robots.txt bytes' fetch time; 0.0 when unknown (a cached failure)


class HostState:
    """Per-host politeness shared by every fetcher and renderer of one run (ADR-0034).

    The pacer: a host has at most one request in flight, and the next one starts
    no sooner than ``max(min_interval_s, Crawl-delay)`` after the previous one
    ended, whichever thread sends it. A thread reserves the host under the lock
    and sleeps outside it. Crawl-delays and robots.txt verdicts (the fetcher's and
    the browser's) are shared too, and each origin's robots.txt is loaded by one
    thread at a time (:meth:`origin_lock`), so it is read once per run.

    A lone :class:`SiteFetcher` makes its own, so one fetcher behaves as before.

    (ADR-0010 Amendment 8) It also holds which hosts refused us (:meth:`note_answer`):
    those are sent nothing more, by any fetcher or renderer of the run. A Retry-After
    deadline is saved under ``retry_after_dir`` so a later run honours it too.
    """

    def __init__(
        self,
        *,
        min_interval_s: float = 1.0,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        retry_after_dir: Path | None = None,
    ) -> None:
        self._min_interval_s = min_interval_s
        self._retry_after_dir = retry_after_dir
        # site host -> (the status that stopped it, epoch time it may be asked again)
        self._stopped: dict[str, tuple[int, float]] = {}
        self._stops_read: set[str] = set()  # site hosts whose saved Retry-After was read
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Condition()
        self._last_request_at: dict[str, float] = {}
        self._busy: set[str] = set()
        self._crawl_delay: dict[str, float] = {}
        self._origin_locks: dict[str, threading.Lock] = {}
        self.robots: dict[str, _RobotsVerdict] = {}  # origin -> the fetcher's verdict
        # origin -> the browser-read verdict (apps.menu_pipeline.render.RobotsCache)
        self.browser_robots: dict[str, tuple[Protego | None, str]] = {}

    def origin_lock(self, key: str) -> threading.Lock:
        """The lock one thread holds while it loads ``key``'s robots.txt."""
        with self._lock:
            return self._origin_locks.setdefault(key, threading.Lock())

    def note_crawl_delay(self, host: str, delay: float) -> None:
        """A Crawl-delay read from robots.txt: the larger known one applies from now on."""
        with self._lock:
            self._crawl_delay[host] = max(self._crawl_delay.get(host, 0.0), delay)

    def acquire(self, host: str) -> None:
        """Wait until ``host`` is free and its interval has passed, then hold it."""
        with self._lock:
            while host in self._busy:
                self._lock.wait()
            self._busy.add(host)
            last = self._last_request_at.get(host)
            interval = max(self._min_interval_s, self._crawl_delay.get(host, 0.0))
            wait = 0.0 if last is None else interval - (self._monotonic() - last)
        if wait > 0:
            try:
                self._sleep(wait)
            except BaseException:
                with self._lock:
                    self._busy.discard(host)
                    self._lock.notify_all()
                raise

    def release(self, host: str) -> None:
        """The request to ``host`` ended now: the next one waits from here."""
        with self._lock:
            self._last_request_at[host] = self._monotonic()
            self._busy.discard(host)
            self._lock.notify_all()

    def pace(self, host: str, crawl_delay: float = 0.0) -> None:
        """Wait out ``host``'s rate limit and record a request starting now (a renderer's)."""
        if crawl_delay:
            self.note_crawl_delay(host, crawl_delay)
        self.acquire(host)
        self.release(host)

    def note_answer(  # noqa: PLR0913 - one answer's parts
        self,
        host: str,
        status: int,
        headers: Mapping[str, str],
        now: float,
        *,
        challenged: bool = False,
    ) -> None:
        """(ADR-0010 Amendment 8) Stop ``host`` after a refusal.

        A ``403``, a ``429`` or a bot challenge stops it for the rest of the run. A
        ``Retry-After`` on a ``403``, ``429`` or ``503`` stops it until then, and is saved
        so a later run honours it as well.
        """
        challenged = challenged or headers.get("cf-mitigated", "").lower() == "challenge"
        if status in STOP_STATUSES or challenged:
            self._stop(host, status, math.inf)
        if status in RETRY_AFTER_STATUSES:
            delay = retry_after_s(headers.get("retry-after"), now)
            if delay is not None:
                self._stop(host, status, now + delay, save=True)

    def stopped(self, host: str, now: float) -> int | None:
        """The status that stopped ``host`` (``www.`` ignored), or ``None`` if it may be asked."""
        key = site_host(host)
        with self._lock:
            if key not in self._stops_read:
                self._stops_read.add(key)
                saved = self._read_stop(key)
                if saved is not None:
                    self._merge_stop(key, *saved)
            entry = self._stopped.get(key)
        return entry[0] if entry is not None and now < entry[1] else None

    def _stop(self, host: str, status: int, until: float, *, save: bool = False) -> None:
        key = site_host(host)
        with self._lock:
            self._merge_stop(key, status, until)
            if save and self._retry_after_dir is not None:
                saved = self._read_stop(key)
                if saved is None or saved[1] < until:
                    path = self._stop_path(key)
                    _write_json_atomic(path, {"host": key, "status": status, "until": until})

    def _merge_stop(self, key: str, status: int, until: float) -> None:
        old = self._stopped.get(key)
        if old is None or old[1] < until:
            self._stopped[key] = (status, until)

    def _stop_path(self, key: str) -> Path:
        assert self._retry_after_dir is not None  # noqa: S101 - callers check
        return self._retry_after_dir / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()}.json"

    def _read_stop(self, key: str) -> tuple[int, float] | None:
        """A saved Retry-After deadline for ``key``, or ``None`` (none, unreadable)."""
        if self._retry_after_dir is None:
            return None
        try:
            payload = json.loads(self._stop_path(key).read_text(encoding="utf-8"))
            return int(payload["status"]), float(payload["until"])
        except (OSError, ValueError, KeyError, TypeError):
            return None


class SiteFetcher:
    """Disk-cached, per-host rate-limited fetcher that honours robots.txt."""

    def __init__(  # noqa: PLR0913 - keyword-only injection points for tests
        self,
        *,
        cache_dir: Path,
        user_agent: str,
        min_interval_s: float = 1.0,
        timeout_s: float = 15.0,
        client: httpx.Client | None = None,
        resolve: Callable[[str], Iterable[str]] = _resolve_host,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        random_token: Callable[[], str] = _random_token,
        page_check: PageVerifier | None = None,
        renderer: PageRenderer | None = None,
        follow_menu_hubs: bool = False,
        robots_unavailable_since: Callable[[str], datetime | None] | None = None,
        hosts: HostState | None = None,
        signer: WebBotAuthSigner | None = None,
    ) -> None:
        """``robots_unavailable_since(host)``: since when the host's robots.txt has been
        unreachable by the caller's record (host without ``www.``), or ``None``
        (ADR-0010 Amendment 4). It dates a deferred site's ``robots_unavailable`` verdict
        (Amendment 8: such a site is not crawled); without it the date is this attempt's.

        ``hosts``: the pacer, Crawl-delays and robots.txt verdicts shared with the run's
        other fetchers and renderers (ADR-0034); its own interval and clocks then apply
        instead of ``min_interval_s``, ``monotonic`` and ``sleep``. Without it the
        fetcher makes its own.

        ``signer`` (ADR-0035 Stage 1, ``--signed-identity``): every request this fetcher
        sends (robots.txt, pages, each redirect hop) also carries a Web Bot Auth signature
        for its own ``@authority``. Nothing else changes; renders stay unsigned.
        """
        if not user_agent.strip():
            raise ValueError("SiteFetcher requires a non-empty User-Agent")
        self._cache_dir = cache_dir
        self._user_agent = user_agent
        self._owns_client = client is None
        self._client = client or httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=timeout_s,
            follow_redirects=False,
        )
        self._resolve = resolve
        self._clock = clock
        self._random_token = random_token
        self._page_check: PageVerifier = page_check or HeuristicVerifier()
        self._follow_menu_hubs = follow_menu_hubs
        self._renderer = renderer
        self._render_failure: CaptureFailure | None = None
        self._hosts = hosts or HostState(
            min_interval_s=min_interval_s,
            monotonic=monotonic,
            sleep=sleep,
            retry_after_dir=retry_after_dir(cache_dir),
        )
        self._robots_unavailable_since = robots_unavailable_since
        self._signer = signer
        self._failure_reason = "network_error"
        self._site_failure: CaptureFailure | None = None
        self._found_via: dict[str, str] = {}
        self._menu_pdf: str | None = None  # a menu-named PDF link seen by discovery
        self._menu_pdf_via: str | None = None  # the page that linked it
        self._not_before: float = 0.0

    @property
    def site_failure(self) -> CaptureFailure | None:
        """The last attempt's site-level failure, if it had one."""
        return self._site_failure

    @property
    def verifier(self) -> str:
        """The page check's name, saved with every menu URL it accepts (ADR-0015)."""
        return self._page_check.name

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> SiteFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- caching --------------------------------------------------------------

    def _cache_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self._cache_dir / f"{digest}.json"

    def _read_cache(self, url: str, *, robots_file: bool = False) -> FetchResult | None | _Miss:
        """A fresh cached outcome, or a miss for absent, expired or corrupt entries.

        A robots.txt entry written under an older robots policy is a miss (ADR-0010
        Amendment 8): it may lack what the current policy decides on.
        """
        path = self._cache_path(url)
        if not path.exists():
            return _MISS
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = float(payload["fetched_at"])
            if self._clock() - fetched_at > CACHE_TTL_S:
                return _MISS
            if robots_file and payload.get("robots_policy") != ROBOTS_CACHE_POLICY:
                return _MISS
            result = payload["result"]
            if result is None:
                self._failure_reason = str(payload["reason_code"])
                return None
            body = base64.b64decode(result["body_b64"], validate=True)
            encoding = result["encoding"]
            return FetchResult(
                url=str(result["url"]),
                status=int(result["status"]),
                text=_decode(body, encoding),
                content_type=str(result["content_type"]),
                fetched_at=fetched_at,
                content_hash=str(result["content_hash"]),
                body=body,
                encoding=encoding,
            )
        except (ValueError, KeyError, TypeError, binascii.Error):
            return _MISS

    def _write_cache(
        self, url: str, result: FetchResult | None, *, robots_file: bool = False
    ) -> None:
        """Write atomically, so a crash never leaves a torn entry."""
        body = (
            None
            if result is None
            else {
                "url": result.url,
                "status": result.status,
                "body_b64": base64.b64encode(result.body or b"").decode("ascii"),
                "encoding": result.encoding,
                "content_type": result.content_type,
                "content_hash": result.content_hash,
            }
        )
        payload: dict[str, object] = {
            "fetched_at": result.fetched_at if result else self._clock(),
            "reason_code": self._failure_reason if result is None else None,
            "result": body,
        }
        if robots_file:
            payload["robots_policy"] = ROBOTS_CACHE_POLICY
        _write_json_atomic(self._cache_path(url), payload)

    # -- fetching -------------------------------------------------------------

    def fetch(self, url: str) -> FetchResult | None:
        """GET a URL through the cache, honouring robots on every hop.

        ``None`` when robots disallows it, the site is skipped, a redirect
        leaves the site, or the request fails.
        """
        return self._get(url, obey_robots=True)

    def fetch_page(self, url: str) -> FetchResult | CaptureFailure:
        """One page for the menu pipeline: its ``200`` response (any content type), or why not.

        The same robots, redirect, public-address, rate-limit and size rules as
        :meth:`fetch`; the failure carries the attempt's reason code.
        """
        result = self.fetch(url)
        if result is not None and result.status == 200:  # noqa: PLR2004
            return result
        self._note_failure(result)
        assert self._site_failure is not None  # noqa: S101 - set by _note_failure
        return self._site_failure

    def _get(self, url: str, *, obey_robots: bool, robots_file: bool = False) -> FetchResult | None:
        cached = self._read_cache(url, robots_file=robots_file)
        if self._not_before and (
            cached is None
            or isinstance(cached, FetchResult)
            and cached.fetched_at < self._not_before
        ):
            cached = _Miss()
        if not isinstance(cached, _Miss):
            if isinstance(cached, FetchResult):
                # a refusal read back from the cache (a restarted run) stops the host as well
                challenged = is_challenge(cached.status, {}, cached.text)
                host = urlsplit(cached.url).hostname or ""
                self._hosts.note_answer(
                    host, cached.status, {}, self._clock(), challenged=challenged
                )
            return cached
        outcome = self._follow(url, obey_robots=obey_robots, robots_file=robots_file)
        if isinstance(outcome, _Blocked):
            return None  # robots decisions are cached via robots.txt, host stops via HostState
        self._write_cache(url, outcome, robots_file=robots_file)
        return outcome

    def _follow(
        self, url: str, *, obey_robots: bool, robots_file: bool = False, any_host: bool = False
    ) -> FetchResult | None | _Blocked:
        """Follow redirects by hand under the same-site, public-address policy.

        (ADR-0029 D2) A PDF link may redirect to another host (a site builder's file CDN), if
        it ends in a PDF there; every hop still obeys its host's robots.txt and must resolve to
        public addresses. (ADR-0010 Amendment 7) A robots.txt read (``robots_file``) may
        redirect to any host, every hop paced and public. (Amendment 5) So may a moved
        website's homepage (``any_host``), every hop under its own host's robots.txt.
        (Amendment 8) No hop goes to a host that refused us (:meth:`HostState.stopped`).
        """
        current = url
        pdf_link = is_pdf_link(url)
        any_host = any_host or pdf_link or robots_file
        self._failure_reason = "redirect_refused"
        for _ in range(MAX_REDIRECTS + 1):
            try:
                split = urlsplit(current)
            except ValueError:  # malformed URL or Location header
                return None
            if split.scheme not in {"http", "https"} or not (any_host or same_site(current, url)):
                return None
            if (refused := self._host_refusal(split.hostname or "")) is not None:
                self._failure_reason = refused
                return None
            if obey_robots and not self.allowed(current):
                return _BLOCKED
            if (stopped := self._hosts.stopped(split.hostname or "", self._clock())) is not None:
                # (ADR-0010 Amendment 8) the host refused us: not asked again, not cached.
                # After robots.txt, so a refused robots.txt reads robots_unavailable throughout.
                self._failure_reason = stop_reason(stopped)
                return _BLOCKED
            response = self._request(current, robots_file=robots_file)
            if not isinstance(response, _Redirect):
                if (
                    pdf_link
                    and response is not None
                    and not same_site(current, url)
                    and not is_pdf(response.content_type, response.body)
                ):
                    return None  # a PDF link that left its site must end in a PDF
                return response
            try:
                current = urljoin(current, response.location)
            except ValueError:
                return None
        return None

    def _host_refusal(self, host: str) -> str | None:
        """Why ``host`` isn't fetched, or None for a public host.

        ``non_public_host``: no host, a label IDNA can't encode, or an address that isn't
        public. (ADR-0027 Q4) ``dns_unresolved``: the name doesn't exist (a dead domain);
        ``network_error``: any other resolver failure (a temporary one is retried as one).
        """
        if not host:
            return "non_public_host"
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return None if is_public_address(host) else "non_public_host"
        try:
            addresses = list(self._resolve(host))
        except UnicodeError:  # a label IDNA can't encode
            return "non_public_host"
        except socket.gaierror as error:
            return "dns_unresolved" if error.errno in _NAME_NOT_FOUND else "network_error"
        except OSError:
            return "network_error"
        if not addresses:
            return "dns_unresolved"
        return None if all(is_public_address(a) for a in addresses) else "non_public_host"

    def pace(self, host: str, crawl_delay: float = 0.0) -> None:
        """Wait out ``host``'s rate limit, then record a request (the renderer's hook).

        ``crawl_delay`` is a Crawl-delay the caller read from robots.txt; the
        larger of it and any known one applies from now on.
        """
        self._hosts.pace(host, crawl_delay)

    def _request(self, url: str, *, robots_file: bool = False) -> FetchResult | _Redirect | None:
        """One throttled GET: a final response, a redirect to follow, or ``None``."""
        host = urlsplit(url).hostname or ""
        self._hosts.acquire(host)
        try:
            # Signed after the pacing wait, so `created` is the moment the request leaves.
            headers = self._signer.request_headers(url) if self._signer is not None else None
            with self._client.stream(
                "GET", url, headers=headers, follow_redirects=False
            ) as response:
                self._hosts.note_answer(host, response.status_code, response.headers, self._clock())
                if robots_file and response.headers.get("cf-mitigated", "").lower() == "challenge":
                    self._failure_reason = "robots_unavailable"
                    return None
                location = response.headers.get("location")
                if response.status_code in _REDIRECT_STATUSES and location:
                    return _Redirect(location)
                body = _read_capped(response)
                if body is None:
                    self._failure_reason = "too_large"
                    return None
                content_hash = "sha256:" + hashlib.sha256(body).hexdigest()
                is_gz_url = url.lower().split("?", 1)[0].endswith(".gz")
                if is_gz_url and body.startswith(_GZIP_MAGIC):
                    # R75: a gzipped sitemap. Decompress with its own cap so a
                    # small compressed payload can't expand into a memory bomb.
                    # Served with Content-Encoding: gzip, httpx has already
                    # decoded it (no magic bytes), so it passes through as-is.
                    body = _gunzip_capped(body, MAX_BODY_BYTES)
                    if body is None:
                        return None
                text = _decode(body, response.encoding)
                if is_challenge(response.status_code, response.headers, text):
                    # a challenge page without the header (Amendment 8): the host stops too
                    self._hosts.note_answer(
                        host, response.status_code, response.headers, self._clock(), challenged=True
                    )
                return FetchResult(
                    url=url,
                    status=response.status_code,
                    text=text,
                    content_type=response.headers.get("content-type", ""),
                    fetched_at=self._clock(),
                    content_hash=content_hash,
                    body=body,
                    encoding=response.encoding,
                )
        except (httpx.HTTPError, httpx.InvalidURL):
            self._failure_reason = "network_error"
            return None
        finally:
            self._hosts.release(host)

    # -- robots ---------------------------------------------------------------

    def allowed(self, url: str) -> bool:
        """Whether robots.txt permits our User-Agent to fetch ``url``."""
        split = urlsplit(url)
        origin = f"{split.scheme}://{split.netloc}"
        verdict = self._fresh_robots(origin)
        if verdict is None:
            with self._hosts.origin_lock(origin):  # one thread reads it; the others reuse it
                verdict = self._fresh_robots(origin)
                if verdict is None:
                    verdict = self._load_robots(origin, split.hostname or "")
                    self._hosts.robots[origin] = verdict
        allowed = verdict.rules is not None and verdict.rules.can_fetch(url, self._user_agent)
        if not allowed:
            self._failure_reason = verdict.reason
        return allowed

    def _fresh_robots(self, origin: str) -> _RobotsVerdict | None:
        """The run's verdict for ``origin``, unless its bytes predate the freshness floor.

        Re-verification (:meth:`verify_menu_attempt`) re-reads robots.txt under its
        ``not_before`` floor this way; it never clears what other threads share.
        """
        verdict = self._hosts.robots.get(origin)
        if verdict is None or (self._not_before and verdict.fetched_at < self._not_before):
            return None
        return verdict

    def _load_robots(self, origin: str, host: str) -> _RobotsVerdict:
        """An origin's verdict: its rules, or ``None`` to skip the site.

        A missing file permits access. An unusable or refused read defers the site
        and dates the failure from the existing record or this attempt (ADR-0010 Amendment 8).

        The verdict is dated by the robots.txt bytes behind it (:meth:`_fresh_robots`). One
        from a failed read is dated only when the read was fresh (under a floor a cached
        failure is fetched again); otherwise it counts as stale.
        """
        result = self._get(f"{origin}/robots.txt", obey_robots=False, robots_file=True)
        fetched_at = (
            result.fetched_at
            if result is not None
            else (self._clock() if self._not_before else 0.0)
        )

        def verdict(
            rules: Protego | None, reason: str = "robots_disallowed", since: datetime | None = None
        ) -> _RobotsVerdict:
            return _RobotsVerdict(rules, reason, since, fetched_at)

        if result is not None and result.status in ROBOTS_MISSING_STATUSES:
            return verdict(Protego.parse(""))
        if (
            result is not None
            and 200 <= result.status < 300  # noqa: PLR2004
            and not robots_is_html(result.content_type, result.text)
        ):
            rules = Protego.parse(result.text)
            delay = rules.crawl_delay(self._user_agent)
            if delay is not None:
                if delay > MAX_CRAWL_DELAY_S:
                    return verdict(None, "crawl_delay_too_long")
                self._hosts.note_crawl_delay(host, float(delay))
            return verdict(rules)
        since = self._unavailable_since(host) or datetime.fromtimestamp(self._clock(), UTC)
        return verdict(None, "robots_unavailable", since)

    def _unavailable_since(self, host: str) -> datetime | None:
        """The caller's start of ``host``'s unreachable robots.txt (ADR-0010 Amendment 4)."""
        if self._robots_unavailable_since is None:
            return None
        return self._robots_unavailable_since(site_host(host))

    def robots_unavailable_for(self, url: str) -> datetime | None:
        """Since when ``url``'s site robots.txt was taken as unavailable this run, or ``None``."""
        key = site_host(urlsplit(url).hostname or "")
        return next(
            (
                verdict.unavailable_since
                for origin in list(self._hosts.robots)
                if (verdict := self._fresh_robots(origin)) is not None
                and verdict.unavailable_since is not None
                and site_host(urlsplit(origin).hostname or "") == key
            ),
            None,
        )

    # -- discovery ------------------------------------------------------------

    def discover_menu_attempt(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery | PlatformAmbiguous | MenuPdfLinked, ...] | CaptureFailure:
        """Verified acquisitions (own-site first) or one site-level failure, incl. policy skips.

        ``address`` is the venue's street line, used only to pick its page among
        a chain homepage's several links on one platform. When no menu page
        verified but the homepage or a fetched candidate links a menu-named PDF,
        the result ends with :class:`MenuPdfLinked`.

        (ADR-0010 Amendment 5) A website whose homepage redirects to another host is
        crawled at its new homepage instead, as a different site under its own
        robots.txt; the result is then only the pages verified there, each carrying
        ``moved_to`` and the new homepage's HTML for the pipeline's guard, or
        ``skipped/redirect_refused`` when none verified.
        """
        self._site_failure = None
        self._found_via = {}
        moved = self._moved_homepage(website)
        if moved is not None:
            website = moved.url  # crawled as the website for this attempt (Amendment 5)
        found: tuple[MenuUrlDiscovery | PlatformAmbiguous | MenuPdfLinked, ...] = (
            self.discover_menu_url(website, address=address)
        )
        if self._menu_pdf is not None and not any(
            isinstance(item, MenuUrlDiscovery) for item in found
        ):
            # (ADR-0029 D2) nothing verified: the first linked menu PDF, read as a page
            site_failure = self._site_failure
            pdf = self._pdf_menu(self._menu_pdf, found_via=self._menu_pdf_via)
            self._site_failure = site_failure  # the PDF's fetch says nothing about the site
            if isinstance(pdf, MenuUrlDiscovery):
                found = (pdf, *found)
            else:
                read = pdf.reason_code in {"not_pdf", "pdf_unreadable", "pdf_no_text"}
                reason = pdf.reason_code if read else "menu_pdf_only"
                found = (*found, MenuPdfLinked(self._menu_pdf, reason))
        failure = self.site_failure
        if moved is not None:
            # (ADR-0010 Amendment 5) only the new host's verified pages: the pipeline's guard
            # decides on them. Nothing verified there keeps the moved website's verdict.
            site_html = moved.text if moved.status == 200 and _is_html(moved) else None  # noqa: PLR2004
            pages = tuple(
                replace(item, moved_to=website, site_html=site_html)
                for item in found
                if isinstance(item, MenuUrlDiscovery)
            )
            self._site_failure = CaptureFailure(
                "skipped", "redirect_refused", datetime.fromtimestamp(self._clock(), UTC)
            )
            return pages or self._site_failure
        return (
            found
            or failure
            or CaptureFailure("failed", "no_menu_found", datetime.fromtimestamp(self._clock(), UTC))
        )

    def _moved_homepage(self, website: str) -> FetchResult | None:
        """The moved website's new homepage, or ``None`` when the website hasn't moved.

        (ADR-0010 Amendment 5) A website has moved when its homepage's redirect chain
        leaves the site: the same-site fetch refuses it (``redirect_refused``). The chain
        is then followed again to any host, at most :data:`MAX_REDIRECTS` hops, each to
        public addresses only, paced and under its own host's robots.txt. The final
        answer is the new homepage when it is on another site; a sibling subdomain of the
        website's domain is one too (the caller treats it as the same site, ADR-0033 Q4).
        Platform websites never move: their pages are judged as they are.
        """
        if platform_signal(website):
            return None
        homepage = self.fetch(website)
        if homepage is not None or self._failure_reason != "redirect_refused":
            return None
        outcome = self._follow(website, obey_robots=True, any_host=True)
        if not isinstance(outcome, FetchResult) or same_site(outcome.url, website):
            return None
        # The final URL answers itself without a redirect: cached under its own URL only,
        # so the website's own entry keeps its same-site verdict.
        self._write_cache(outcome.url, outcome)
        return outcome

    def _note_menu_pdf(self, html: str, url: str) -> None:
        if self._menu_pdf is None:
            link = next(iter(menu_pdf_links(html, url)), None)
            # a file name printed with spaces ("menu nutritional information.pdf"): the menu
            # URL must be a canonical one, so unsafe characters are percent-encoded
            self._menu_pdf = None if link is None else quote(link, safe=_URL_SAFE)
            self._menu_pdf_via = url

    def _pdf_menu(
        self, pdf_url: str, *, found_via: str | None
    ) -> MenuUrlDiscovery | CaptureFailure:
        """A PDF link as the menu (ADR-0029 D2-D4): fetched under the fetch rules (a PDF link
        may redirect to another host), read with ``pdf-v1`` and judged by the page check on
        the derived HTML. The link itself is the menu URL, as a page's would be."""
        result = self.fetch(pdf_url)
        now = datetime.fromtimestamp(self._clock(), UTC)
        if result is None or result.status != 200:  # noqa: PLR2004
            self._note_failure(result)
            return self._site_failure or CaptureFailure("failed", "network_error", now)
        if not is_pdf(result.content_type, result.body):
            return CaptureFailure("failed", "not_pdf", now)
        document = read_pdf(result.body or b"")
        if isinstance(document, str):
            return CaptureFailure("failed", document, now)
        if not self._page_check.is_menu(document.html, pdf_url, trust_path=False):
            return CaptureFailure("failed", "no_menu_found", now)
        return MenuUrlDiscovery(
            pdf_url,
            "pdf",
            datetime.fromtimestamp(result.fetched_at, UTC),
            result.content_hash,
            found_via,
            None,
            document.html,
            self.robots_unavailable_for(result.url),
        )

    def verify_menu_attempt(
        self, website: str, menu_url: str, *, not_before: datetime
    ) -> MenuUrlDiscovery | CaptureFailure:
        """Fresh per-record verification; never reuse bytes fetched before ``not_before``.

        Used on a rebrand (ADR-0012) and to re-verify a saved menu URL (ADR-0015).
        A page that answers but fails the page check is ``failed/no_menu_found``, except
        that without a renderer a JavaScript-only page (:func:`looks_js_only`) is
        ``skipped/js_only``, which keeps the URL (ADR-0013 §4);
        a homepage that can't be read returns the homepage's own failure.
        """
        previous = self._not_before
        self._not_before = not_before.timestamp()
        self._site_failure = None
        self._failure_reason = "no_menu_found"
        # robots.txt is re-evaluated under the same freshness floor (_fresh_robots).
        try:
            if is_pdf_link(menu_url):  # (ADR-0029 D2) a PDF menu: its own fresh read
                pdf = self._pdf_menu(menu_url, found_via=None)
                if (
                    isinstance(pdf, MenuUrlDiscovery)
                    and pdf.fetched_at.timestamp() < self._not_before
                ):
                    return CaptureFailure(
                        "failed", "network_error", pdf.fetched_at
                    )  # no fresh bytes
                return pdf
            platform = ordering_platform_host(menu_url)
            if platform and not is_platform_venue_page(menu_url, ordering_only=True):
                return CaptureFailure(
                    "skipped", "platform_root", datetime.fromtimestamp(self._clock(), UTC)
                )
            if not platform and not same_site(website, menu_url):
                return CaptureFailure(
                    "failed", "no_menu_found", datetime.fromtimestamp(self._clock(), UTC)
                )
            if not platform and is_article_path(menu_url):
                # (ADR-0015 Amendment 3) a saved blog post or news item is withdrawn, unread
                return CaptureFailure(
                    "failed", "article_page", datetime.fromtimestamp(self._clock(), UTC)
                )
            if not platform and is_product_page(menu_url):
                # (ADR-0015 Amendment 5) so is one shop product's page
                return CaptureFailure(
                    "failed", "product_page", datetime.fromtimestamp(self._clock(), UTC)
                )
            homepage = None if platform else self.fetch(website)
            if not platform and (homepage is None or homepage.status != 200):  # noqa: PLR2004
                self._note_failure(homepage)  # can't compare against the homepage: no verdict
                return self._site_failure or CaptureFailure(
                    "failed", "network_error", datetime.fromtimestamp(self._clock(), UTC)
                )
            result = self.fetch(menu_url)
            itself = same_resource(menu_url, website)  # a deep link's or homepage's own page
            if not self._verifies(
                result, website, homepage, platform=bool(platform), itself=itself
            ) and (self._should_render(result, platform=bool(platform))):
                # Render before reject (ADR-0013 §7): only the rendered verdict counts.
                result = self._render(menu_url)
                if result is None:
                    return self._render_failure or CaptureFailure(
                        "failed", "network_error", datetime.fromtimestamp(self._clock(), UTC)
                    )
            if result is not None and result.status == 200 and _is_html(result):  # noqa: PLR2004
                now = datetime.fromtimestamp(self._clock(), UTC)
                if not self._verifies(
                    result, website, homepage, platform=bool(platform), itself=itself
                ):
                    if self._renderer is None and looks_js_only(result.text):
                        # (ADR-0013 §4) a JavaScript-only page's static bytes are no verdict:
                        # without a renderer the URL is kept (a skipped Capture), not withdrawn
                        return CaptureFailure("skipped", "js_only", now)
                    return CaptureFailure("failed", "no_menu_found", now)
                if result.fetched_at < self._not_before:
                    return CaptureFailure("failed", "network_error", now)  # no fresh bytes
                return replace(
                    self._discovered(result, "platform" if platform else "crawled", website),
                    site_html=None if homepage is None else homepage.text,
                )
            self._note_failure(result)
            return self._site_failure or CaptureFailure(
                "failed", "no_menu_found", datetime.fromtimestamp(self._clock(), UTC)
            )
        finally:
            self._not_before = previous

    def _verifies(
        self,
        result: FetchResult | None,
        website: str,
        homepage: FetchResult | None,
        *,
        platform: bool,
        itself: bool = False,
    ) -> bool:
        """A saved menu URL's page still verifies (re-verification's page check).

        ``itself``: the saved URL is the website. Its page is then judged on the page
        check alone (a deep link, ADR-0022 point 7; a homepage, ADR-0026). Another
        saved URL that now lands on the website fails, as before.
        """
        if result is None or result.status != 200 or not _is_html(result):  # noqa: PLR2004
            return False
        if platform:
            valid = is_platform_venue_page(result.url, ordering_only=True)
        elif (itself or is_deep_link(website)) and same_resource(result.url, website):
            valid = True  # the website page itself is the menu (ADR-0022 point 7, ADR-0026)
        else:
            valid = homepage is not None and (
                not same_resource(result.url, website)
                and _body_hash(result.text) != _body_hash(homepage.text)
            )
        return valid and self._page_check.is_menu(result.text, result.url, trust_path=False)

    def _should_render(self, result: FetchResult | None, *, platform: bool) -> bool:
        """Whether a page the static fetch couldn't verify gets one browser render.

        Never when static robots.txt refused it, the fetch failed or left the site
        (``None``), and never after a refusal such as ``403`` (ADR-0010 Amendment 8). A
        platform page renders when it was read and failed the check; an own-site page
        only when it looks JavaScript-only.
        """
        if self._renderer is None or result is None:
            return False
        readable = result.status == 200 and _is_html(result)  # noqa: PLR2004
        return readable and (platform or looks_js_only(result.text))

    def _render(self, url: str) -> FetchResult | None:
        """One browser render of ``url``; ``None`` records why in ``_render_failure``."""
        assert self._renderer is not None  # noqa: S101 - callers check _should_render
        self._render_failure = None
        outcome = self._renderer.render(url, pace=self.pace)
        if isinstance(outcome, CaptureFailure):
            self._render_failure = outcome
            return None
        return outcome

    def _note_failure(self, result: FetchResult | None) -> None:
        reason = (
            self._failure_reason
            if result is None
            else (f"http_{result.status}" if 400 <= result.status <= 599 else "not_html")
        )
        skipped = reason in {
            "robots_disallowed",
            "robots_unavailable",
            "crawl_delay_too_long",
            "non_public_host",
            "redirect_refused",
            "platform_root",
            "social_link",
            "bot_challenge",
        }
        self._site_failure = CaptureFailure(
            "skipped" if skipped else "failed", reason, datetime.fromtimestamp(self._clock(), UTC)
        )

    def _discovered(
        self, result: FetchResult, signal: str, found_via: str | None = None
    ) -> MenuUrlDiscovery:
        return MenuUrlDiscovery(
            result.url,
            signal,
            datetime.fromtimestamp(result.fetched_at, UTC),
            result.content_hash,
            found_via,
            result.render,
            result.text,
            self.robots_unavailable_for(result.url),
        )

    def _platform_page(self, url: str) -> FetchResult | None:
        """The platform venue page when it passes the page check (ADR-0015 item 4).

        Rendered once when the static page was read but fails the check.
        """
        self._render_failure = None
        result = self.fetch(url)
        if self._is_platform_menu(result):
            return result
        if self._should_render(result, platform=True):
            rendered = self._render(url)
            if self._is_platform_menu(rendered):
                return rendered
        return None

    def _is_platform_menu(self, result: FetchResult | None) -> bool:
        return (
            result is not None
            and result.status == 200  # noqa: PLR2004
            and _is_html(result)
            and is_platform_venue_page(result.url, ordering_only=True)
            and self._page_check.is_menu(result.text, result.url, trust_path=False)
        )

    def discover_menu_url(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery | PlatformAmbiguous, ...]:
        """Verify menu URLs for a resolved website, honouring robots + rate limit.

        A website already on a shared platform host (Toast, Square, Facebook,
        …) is never probed at its own well-known paths (R33): the page itself
        is the candidate, verified only by fetching it (owner decision D3.5a).

        Otherwise: fetch the homepage and sitemap(s) for candidate signals,
        probe one random path to detect a catch-all/soft-404 host (R08), then
        GET each ranked candidate in order and accept every one that is
        robots-allowed, resolves to a 200 HTML page distinct from the
        homepage, and whose own content carries a menu word
        (the :class:`PageVerifier`), each final page once (ADR-0022). A
        deep-link website whose own page passes the check comes first (signal
        ``"website"``). Only when no own-site page verified are up to
        :data:`MAX_RENDER_CANDIDATES` JavaScript-only candidates rendered.
        Only when neither found a page is a root website's homepage itself
        judged, from its static bytes (signal ``"homepage"``, ADR-0026).
        Then, whether or not an own-site menu
        verified, verify the homepage's links into ordering platforms (D3.5b,
        S6b): one page per platform host, :data:`MAX_PLATFORM_CANDIDATES` hosts
        in all, each passing the same page check. When the homepage links
        several venue pages on one platform (a chain), up to
        :data:`MAX_CHAIN_CANDIDATES` of them are fetched, best address match
        first, and the page is kept only if exactly one of them passes and
        shows ``address``; otherwise that platform yields
        :class:`PlatformAmbiguous`. Candidates are built from the homepage's
        final (post-redirect) URL.

        Returns the own-site results first, in rank order, then platform results
        in homepage order; empty when nothing verified.
        """
        self._menu_pdf = self._menu_pdf_via = None
        if platform_signal(website):
            if ordering_platform_host(website) is None:
                self._failure_reason = "social_link"
                self._note_failure(None)
                return ()
            if not is_platform_venue_page(website):
                self._failure_reason = "platform_root"
                self._note_failure(None)
                return ()  # a platform's root belongs to the platform (R33)
            page = self._platform_page(website)
            if page is not None:
                return (self._discovered(page, "platform"),)
            if self._render_failure is not None:  # the render's reason, e.g. bot_challenge
                self._site_failure = self._render_failure
                return ()
            result = self.fetch(website)  # cached: the failure's reason
            if result is not None and result.status == 200:  # noqa: PLR2004
                self._site_failure = CaptureFailure(
                    "failed", "no_menu_found", datetime.fromtimestamp(self._clock(), UTC)
                )
            else:
                self._note_failure(result)
            return ()

        homepage = self.fetch(website)
        if homepage is None or homepage.status != 200 or not _is_html(homepage):
            self._note_failure(homepage)
        base = website
        homepage_html: str | None = None
        homepage_hash: str | None = None
        if homepage is not None and homepage.status == 200 and _is_html(homepage):  # noqa: PLR2004
            base = homepage.url
            homepage_html = homepage.text
            homepage_hash = _body_hash(homepage.text)
            self._note_menu_pdf(homepage.text, homepage.url)

        sitemap_matches = self._sitemap_menu_matches(base)
        candidates = ordered_menu_candidates(
            base, homepage_html=homepage_html, extra_sitemap_matches=tuple(sitemap_matches)
        )
        well_known = {url.rstrip("/") for url in path_candidates(base)}
        is_catch_all: bool | None = None  # probed lazily: only a 200 well-known path needs it

        found: list[MenuUrlDiscovery | PlatformAmbiguous] = []
        own: list[MenuUrlDiscovery] = []
        if (
            homepage is not None
            and homepage_html is not None
            and is_deep_link(website)
            and self._page_check.is_menu(homepage_html, homepage.url, trust_path=False)
        ):
            # The website is itself a deep link and that page is the menu (ADR-0022
            # point 7): judged from the bytes already fetched, ranked first.
            own.append(self._discovered(homepage, "website"))
        js_only: list[str] = []  # static pages that need a browser, in rank order
        original_candidates = frozenset(candidates)
        for candidate in candidates:
            result = self.fetch(candidate)
            if result is None or result.status != 200 or not _is_html(result):  # noqa: PLR2004
                continue
            if same_resource(result.url, base):
                continue  # the candidate just redirected back to the homepage (R08)
            if any(same_resource(result.url, page.menu_url) for page in own):
                continue  # another candidate already landed on this page
            self._note_menu_pdf(result.text, result.url)
            is_well_known = candidate.rstrip("/") in well_known
            if is_well_known and is_catch_all is None:
                is_catch_all = self._is_catch_all_site(base)
            trust_path = not (is_well_known and bool(is_catch_all))
            if not self._page_check.is_menu(result.text, result.url, trust_path=trust_path):
                if self._should_render(result, platform=False):
                    js_only.append(candidate)
                elif (
                    self._follow_menu_hubs
                    and candidate in original_candidates
                    and not is_article_path(result.url)
                ):
                    for link in menu_links_from_html(result.text, result.url):
                        if len(candidates) >= MAX_CANDIDATES:
                            break
                        if (
                            not is_excluded_candidate(link)
                            and not same_resource(link, base)
                            and not any(same_resource(link, seen) for seen in candidates)
                        ):
                            candidates.append(link)
                            self._found_via[link] = result.url
                continue
            if homepage_hash is not None and _body_hash(result.text) == homepage_hash:
                continue  # identical body to the homepage: a catch-all/soft-404 answer
            own.append(
                self._discovered(
                    result,
                    "well_known" if is_well_known else "crawled",
                    None if is_well_known else self._found_via.get(candidate, base),
                )
            )
        # Every verified own-site page, in rank order (ADR-0022): the pipeline drops
        # wrong-place pages and duplicates, and keeps at most MAX_MENU_PAGES.
        pages = own or self._render_own_site(js_only, base, well_known, is_catch_all)
        if (
            not pages
            and homepage is not None
            and homepage_html is not None
            and not is_deep_link(website)
            and self._page_check.is_menu(homepage_html, homepage.url, trust_path=False)
        ):
            # Nothing else verified: the homepage itself prints the menu (ADR-0026),
            # judged from the bytes already fetched. Never rendered.
            pages = [self._discovered(homepage, "homepage")]
        found.extend(pages)

        if homepage_html is not None:
            # One page per platform host, and a redirect can't leave that host,
            # so each platform result lands on its own <gers>|<host> key.
            by_host = platform_links_by_host(homepage_html, base)
            for platform, links in list(by_host.items())[:MAX_PLATFORM_CANDIDATES]:
                if len(links) == 1:
                    page = self._platform_page(links[0])
                    if page is not None:
                        found.append(self._discovered(page, "platform", base))
                    continue
                # A chain homepage: keep only the one page showing this venue's address.
                matches = [
                    page
                    for url in rank_by_address(links, address)[:MAX_CHAIN_CANDIDATES]
                    if (page := self._platform_page(url)) is not None
                    and address_on_page(page.text, address)
                ]
                found.append(
                    self._discovered(matches[0], "platform", base)
                    if len(matches) == 1
                    else PlatformAmbiguous(platform)
                )
        return tuple(found)

    def _render_own_site(
        self, candidates: list[str], base: str, well_known: set[str], is_catch_all: bool | None
    ) -> list[MenuUrlDiscovery]:
        """Render up to :data:`MAX_RENDER_CANDIDATES` JavaScript-only candidates; first menu wins.

        The renderer keeps a navigation on the site, so a rendered page is judged
        like a static one, minus the homepage-body comparison: a JavaScript app
        serves every route the same static shell.
        """
        for candidate in candidates[:MAX_RENDER_CANDIDATES]:
            rendered = self._render(candidate)
            if rendered is None or rendered.status != 200 or same_resource(rendered.url, base):  # noqa: PLR2004
                continue
            is_well_known = candidate.rstrip("/") in well_known
            trust_path = not (is_well_known and bool(is_catch_all))
            if self._page_check.is_menu(rendered.text, rendered.url, trust_path=trust_path):
                return [
                    self._discovered(
                        rendered,
                        "well_known" if is_well_known else "crawled",
                        None if is_well_known else self._found_via.get(candidate, base),
                    )
                ]
        return []

    def _is_catch_all_site(self, base_url: str) -> bool:
        """True when a random, almost-certainly-nonexistent path 200s as HTML.

        Such a site answers 200 for any path (an SPA fallback or a soft-404
        page), so a well-known candidate's URL-path signal is worthless there
        (R08): ``/menu`` trivially contains "menu" by construction regardless
        of whether the site has one.
        """
        probe = urljoin(base_url, f"/helios-probe-{self._random_token()}")
        result = self.fetch(probe)
        return result is not None and result.status == 200 and _is_html(result)  # noqa: PLR2004

    def _sitemap_menu_matches(self, base_url: str) -> list[str]:
        """Same-site menu-matching URLs from every sitemap document for a site (R75).

        Sitemap sources are the site's robots.txt ``Sitemap:`` lines when it
        declares any, else the ``/sitemap.xml`` convention. A sitemap index's
        children are expanded (never treated as page candidates themselves),
        each fetch (top-level or child) counting against
        :data:`MAX_SITEMAP_CHILDREN` so a hostile or huge sitemap can't fan
        out unboundedly.
        """
        matches: list[str] = []
        fetched = 0
        for sitemap_url in self._sitemap_sources(base_url):
            if fetched >= MAX_SITEMAP_CHILDREN:
                break
            result = self.fetch(sitemap_url)
            fetched += 1
            if result is None or result.status != 200:  # noqa: PLR2004
                continue
            links = menu_links_from_sitemap(result.text, base_url)
            matches.extend(links)
            self._found_via.update(dict.fromkeys(links, result.url))
            for child in sitemap_index_children(result.text, base_url):
                if fetched >= MAX_SITEMAP_CHILDREN:
                    break
                child_result = self.fetch(child)
                fetched += 1
                if child_result is None or child_result.status != 200:  # noqa: PLR2004
                    continue
                links = menu_links_from_sitemap(child_result.text, base_url)
                matches.extend(links)
                self._found_via.update(dict.fromkeys(links, child_result.url))
        return matches

    def _sitemap_sources(self, base_url: str) -> list[str]:
        """Same-site sitemap document URLs: robots ``Sitemap:`` lines, else the default."""
        split = urlsplit(base_url)
        origin = f"{split.scheme}://{split.netloc}"
        verdict = self._fresh_robots(origin)
        rules = verdict.rules if verdict is not None else None
        if rules is not None:
            declared = [url for url in rules.sitemaps if same_site(url, base_url)]
            if declared:
                return declared[:MAX_SITEMAP_CHILDREN]
        return [urljoin(base_url, "/sitemap.xml")]


def _read_capped(response: httpx.Response) -> bytes | None:
    """The body, or ``None`` once it exceeds :data:`MAX_BODY_BYTES`."""
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _decode(body: bytes, encoding: str | None) -> str:
    try:
        return body.decode(encoding or "utf-8", errors="replace")
    except LookupError:  # unknown charset in the Content-Type header
        return body.decode("utf-8", errors="replace")


_GZIP_MAGIC = b"\x1f\x8b"


def _gunzip_capped(data: bytes, cap: int) -> bytes | None:
    """Decompress gzip ``data``, or ``None`` past ``cap`` decompressed bytes.

    Reads in chunks and stops as soon as the cap is crossed, rather than
    decompressing everything first, so a small, hostile ``.xml.gz`` cannot
    expand into a memory bomb (R75).
    """
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = gz.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
    except OSError:  # not actually gzip, or a truncated/corrupt stream
        return None


def _body_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


@dataclass(frozen=True, slots=True)
class _Redirect:
    location: str


class _Blocked:
    """Sentinel: robots.txt disallowed a hop."""


class _Miss:
    """Sentinel distinguishing a cache miss from a cached negative result."""


_BLOCKED = _Blocked()
_MISS = _Miss()
