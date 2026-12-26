"""Unit tests for SiteFetcher + menu-URL discovery (mock transport, no network).

Routes are keyed by full URL or by path; a 3xx route's body is its Location.
DNS is faked (every host resolves to a public address unless a test says
otherwise) and the clocks are fakes, so throttling and cache expiry are exact.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import socket
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import brotli
import httpx
import pytest

import apps.discovery.web_client as web_client_module
from apps.discovery.web_client import (
    CACHE_TTL_S,
    MAX_BODY_BYTES,
    CaptureFailure,
    HostState,
    MenuUrlDiscovery,
    PageRenderer,
    PageVerifier,
    PlatformAmbiguous,
    SiteFetcher,
    is_public_address,
    retry_after_s,
)
from packages.helios_core.provenance.validation import validate_outcome

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

_HTML = "text/html"
_TEXT = "text/plain"
_PUBLIC_IP = "93.184.216.34"

Route = tuple[int, str, str]


class FakeClock:
    """Wall clock, monotonic clock and sleep that only move when told to."""

    def __init__(self) -> None:
        self.wall = 1_800_000_000.0
        self.mono = 100.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.mono += seconds


def _menus(
    fetcher: SiteFetcher, website: str, *, address: str | None = None
) -> tuple[MenuUrlDiscovery, ...]:
    """Discovery results, asserting none is a chain-homepage skip."""
    found = fetcher.discover_menu_url(website, address=address)
    assert not [item for item in found if isinstance(item, PlatformAmbiguous)]
    return tuple(item for item in found if isinstance(item, MenuUrlDiscovery))


def _public(_host: str) -> Iterable[str]:
    return [_PUBLIC_IP]


def _fetcher(
    cache_dir: Path,
    routes: dict[str, Route],
    *,
    calls: list[str] | None = None,
    clock: FakeClock | None = None,
    min_interval_s: float = 0.0,
    resolve: Callable[[str], Iterable[str]] = _public,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    page_check: PageVerifier | None = None,
    renderer: PageRenderer | None = None,
    follow_menu_hubs: bool = False,
    robots_unavailable_since: Callable[[str], datetime | None] | None = None,
    hosts: HostState | None = None,
) -> SiteFetcher:
    def handle(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        if handler is not None:
            return handler(request)
        status, body, ctype = routes.get(
            str(request.url), routes.get(request.url.path or "/", (404, "nope", _HTML))
        )
        if 300 <= status < 400:  # noqa: PLR2004
            return httpx.Response(status, headers={"location": body})
        return httpx.Response(status, text=body, headers={"content-type": ctype})

    clock = clock or FakeClock()
    return SiteFetcher(
        cache_dir=cache_dir,
        user_agent="helios-test/1.0",
        min_interval_s=min_interval_s,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
        resolve=resolve,
        clock=clock.time,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        page_check=page_check,
        renderer=renderer,
        follow_menu_hubs=follow_menu_hubs,
        robots_unavailable_since=robots_unavailable_since,
        hosts=hosts,
    )


def test_a_host_idna_cannot_encode_is_not_public(tmp_path: Path) -> None:
    # getaddrinfo raises UnicodeError, not OSError, for an empty or over-long label.
    def resolve(host: str) -> Iterable[str]:
        raise UnicodeError("label empty or too long")

    with _fetcher(tmp_path, {}, resolve=resolve) as fetcher:
        assert fetcher.fetch("https://bad..example/") is None
        assert fetcher._failure_reason == "non_public_host"  # noqa: SLF001 - the reason


def test_a_name_that_does_not_resolve_is_a_dead_domain_not_a_private_host(tmp_path: Path) -> None:
    # (ADR-0027 Q4) getaddrinfo's "no such name" is a dead domain: failed, not skipped
    from apps.discovery.web_client import CaptureFailure

    def resolve(host: str) -> Iterable[str]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    with _fetcher(tmp_path / "a", {}, resolve=resolve) as fetcher:
        assert fetcher.fetch("https://gone.example/") is None
        assert fetcher._failure_reason == "dns_unresolved"  # noqa: SLF001 - the reason
    with _fetcher(tmp_path / "b", {}, resolve=resolve) as fetcher:
        attempt = fetcher.discover_menu_attempt("https://gone.example/")
    assert isinstance(attempt, CaptureFailure)
    assert (attempt.outcome, attempt.reason_code) == ("failed", "dns_unresolved")
    with _fetcher(tmp_path / "c", {}, resolve=lambda host: []) as fetcher:
        assert fetcher.fetch("https://empty.example/") is None
        assert fetcher._failure_reason == "dns_unresolved"  # noqa: SLF001 - the reason


def test_a_temporary_resolver_failure_is_a_network_error(tmp_path: Path) -> None:
    def resolve(host: str) -> Iterable[str]:
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    with _fetcher(tmp_path, {}, resolve=resolve) as fetcher:
        assert fetcher.fetch("https://k.com/") is None
        assert fetcher._failure_reason == "network_error"  # noqa: SLF001 - the reason


def test_a_private_address_stays_non_public(tmp_path: Path) -> None:
    with _fetcher(tmp_path, {}, resolve=lambda host: ["10.0.0.7"]) as fetcher:
        assert fetcher.fetch("https://intranet.example/") is None
        assert fetcher._failure_reason == "non_public_host"  # noqa: SLF001 - the reason


# -- cache ---------------------------------------------------------------------


def test_fetch_caches_on_disk(tmp_path: Path) -> None:
    calls: list[str] = []
    with _fetcher(tmp_path, {"/": (200, "<html>hi</html>", _HTML)}, calls=calls) as fetcher:
        first = fetcher.fetch("https://k.com/")
        second = fetcher.fetch("https://k.com/")
    assert first is not None and first.status == 200
    assert second == first
    assert calls == ["https://k.com/robots.txt", "https://k.com/"], "second fetch is cached"


def test_network_error_is_cached_as_negative(tmp_path: Path) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectError("boom")

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        assert fetcher.fetch("https://dead.com/") is None
        assert fetcher.fetch("https://dead.com/") is None
    assert calls.count("https://dead.com/") == 1, "a cached failure must not re-request"


def test_cached_entries_expire_after_ttl(tmp_path: Path) -> None:
    calls: list[str] = []
    clock = FakeClock()
    routes = {"/": (200, "<html>hi</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls, clock=clock) as fetcher:
        fetcher.fetch("https://k.com/")
    clock.wall += CACHE_TTL_S - 1
    with _fetcher(tmp_path, routes, calls=calls, clock=clock) as fetcher:
        fetcher.fetch("https://k.com/")
    assert len(calls) == 2, "within the TTL robots.txt and the page come from the cache"
    clock.wall += 2
    with _fetcher(tmp_path, routes, calls=calls, clock=clock) as fetcher:
        fetcher.fetch("https://k.com/")
    assert calls[2:] == ["https://k.com/robots.txt", "https://k.com/"]


def test_corrupt_or_legacy_cache_entry_is_refetched(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/": (200, "<html>hi</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        fetcher.fetch("https://k.com/")
    entries = sorted(tmp_path.glob("*.json"))
    assert len(entries) == 2
    assert not list(tmp_path.glob("*.tmp")), "atomic writes leave no temp files"
    for entry in entries:
        assert "fetched_at" in json.loads(entry.read_text(encoding="utf-8"))
    entries[0].write_text('{"result": {"url": "https://k', encoding="utf-8")  # torn write
    entries[1].write_text('{"result": null}', encoding="utf-8")  # pre-S2 entry, no fetched_at
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        result = fetcher.fetch("https://k.com/")
    assert result is not None and result.status == 200
    assert len(calls) == 4, "both unreadable entries are re-fetched"


def test_body_over_size_cap_is_a_failure(tmp_path: Path) -> None:
    big = "x" * (MAX_BODY_BYTES + 1)
    routes = {"/big": (200, big, _HTML), "/ok": (200, "x" * MAX_BODY_BYTES, _HTML)}
    with _fetcher(tmp_path, routes) as fetcher:
        assert fetcher.fetch("https://k.com/big") is None
        ok = fetcher.fetch("https://k.com/ok")
    assert ok is not None and len(ok.text) == MAX_BODY_BYTES


def test_declared_content_length_over_cap_is_not_read(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, headers={"content-length": str(MAX_BODY_BYTES + 1)}, content=b"small"
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        assert fetcher.fetch("https://k.com/") is None


def test_brotli_body_is_decoded(tmp_path: Path) -> None:
    """A brotli body is read as text, even when the server sends it unasked (ADR-0010 Am 6).

    P8-44: Popeyes store pages answer with ``Content-Encoding: br`` whatever the request
    offers, and without the ``brotli`` package the page check saw a binary blob.
    """
    page = "<html><body><h1>Menu</h1><p>Chicken sandwich $5.99</p></body></html>"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": _HTML, "content-encoding": "br"},
            content=brotli.compress(page.encode()),
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        result = fetcher.fetch("https://k.com/menu")
    assert result is not None
    assert result.text == page


def test_undecodable_brotli_body_is_a_network_error(tmp_path: Path) -> None:
    """A body that claims ``br`` but isn't brotli fails like any transport error."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, headers={"content-type": _HTML, "content-encoding": "br"}, content=b"not brotli"
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        assert fetcher.fetch("https://k.com/menu") is None


# -- robots.txt ----------------------------------------------------------------


def test_robots_disallow_is_honoured(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "/robots.txt": (200, "User-agent: *\nDisallow: /menu", _TEXT),
        "/menu": (200, "<html>menu</html>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert fetcher.allowed("https://k.com/about") is True
        assert fetcher.allowed("https://k.com/menu") is False
        # A robots-disallowed menu must not be discovered even though it 200s.
        assert _menus(fetcher, "https://k.com/") == ()
    assert "https://k.com/menu" not in calls


@pytest.mark.parametrize(
    ("robots", "path", "expected"),
    [
        # R05: longest match wins, not first match.
        ("User-agent: *\nAllow: /\nDisallow: /menu", "/menu", False),
        ("User-agent: *\nDisallow: /\nAllow: /menu", "/menu", True),
        # Allow wins an equal-length tie.
        ("User-agent: *\nDisallow: /menu\nAllow: /menu", "/menu", True),
        # R05: * and $ wildcards.
        ("User-agent: *\nDisallow: /*menu", "/our-menu", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/menu.pdf", False),
        ("User-agent: *\nDisallow: /*.pdf$", "/menu.pdf?v=2", True),
        # Query strings are part of the matched path.
        ("User-agent: *\nDisallow: /*?order=", "/menu?order=1", False),
        # Our own group beats the * group; other bots' groups don't apply to us.
        ("User-agent: *\nDisallow:\n\nUser-agent: helios-test\nDisallow: /", "/", False),
        ("User-agent: GPTBot\nDisallow: /", "/menu", True),
    ],
)
def test_robots_rules_follow_rfc_9309(
    tmp_path: Path, robots: str, path: str, expected: bool
) -> None:
    with _fetcher(tmp_path, {"/robots.txt": (200, robots, _TEXT)}) as fetcher:
        assert fetcher.allowed(f"https://k.com{path}") is expected


@pytest.mark.parametrize("status", [400, 404, 410])
def test_missing_robots_allows_all(tmp_path: Path, status: int) -> None:
    routes = {"/robots.txt": (status, "", _TEXT), "/menu": (200, "<html>m</html>", _HTML)}
    with _fetcher(tmp_path, routes) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is True


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_refused_or_failed_robots_defers_the_site(tmp_path: Path, status: int) -> None:
    calls: list[str] = []
    routes = {"/robots.txt": (status, "", _TEXT), "/menu": (200, "<html>m</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        attempt = fetcher.fetch_page("https://k.com/menu")
    assert isinstance(attempt, CaptureFailure)
    assert (attempt.outcome, attempt.reason_code) == ("skipped", "robots_unavailable")
    assert calls == ["https://k.com/robots.txt"]


@pytest.mark.parametrize("headers", [{"cf-mitigated": "challenge"}, {"content-type": _HTML}])
def test_a_200_challenge_or_html_page_is_not_a_robots_file(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, headers=headers, text="<html>Checking your browser</html>")

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        assert not fetcher.allowed("https://k.com/menu")


def test_unreachable_robots_defers_the_site(tmp_path: Path) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        assert fetcher.fetch("https://k.com/") is None
    assert calls == ["https://k.com/robots.txt"]


def test_robots_redirect_off_site_is_followed_and_its_rules_apply(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "https://k.com/robots.txt": (301, "https://cdn.example.net/robots.txt", _TEXT),
        "https://cdn.example.net/robots.txt": (200, "User-agent: *\nDisallow: /menu", _TEXT),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is False
        assert fetcher.allowed("https://k.com/about") is True
        assert fetcher.robots_unavailable_for("https://k.com/") is None
    assert calls == ["https://k.com/robots.txt", "https://cdn.example.net/robots.txt"]


def test_robots_redirect_off_site_to_a_404_allows_all(tmp_path: Path) -> None:
    routes = {
        "https://k.com/robots.txt": (302, "https://other.example/robots.txt", _TEXT),
        "https://other.example/robots.txt": (404, "", _TEXT),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is True


def test_more_than_five_robots_redirects_defer_the_site(tmp_path: Path) -> None:
    routes = {
        f"https://h{i}.example/robots.txt": (301, f"https://h{i + 1}.example/robots.txt", _TEXT)
        for i in range(8)
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert fetcher.allowed("https://h0.example/menu") is False


def test_an_oversized_robots_defers_the_site(tmp_path: Path) -> None:
    big = "User-agent: *\nDisallow: /menu\n" + "#" * MAX_BODY_BYTES
    with _fetcher(tmp_path, {"/robots.txt": (200, big, _TEXT)}) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is False


def test_a_robots_redirect_cached_under_the_old_rule_is_read_again(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "https://k.com/robots.txt": (301, "https://cdn.example.net/robots.txt", _TEXT),
        "https://cdn.example.net/robots.txt": (200, "User-agent: *\nDisallow: /", _TEXT),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        fetcher._failure_reason = "redirect_refused"  # noqa: SLF001 - as the old rule cached it
        fetcher._write_cache("https://k.com/robots.txt", None)  # noqa: SLF001
        assert fetcher.allowed("https://k.com/menu") is False
    assert "https://cdn.example.net/robots.txt" in calls


# -- (ADR-0010 Amendments 4, 7) the unreachable record dates the host -------------------

_MENU_PAGE = "<html><head><title>Menu</title></head><body><h1>Menu</h1>Tacos $3</body></html>"


def _days_ago(days: float) -> datetime:
    return datetime.fromtimestamp(FakeClock().wall, UTC) - timedelta(days=days)


def _unavailable(since: datetime | None) -> Callable[[str], datetime | None]:
    return lambda host: since if host == "k.com" else None


@pytest.mark.parametrize("days", [2, 45])
def test_an_unreachable_robots_keeps_its_record_and_defers(tmp_path: Path, days: int) -> None:
    since = _days_ago(days)
    with _fetcher(
        tmp_path, {"/robots.txt": (503, "", _TEXT)}, robots_unavailable_since=_unavailable(since)
    ) as fetcher:
        assert not fetcher.allowed("https://www.k.com/menu")
        assert fetcher.robots_unavailable_for("https://www.k.com/") == since


def test_a_readable_robots_applies_its_rules_whatever_the_record(tmp_path: Path) -> None:
    routes = {"/robots.txt": (200, "User-agent: *\nDisallow: /menu", _TEXT)}
    with _fetcher(
        tmp_path, routes, robots_unavailable_since=_unavailable(_days_ago(90))
    ) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is False
        assert fetcher.robots_unavailable_for("https://k.com/") is None


def test_a_4xx_robots_carries_no_unreachable_note(tmp_path: Path) -> None:
    routes = {"/robots.txt": (404, "", _TEXT)}
    with _fetcher(
        tmp_path, routes, robots_unavailable_since=_unavailable(_days_ago(90))
    ) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is True
        assert fetcher.robots_unavailable_for("https://k.com/") is None


def test_an_unreachable_site_keeps_its_robots_unavailable_verdict(tmp_path: Path) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with _fetcher(
        tmp_path,
        {},
        calls=calls,
        handler=handle,
        robots_unavailable_since=_unavailable(_days_ago(45)),
    ) as fetcher:
        attempt = fetcher.discover_menu_attempt("https://k.com/")
    assert isinstance(attempt, CaptureFailure)
    assert (attempt.outcome, attempt.reason_code) == ("skipped", "robots_unavailable")
    assert calls == ["https://k.com/robots.txt"]


def test_reverification_reads_robots_again_and_drops_the_note(tmp_path: Path) -> None:
    state = {"robots": 503}
    pages = {
        "/": "<html><body><a href='/menu'>Menu</a></body></html>",
        "/menu": _MENU_PAGE,
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(state["robots"], text="", headers={"content-type": _TEXT})
        body = pages.get(request.url.path, "nope")
        status = 200 if request.url.path in pages else 404
        return httpx.Response(status, text=body, headers={"content-type": _HTML})

    clock = FakeClock()
    with _fetcher(
        tmp_path,
        {},
        clock=clock,
        handler=handle,
        robots_unavailable_since=_unavailable(_days_ago(40)),
    ) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()
        assert fetcher.robots_unavailable_for("https://k.com/") is not None
        state["robots"] = 200
        clock.wall += CACHE_TTL_S + 1  # the next run: robots.txt is read again
        again = fetcher.verify_menu_attempt(
            "https://k.com/",
            "https://k.com/menu",
            not_before=datetime.fromtimestamp(clock.wall, UTC),
        )
    assert isinstance(again, MenuUrlDiscovery)
    assert again.robots_unavailable_since is None


def test_without_a_record_an_unreachable_robots_is_dated_by_this_attempt(tmp_path: Path) -> None:
    clock = FakeClock()
    routes = {"/robots.txt": (503, "", _TEXT), "/menu": (200, _MENU_PAGE, _HTML)}
    with _fetcher(
        tmp_path, routes, clock=clock, robots_unavailable_since=_unavailable(None)
    ) as fetcher:
        assert fetcher.allowed("https://k.com/menu") is False
        assert fetcher.robots_unavailable_for("https://k.com/") == datetime.fromtimestamp(
            clock.wall, UTC
        )


def test_crawl_delay_slows_the_host(tmp_path: Path) -> None:
    clock = FakeClock()
    routes = {"/robots.txt": (200, "User-agent: *\nCrawl-delay: 5", _TEXT)}
    with _fetcher(tmp_path, routes, clock=clock, min_interval_s=1.0) as fetcher:
        fetcher.fetch("https://k.com/a")
    assert clock.sleeps == [5.0]


def test_excessive_crawl_delay_skips_the_site(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/robots.txt": (200, "User-agent: *\nCrawl-delay: 3600", _TEXT)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert fetcher.fetch("https://k.com/menu") is None
    assert calls == ["https://k.com/robots.txt"]


# -- rate limit ----------------------------------------------------------------


def test_requests_to_one_host_are_spaced(tmp_path: Path) -> None:
    clock = FakeClock()
    with _fetcher(tmp_path, {}, clock=clock, min_interval_s=1.0) as fetcher:
        fetcher.fetch("https://k.com/a")  # robots.txt, then /a after 1 s
        clock.mono += 0.25
        fetcher.fetch("https://k.com/b")  # 0.25 s since /a
        fetcher.fetch("https://other.com/")  # a different host is not delayed by k.com
    assert clock.sleeps == [1.0, 0.75, 1.0]


# -- redirects -----------------------------------------------------------------


def test_same_site_redirects_are_followed(tmp_path: Path) -> None:
    routes = {
        "http://k.com/menu": (301, "https://www.k.com/menu", _HTML),
        "https://www.k.com/menu": (302, "/menu/", _HTML),
        "https://www.k.com/menu/": (200, "<html>menu</html>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        result = fetcher.fetch("http://k.com/menu")
    assert result is not None
    assert result.status == 200
    assert result.url == "https://www.k.com/menu/"


def test_each_hop_is_throttled(tmp_path: Path) -> None:
    clock = FakeClock()
    routes = {
        "https://k.com/menu": (301, "/menu/", _HTML),
        "https://k.com/menu/": (200, "<html>menu</html>", _HTML),
    }
    with _fetcher(tmp_path, routes, clock=clock, min_interval_s=1.0) as fetcher:
        fetcher.fetch("https://k.com/menu")
    assert clock.sleeps == [1.0, 1.0], "robots.txt → /menu → /menu/ each wait a second"


@pytest.mark.parametrize(
    "location",
    [
        "https://ordering.example.net/k",  # another site
        "http://192.168.1.10/admin",  # the Pi's LAN
        "http://127.0.0.1:8000/",  # loopback
        "http://[::ffff:10.0.0.1]/",  # IPv4-mapped private
        "ftp://k.com/menu.pdf",  # not http(s)
        "http://[::1",  # malformed Location
    ],
)
def test_redirects_off_policy_are_refused(tmp_path: Path, location: str) -> None:
    calls: list[str] = []
    routes = {"https://k.com/menu": (302, location, _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert fetcher.fetch("https://k.com/menu") is None
    assert calls == ["https://k.com/robots.txt", "https://k.com/menu"], "target never requested"


def test_malformed_website_is_a_failure_not_a_crash(tmp_path: Path) -> None:
    with _fetcher(tmp_path, {}) as fetcher:
        assert fetcher.fetch("http://[k.com/") is None


def test_host_resolving_to_a_private_address_is_refused(tmp_path: Path) -> None:
    calls: list[str] = []

    def resolve(host: str) -> Iterable[str]:
        return ["10.0.0.5"] if host == "intranet.k.com" else [_PUBLIC_IP]

    with _fetcher(tmp_path, {}, calls=calls, resolve=resolve) as fetcher:
        assert fetcher.fetch("https://intranet.k.com/") is None
        assert _menus(fetcher, "https://intranet.k.com/") == ()
    assert calls == []


def test_redirect_hop_disallowed_by_robots_is_not_requested(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "https://k.com/robots.txt": (200, "User-agent: *\nDisallow: /private", _TEXT),
        "https://k.com/menu": (302, "/private/menu", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert fetcher.fetch("https://k.com/menu") is None
    assert "https://k.com/private/menu" not in calls


def test_redirect_chain_is_capped(tmp_path: Path) -> None:
    routes = {f"https://k.com/{i}": (302, f"/{i + 1}", _HTML) for i in range(10)}
    with _fetcher(tmp_path, routes) as fetcher:
        assert fetcher.fetch("https://k.com/0") is None


@pytest.mark.parametrize(
    ("address", "public"),
    [
        (_PUBLIC_IP, True),
        ("2606:4700::1111", True),
        ("192.168.1.219", False),
        ("10.1.2.3", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("224.0.0.1", False),
        ("not-an-ip", False),
    ],
)
def test_is_public_address(address: str, public: bool) -> None:
    assert is_public_address(address) is public


# -- discovery -----------------------------------------------------------------


def test_discover_finds_well_known_menu_path(tmp_path: Path) -> None:
    routes = {
        "/": (200, "<html>home</html>", _HTML),
        "/menu": (200, "<html>the menu</html>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert found.menu_url == "https://k.com/menu"
    assert found.signal == "well_known"


def test_discover_falls_back_to_homepage_anchor(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="/specials-menu">Our Menu</a>', _HTML),
        "/specials-menu": (200, "<html>menu</html>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert found.menu_url == "https://k.com/specials-menu"
    assert found.signal == "crawled"


def test_discover_resolves_links_against_the_post_redirect_homepage(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "http://k.com/": (301, "https://www.k.com/en/", _HTML),
        "https://www.k.com/en/": (200, '<a href="dinner-menu">Dinner menu</a>', _HTML),
        "https://www.k.com/en/dinner-menu": (200, "<title>Dinner Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "http://k.com/")
    assert found.menu_url == "https://www.k.com/en/dinner-menu"
    assert "http://k.com/menu" not in calls, "well-known paths use the final homepage URL"


def test_discover_returns_none_when_no_candidate_resolves(tmp_path: Path) -> None:
    with _fetcher(tmp_path, {"/": (200, "<html>no menu here</html>", _HTML)}) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


# --- Review remediation S4 (R08, R33, R34, R75, R76) ----------------------------


def test_candidate_redirecting_back_to_homepage_is_rejected(tmp_path: Path) -> None:
    routes = {
        "/": (200, "<html>home</html>", _HTML),
        "/menu": (301, "/", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


def test_candidate_with_body_identical_to_homepage_is_rejected(tmp_path: Path) -> None:
    # A soft-404/SPA fallback answering every path with the homepage's own
    # markup (a distinct URL, not a redirect) must not be accepted either.
    routes = {
        "/": (200, "<html>Welcome home</html>", _HTML),
        "/menu": (200, "<html>Welcome home</html>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


def test_catch_all_site_rejects_a_well_known_path_with_no_real_title(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, text="<html>nothing to see here</html>", headers={"content-type": _HTML}
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        # /menu 200s (like every other path on this catch-all host) but its
        # own content never says "menu" anywhere but the URL, which a
        # catch-all site must not be trusted for (R08).
        assert _menus(fetcher, "https://k.com/") == ()


def test_catch_all_site_still_accepts_a_well_known_path_with_a_real_title(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/menu":
            return httpx.Response(
                200, text="<title>Our Menu</title>", headers={"content-type": _HTML}
            )
        return httpx.Response(
            200, text="<html>generic catch-all page</html>", headers={"content-type": _HTML}
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert (found.menu_url, found.signal) == ("https://k.com/menu", "well_known")


# -- platform sites (D3.5) ------------------------------------------------------


def test_platform_website_is_verified_directly_with_no_root_probe(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/venue-1": (200, "<title>Venue - Menu</title>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "https://order.toasttab.com/venue-1")
    assert (found.menu_url, found.signal) == ("https://order.toasttab.com/venue-1", "platform")
    assert "https://order.toasttab.com/menu" not in calls, "R33: no root-path probe on a platform"


def test_platform_root_website_is_not_a_menu(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/": (200, "<html>facebook</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert _menus(fetcher, "https://www.facebook.com/") == ()
    assert calls == [], "a platform's root belongs to the platform (R33)"


def test_own_site_never_falls_back_to_a_social_link(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="https://www.facebook.com/kerbey">Facebook</a>', _HTML),
        "https://www.facebook.com/kerbey": (200, "<html>fb</html>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


def test_catch_all_probe_only_runs_when_a_well_known_path_answers(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/": (200, "<html>no menu here</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()
    assert not [c for c in calls if "helios-probe-" in c], "no 200 well-known path, no probe"


def test_platform_website_that_fails_to_fetch_yields_no_menu(tmp_path: Path) -> None:
    with _fetcher(tmp_path, {}) as fetcher:  # /venue-1 falls through to the 404 default
        assert _menus(fetcher, "https://order.toasttab.com/venue-1") == ()


def test_own_site_falls_back_to_a_homepage_platform_link(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="https://order.toasttab.com/venue-1">Order Online</a>', _HTML),
        "https://order.toasttab.com/venue-1": (200, "<title>Venue Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert (found.menu_url, found.signal) == ("https://order.toasttab.com/venue-1", "platform")


def test_a_platform_link_that_fails_to_verify_keeps_the_own_site_menu(tmp_path: Path) -> None:
    routes = {
        "/": (
            200,
            '<a href="/menu">Our Menu</a>'
            '<a href="https://order.toasttab.com/venue-1">Order Online</a>',
            _HTML,
        ),
        "/menu": (200, "<title>Our Menu</title>", _HTML),
        # the Toast page falls through to the 404 default
    }
    with _fetcher(tmp_path, routes) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert (found.menu_url, found.signal) == ("https://k.com/menu", "well_known")


# -- platform menus alongside the site's own (S6b, ADR-0011 §7) ---------------------


def test_own_site_menu_and_a_platform_menu_are_both_returned(tmp_path: Path) -> None:
    routes = {
        "/": (
            200,
            '<a href="/menu">Our Menu</a>'
            '<a href="https://order.toasttab.com/venue-1">Order Online</a>',
            _HTML,
        ),
        "/menu": (200, "<title>Our Menu</title>", _HTML),
        "https://order.toasttab.com/venue-1": (200, "<title>Venue Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        own, toast = _menus(fetcher, "https://k.com/")
    assert (own.menu_url, own.signal, own.found_via) == ("https://k.com/menu", "well_known", None)
    assert (toast.menu_url, toast.signal, toast.found_via) == (
        "https://order.toasttab.com/venue-1",
        "platform",
        "https://k.com/",
    )


def test_platform_menus_are_one_per_host_and_capped(tmp_path: Path) -> None:
    calls: list[str] = []
    pages = [
        "https://order.toasttab.com/online/venue",
        "https://order.toasttab.com/online/venue#menu",  # the same page: not tried twice
        "https://www.doordash.com/store/venue-1/",
        "https://www.grubhub.com/restaurant/venue-2",
        "https://www.ubereats.com/store/venue-3",  # past MAX_PLATFORM_CANDIDATES
    ]
    routes: dict[str, Route] = {
        "/": (200, "".join(f'<a href="{url}">Order</a>' for url in pages), _HTML),
        "/menu": (200, "<title>Menu</title>", _HTML),
        **dict.fromkeys(pages, (200, "<h1>Online menu</h1>", _HTML)),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = _menus(fetcher, "https://k.com/")
    assert [f.menu_url for f in found] == [
        "https://k.com/menu",
        "https://order.toasttab.com/online/venue",
        "https://www.doordash.com/store/venue-1/",
        "https://www.grubhub.com/restaurant/venue-2",
    ]
    assert pages[1] not in calls and pages[4] not in calls


def test_social_links_and_platform_roots_stay_excluded_beside_a_site_menu(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    routes = {
        "/": (
            200,
            '<a href="/menu">Menu</a>'
            '<a href="https://www.facebook.com/venue">Facebook</a>'
            '<a href="https://linktr.ee/venue">Links</a>'
            '<a href="https://pos.toasttab.com/">Powered by Toast</a>',
            _HTML,
        ),
        "/menu": (200, "<title>Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert found.menu_url == "https://k.com/menu"
    assert not [c for c in calls if "facebook" in c or "linktr" in c or "toasttab" in c]


def test_discover_attempt_returns_every_verified_menu(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="https://www.doordash.com/store/v-1/">Delivery</a>', _HTML),
        "/menu": (200, "<title>Menu</title>", _HTML),
        "https://www.doordash.com/store/v-1/": (200, "<title>Store menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = fetcher.discover_menu_attempt("https://k.com/")
    assert isinstance(found, tuple)
    assert [f.signal for f in found if isinstance(f, MenuUrlDiscovery)] == [
        "well_known",
        "platform",
    ]


# -- sitemaps (R75) --------------------------------------------------------------


def test_sitemap_url_comes_from_robots_sitemap_directive(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "/": (200, "<html>home</html>", _HTML),
        "/robots.txt": (200, "User-agent: *\nSitemap: https://k.com/custom-sitemap.xml", _TEXT),
        "/custom-sitemap.xml": (
            200,
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://k.com/dinner-menu</loc></url></urlset>",
            "application/xml",
        ),
        "/dinner-menu": (200, "<title>Dinner Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert found.menu_url == "https://k.com/dinner-menu"
    assert "https://k.com/custom-sitemap.xml" in calls
    assert "https://k.com/sitemap.xml" not in calls


def test_sitemap_index_children_are_expanded_for_menu_matches(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "/": (200, "<html>home</html>", _HTML),
        "/sitemap.xml": (
            200,
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<sitemap><loc>https://k.com/sitemap-pages.xml</loc></sitemap>"
            "</sitemapindex>",
            "application/xml",
        ),
        "/sitemap-pages.xml": (
            200,
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://k.com/lunch-menu</loc></url></urlset>",
            "application/xml",
        ),
        "/lunch-menu": (200, "<title>Lunch Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "https://k.com/")
    assert found.menu_url == "https://k.com/lunch-menu"
    assert "https://k.com/sitemap-pages.xml" in calls, "index children must be fetched"
    assert "https://k.com/sitemap-pages.xml" not in [c for c in calls if c == found.menu_url], (
        "an index child is a sitemap document, never a page candidate itself"
    )


def test_fetch_decompresses_gzip_urls(tmp_path: Path) -> None:
    xml = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://k.com/menu</loc></url></urlset>"
    )
    compressed = gzip.compress(xml.encode("utf-8"))

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=compressed, headers={"content-type": "application/gzip"})

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        result = fetcher.fetch("https://k.com/sitemap.xml.gz")
    assert result is not None
    assert result.text == xml


def test_gz_url_already_decoded_by_content_encoding_passes_through(tmp_path: Path) -> None:
    # A CDN serving sitemap.xml.gz with Content-Encoding: gzip: httpx decodes
    # it, so the body is plain XML and must not be gunzipped a second time.
    xml = "<urlset><url><loc>https://k.com/menu</loc></url></urlset>"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=gzip.compress(xml.encode("utf-8")),
            headers={"content-type": "application/xml", "content-encoding": "gzip"},
        )

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        result = fetcher.fetch("https://k.com/sitemap.xml.gz")
    assert result is not None
    assert result.text == xml


def test_gzip_bomb_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A tiny compressed payload that decompresses far past the cap must be
    # refused rather than decompressed in full (R75).
    monkeypatch.setattr(web_client_module, "MAX_BODY_BYTES", 100)
    compressed = gzip.compress(b"x" * 10_000)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=compressed, headers={"content-type": "application/gzip"})

    with _fetcher(tmp_path, {}, handler=handle) as fetcher:
        assert fetcher.fetch("https://k.com/big.xml.gz") is None


@pytest.mark.parametrize("platform", [False, True])
def test_lifecycle_verification_refetches_pre_transition_cache(
    tmp_path: Path, platform: bool
) -> None:
    from datetime import UTC, datetime

    from apps.discovery.web_client import MenuUrlDiscovery

    clock = FakeClock()
    calls: list[str] = []
    website = "https://kitchen.example.com/"
    menu = "https://www.toasttab.com/kitchen" if platform else website + "menu"
    routes = {
        "/robots.txt": (200, "User-agent: *\nAllow: /", "text/plain"),
        website: (200, "<h1>Kitchen</h1>", _HTML),
        menu: (200, "<h1>Menu</h1><p>Tacos $10</p>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls, clock=clock) as fetcher:
        assert fetcher.fetch(menu)
        assert calls.count(menu) == 1
        clock.wall += 5
        floor = datetime.fromtimestamp(clock.wall, UTC)
        result = fetcher.verify_menu_attempt(website, menu, not_before=floor)
        assert isinstance(result, MenuUrlDiscovery)
        assert result.fetched_at >= floor
        assert calls.count(menu) == 2
        fetcher.verify_menu_attempt(website, menu, not_before=floor)
        assert calls.count(menu) == 2  # post-transition bytes are reusable


@pytest.mark.parametrize("failure", ["robots", "http", "soft404", "other_host", "platform_root"])
def test_lifecycle_verification_rejects_failed_or_unrelated_pages(
    tmp_path: Path, failure: str
) -> None:
    from datetime import UTC, datetime

    from apps.discovery.web_client import CaptureFailure

    website = "https://kitchen.example.com/"
    menu = (
        "https://www.toasttab.com/"
        if failure == "platform_root"
        else "https://other.example.com/menu"
        if failure == "other_host"
        else website + "menu"
    )
    home = "<h1>Menu</h1> Same content"
    routes = {
        "/robots.txt": (
            200,
            "User-agent: *\nDisallow: /" if failure == "robots" else "",
            "text/plain",
        ),
        website: (200, home, _HTML),
        menu: (503 if failure == "http" else 200, home, _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        result = fetcher.verify_menu_attempt(
            website, menu, not_before=datetime(2026, 1, 1, tzinfo=UTC)
        )
        assert isinstance(result, CaptureFailure)


# -- ADR-0015: platform content check, chain homepages, re-check verdicts ---------


def test_a_platform_link_without_menu_content_is_not_saved(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="https://payroll.toasttab.com/Jobs/venue">Jobs</a>', _HTML),
        "https://payroll.toasttab.com/Jobs/venue": (200, "<title>Job Listings</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


def test_a_platform_website_without_menu_content_is_a_failed_attempt(tmp_path: Path) -> None:
    from apps.discovery.web_client import CaptureFailure

    routes = {"/venue-1": (200, "<title>Online Ordering | Clover</title>", _HTML)}
    with _fetcher(tmp_path, routes) as fetcher:
        attempt = fetcher.discover_menu_attempt("https://www.clover.com/venue-1")
    assert isinstance(attempt, CaptureFailure)
    assert (attempt.outcome, attempt.reason_code) == ("failed", "no_menu_found")


_CHAIN = [
    "https://order.toasttab.com/online/joes-north-lamar",
    "https://order.toasttab.com/online/joes-east-sixth",
    "https://order.toasttab.com/online/joes-south",
]


def _chain_routes(pages: dict[str, str]) -> dict[str, Route]:
    home = "".join(f'<a href="{url}">Order {i}</a>' for i, url in enumerate(_CHAIN))
    return {"/": (200, home, _HTML), **{url: (200, body, _HTML) for url, body in pages.items()}}


def test_a_chain_homepage_keeps_only_the_page_showing_the_venue_address(tmp_path: Path) -> None:
    routes = _chain_routes(
        {
            _CHAIN[0]: "<title>Joe's Menu</title><p>8000 N Lamar Blvd</p>",
            _CHAIN[1]: "<title>Joe's Menu</title><p><span>1501</span> E. 6th St</p>",
            _CHAIN[2]: "<title>Joe's Menu</title><p>1600 E 6th St</p>",
        }
    )
    with _fetcher(tmp_path, routes) as fetcher:
        (found,) = _menus(fetcher, "https://joes.com/", address="1501 E 6th St, Austin")
    assert (found.menu_url, found.signal) == (_CHAIN[1], "platform")


@pytest.mark.parametrize("address", [None, "999 Nowhere Rd", "1501 E 6th St"])
def test_a_chain_homepage_without_one_address_match_is_ambiguous(
    tmp_path: Path, address: str | None
) -> None:
    both = "<title>Joe's Menu</title><p>1501 E 6th St</p>"
    routes = _chain_routes({_CHAIN[0]: both, _CHAIN[1]: both, _CHAIN[2]: both})
    with _fetcher(tmp_path, routes) as fetcher:
        found = fetcher.discover_menu_url("https://joes.com/", address=address)
    assert found == (PlatformAmbiguous("toasttab.com"),)


def test_chain_candidates_are_tried_best_address_match_first_and_capped(tmp_path: Path) -> None:
    calls: list[str] = []
    extra = "https://order.toasttab.com/online/joes-airport"
    pages = [extra, *_CHAIN, "https://order.toasttab.com/online/joes-1501-e-6th"]
    routes: dict[str, Route] = {
        "/": (200, "".join(f'<a href="{url}">Order</a>' for url in pages), _HTML),
        pages[-1]: (200, "<title>Joe's Menu</title><p>1501 E 6th St</p>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        (found,) = _menus(fetcher, "https://joes.com/", address="1501 E 6th St")
    assert found.menu_url == pages[-1]
    fetched = [c for c in calls if "toasttab" in c and not c.endswith("/robots.txt")]
    assert len(fetched) == 3  # noqa: PLR2004 - MAX_CHAIN_CANDIDATES


def test_verification_rejects_a_platform_page_without_menu_content(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from apps.discovery.web_client import CaptureFailure

    menu = "https://www.toasttab.com/kitchen/giftcards"
    routes = {"/robots.txt": (404, "", _TEXT), menu: (200, "<title>Gift Cards</title>", _HTML)}
    with _fetcher(tmp_path, routes) as fetcher:
        result = fetcher.verify_menu_attempt(
            "https://kitchen.example.com/", menu, not_before=datetime(2026, 1, 1, tzinfo=UTC)
        )
    assert isinstance(result, CaptureFailure)
    assert (result.outcome, result.reason_code) == ("failed", "no_menu_found")


@pytest.mark.parametrize(
    ("home_status", "menu_body", "reason"),
    [
        (200, "<title>About us</title>", "no_menu_found"),  # a verdict on the page
        (503, "<title>Menu</title>", "http_503"),  # no verdict: the homepage is down
    ],
)
def test_verification_tells_a_page_verdict_from_an_unreadable_homepage(
    tmp_path: Path, home_status: int, menu_body: str, reason: str
) -> None:
    from datetime import UTC, datetime

    from apps.discovery.web_client import CaptureFailure

    website = "https://kitchen.example.com/"
    routes = {
        "/robots.txt": (404, "", _TEXT),
        website: (home_status, "<h1>Kitchen</h1>", _HTML),
        website + "menu": (200, menu_body, _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        result = fetcher.verify_menu_attempt(
            website, website + "menu", not_before=datetime(2026, 1, 1, tzinfo=UTC)
        )
    assert isinstance(result, CaptureFailure)
    assert result.reason_code == reason


def test_the_injected_page_check_decides_and_names_the_verifier(tmp_path: Path) -> None:
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class RejectAll:
        name: str = "reject-all-v1"

        def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool:
            return False

    routes = {"/": (200, "<h1>Home</h1>", _HTML), "/menu": (200, "<title>Menu</title>", _HTML)}
    with _fetcher(tmp_path / "default", routes) as default:
        assert default.verifier == "s4-v1"
        assert len(_menus(default, "https://k.com/")) == 1
    with _fetcher(tmp_path / "strict", routes, page_check=RejectAll()) as fetcher:
        assert fetcher.verifier == "reject-all-v1"
        assert _menus(fetcher, "https://k.com/") == ()


# -- several own-site pages (ADR-0022) -------------------------------------------


def test_discover_returns_every_verified_own_site_page_in_rank_order(tmp_path: Path) -> None:
    # Tex Mex Joe's shape: meal-period links only, which the old lexicon missed.
    routes = {
        "/": (
            200,
            '<a href="/lunch">Lunch</a><a href="/services3">Breakfast</a>'
            '<a href="/blank">Drinks/Desserts/Kid\'s Menu</a><a href="/contact">Contact</a>',
            _HTML,
        ),
        "/lunch": (200, "<title>Lunch Menu</title><p>Enchiladas $11</p>", _HTML),
        "/services3": (200, "<title>Breakfast Menu</title><p>Migas $9</p>", _HTML),
        "/blank": (200, "<title>Drinks Menu</title><p>Margarita $8</p>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = _menus(fetcher, "https://joes.com/")
    assert [m.menu_url for m in found] == [
        "https://joes.com/lunch",
        "https://joes.com/services3",
        "https://joes.com/blank",
    ]
    assert all(m.page_html for m in found), "each page's bytes reach the pipeline's checks"


def test_two_candidates_landing_on_one_page_count_once(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<a href="/our-menu">Menu</a>', _HTML),
        "/menu": (301, "https://k.com/our-menu", _HTML),
        "/our-menu": (200, "<title>Our Menu</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = _menus(fetcher, "https://k.com/")
    assert [m.menu_url for m in found] == ["https://k.com/our-menu"]


def test_a_deep_link_website_page_is_itself_the_first_candidate(tmp_path: Path) -> None:
    calls: list[str] = []
    website = "https://orders.example.com/order-online/jefes-austin"
    routes = {
        website: (200, "<title>Jefes Menu</title><p>Tacos $3</p>", _HTML),
        "/menu": (200, "<title>Dinner Menu</title><p>Fajitas $15</p>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = _menus(fetcher, website)
        assert [(m.menu_url, m.signal) for m in found] == [
            (website, "website"),
            ("https://orders.example.com/menu", "well_known"),
        ]
        assert calls.count(website) == 1, "judged from the bytes already fetched"
        recheck = fetcher.verify_menu_attempt(website, website, not_before=found[0].fetched_at)
        assert isinstance(recheck, MenuUrlDiscovery), "a re-check accepts the website page"


def test_a_root_homepage_that_prints_the_menu_is_the_last_resort(tmp_path: Path) -> None:
    # ADR-0026: nothing else verifies, so the homepage itself is judged, from its bytes.
    calls: list[str] = []
    routes = {"/": (200, "<title>Our Menu</title><p>Tacos $3</p>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = _menus(fetcher, "https://k.com/")
        assert [(m.menu_url, m.signal) for m in found] == [("https://k.com/", "homepage")]
        assert calls.count("https://k.com/") == 1, "judged from the bytes already fetched"
        assert found[0].page_html, "its bytes reach the pipeline's wrong-place check"
        recheck = fetcher.verify_menu_attempt(
            "https://k.com/", "https://k.com/", not_before=found[0].fetched_at
        )
        assert isinstance(recheck, MenuUrlDiscovery), "a re-check accepts the homepage itself"


def test_the_homepage_is_not_taken_beside_a_page_that_verifies(tmp_path: Path) -> None:
    routes = {
        "/": (200, '<title>Our Menu</title><p>Tacos $3</p><a href="/menu">Menu</a>', _HTML),
        "/menu": (200, "<title>Dinner Menu</title><p>Fajitas $15</p>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = _menus(fetcher, "https://k.com/")
    assert [(m.menu_url, m.signal) for m in found] == [("https://k.com/menu", "well_known")]


def test_a_homepage_that_is_no_menu_is_not_taken(tmp_path: Path) -> None:
    routes = {"/": (200, "<h1>Welcome</h1><p>Open daily</p>", _HTML)}
    with _fetcher(tmp_path, routes) as fetcher:
        assert _menus(fetcher, "https://k.com/") == ()


def test_a_saved_menu_page_that_now_lands_on_the_homepage_fails(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    floor_at = datetime(2020, 1, 1, tzinfo=UTC)
    # The menu page was removed and redirects home: not silently the homepage's record.
    routes = {
        "/": (200, "<title>Our Menu</title><p>Tacos $3</p>", _HTML),
        "/menu": (301, "https://k.com/", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        itself = fetcher.verify_menu_attempt(
            "https://k.com/", "https://k.com/", not_before=floor_at
        )
        assert isinstance(itself, MenuUrlDiscovery), "the homepage itself verifies ..."
        recheck = fetcher.verify_menu_attempt(
            "https://k.com/", "https://k.com/menu", not_before=floor_at
        )  # ... but a saved /menu that lands on it does not
    assert not isinstance(recheck, MenuUrlDiscovery) and recheck.reason_code == "no_menu_found"


# -- a website that moved to another host (ADR-0010 Amendment 5) ------------------------

_NEW_HOME = '<title>Casa Nueva</title><a href="/our-menu">Menu</a>'


def _moved_routes(**extra: Route) -> dict[str, Route]:
    routes: dict[str, Route] = {
        "https://old.com/": (301, "https://www.new.com/", _HTML),
        "https://www.new.com/": (200, _NEW_HOME, _HTML),
        "https://www.new.com/our-menu": (200, _MENU_PAGE, _HTML),
    }
    routes.update(extra)
    return routes


def test_a_moved_website_is_crawled_at_its_new_host(tmp_path: Path) -> None:
    calls: list[str] = []
    with _fetcher(tmp_path, _moved_routes(), calls=calls) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
        assert fetcher.fetch("https://old.com/") is None, "the website keeps its same-site verdict"
    assert isinstance(found, tuple)
    (page,) = found
    assert isinstance(page, MenuUrlDiscovery)
    assert page.menu_url == "https://www.new.com/our-menu"
    assert page.moved_to == "https://www.new.com/"
    assert page.site_html == _NEW_HOME, "the new homepage travels with the page for the guard"
    assert "https://www.new.com/robots.txt" in calls, "the new host's own robots.txt is read"


def test_a_moved_website_obeys_the_new_hosts_robots(tmp_path: Path) -> None:
    calls: list[str] = []
    robots = (200, "User-agent: *\nDisallow: /our-menu", _TEXT)
    routes = _moved_routes(**{"https://www.new.com/robots.txt": robots})
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
    assert isinstance(found, CaptureFailure)
    assert (found.outcome, found.reason_code) == ("skipped", "redirect_refused")
    assert "https://www.new.com/our-menu" not in calls


def test_a_moved_homepage_hop_robots_disallows_is_not_requested(tmp_path: Path) -> None:
    calls: list[str] = []
    routes: dict[str, Route] = {
        "https://old.com/": (301, "https://hop.net/go", _HTML),
        "https://hop.net/robots.txt": (200, "User-agent: *\nDisallow: /go", _TEXT),
        "https://hop.net/go": (301, "https://www.new.com/", _HTML),
        "https://www.new.com/": (200, _NEW_HOME, _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
    assert isinstance(found, CaptureFailure) and found.reason_code == "redirect_refused"
    assert "https://hop.net/go" not in calls
    assert not any(call.startswith("https://www.new.com") for call in calls)


def test_a_moved_homepage_chain_is_capped_at_five_hops(tmp_path: Path) -> None:
    calls: list[str] = []
    routes: dict[str, Route] = {"https://old.com/": (301, "https://h0.net/", _HTML)}
    routes.update({f"https://h{i}.net/": (301, f"https://h{i + 1}.net/", _HTML) for i in range(9)})
    routes["https://h9.net/"] = (200, _MENU_PAGE, _HTML)
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
    assert isinstance(found, CaptureFailure) and found.reason_code == "redirect_refused"
    assert "https://h5.net/" not in calls, "old.com plus five hops, no more"


def test_a_moved_homepage_never_reaches_a_private_address(tmp_path: Path) -> None:
    calls: list[str] = []

    def resolve(host: str) -> Iterable[str]:
        return ["192.168.1.191"] if host == "www.new.com" else [_PUBLIC_IP]

    with _fetcher(tmp_path, _moved_routes(), calls=calls, resolve=resolve) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
    assert isinstance(found, CaptureFailure) and found.reason_code == "redirect_refused"
    assert not any("new.com" in call for call in calls)


def test_a_moved_website_with_no_menu_keeps_redirect_refused(tmp_path: Path) -> None:
    routes: dict[str, Route] = {
        "https://old.com/": (302, "https://parked.example/", _HTML),
        "https://parked.example/": (200, "<title>This domain is for sale</title>", _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = fetcher.discover_menu_attempt("https://old.com/")
    assert isinstance(found, CaptureFailure)
    assert (found.outcome, found.reason_code) == ("skipped", "redirect_refused")


def test_a_same_site_redirect_is_not_a_move(tmp_path: Path) -> None:
    routes: dict[str, Route] = {
        "http://k.com/": (301, "https://www.k.com/", _HTML),
        "https://www.k.com/": (200, '<a href="/our-menu">Menu</a>', _HTML),
        "https://www.k.com/our-menu": (200, _MENU_PAGE, _HTML),
    }
    with _fetcher(tmp_path, routes) as fetcher:
        found = fetcher.discover_menu_attempt("http://k.com/")
    assert isinstance(found, tuple)
    (page,) = found
    assert isinstance(page, MenuUrlDiscovery) and page.moved_to is None


def test_a_moved_websites_page_is_rechecked_at_the_new_host(tmp_path: Path) -> None:
    floor_at = datetime(2020, 1, 1, tzinfo=UTC)
    with _fetcher(tmp_path, _moved_routes()) as fetcher:
        result = fetcher.verify_menu_attempt(
            "https://www.new.com/", "https://www.new.com/our-menu", not_before=floor_at
        )
    assert isinstance(result, MenuUrlDiscovery)
    assert result.site_html == _NEW_HOME


# -- refusals stop the host (ADR-0010 Amendment 8) ------------------------------


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectTimeout("slow"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
        httpx.RemoteProtocolError("reset"),
    ],
)
def test_a_robots_network_or_tls_failure_defers_the_site(
    tmp_path: Path, error: httpx.HTTPError
) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        raise error

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        attempt = fetcher.fetch_page("https://k.com/menu")
    assert isinstance(attempt, CaptureFailure)
    assert (attempt.outcome, attempt.reason_code) == ("skipped", "robots_unavailable")
    assert calls == ["https://k.com/robots.txt"]


@pytest.mark.parametrize("status", [403, 429])
def test_a_refused_page_stops_its_host_for_the_run(tmp_path: Path, status: int) -> None:
    calls: list[str] = []
    routes = {
        "/robots.txt": (404, "", _TEXT),
        "https://k.com/a": (status, "no", _HTML),
        "https://k.com/b": (200, "<html>b</html>", _HTML),
        "https://other.com/b": (200, "<html>b</html>", _HTML),
    }
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        first = fetcher.fetch_page("https://k.com/a")
        second = fetcher.fetch_page("https://k.com/b")
        www = fetcher.fetch_page("https://www.k.com/b")  # the same site: its robots.txt neither
        elsewhere = fetcher.fetch_page("https://other.com/b")
    assert isinstance(first, CaptureFailure) and first.reason_code == f"http_{status}"
    assert isinstance(second, CaptureFailure)
    assert (second.outcome, second.reason_code) == ("failed", f"http_{status}")
    assert isinstance(www, CaptureFailure)
    assert not isinstance(elsewhere, CaptureFailure)
    assert [c for c in calls if "k.com" in c and "other" not in c] == [
        "https://k.com/robots.txt",
        "https://k.com/a",
    ]


@pytest.mark.parametrize(
    ("headers", "body"),
    [({"cf-mitigated": "challenge"}, "wait"), ({}, "<title>Just a moment...</title>")],
)
def test_a_challenge_stops_its_host(tmp_path: Path, headers: dict[str, str], body: str) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/a":
            return httpx.Response(503, headers=headers, text=body)
        return httpx.Response(200, text="<html>b</html>", headers={"content-type": _HTML})

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        fetcher.fetch_page("https://k.com/a")
        second = fetcher.fetch_page("https://k.com/b")
    assert isinstance(second, CaptureFailure) and second.reason_code == "http_503"
    assert calls == ["https://k.com/robots.txt", "https://k.com/a"]


def test_a_challenge_with_status_200_is_a_recordable_failure(tmp_path: Path) -> None:
    """P8-53: http robots.txt is fine, the https one is a 200 marked as a challenge. The
    second fetch read ``http_200``, which Bronze refuses, and that ended the whole run."""
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.scheme == "http":
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="", headers={"content-type": _TEXT})
            return httpx.Response(301, headers={"location": "https://k.com/"})
        return httpx.Response(200, headers={"cf-mitigated": "challenge"})

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        failures = [fetcher.fetch_page("http://k.com/") for _ in range(2)]
    assert [(f.outcome, f.reason_code) for f in failures if isinstance(f, CaptureFailure)] == [
        ("skipped", "robots_unavailable"),
        ("skipped", "bot_challenge"),
    ]
    for failure in failures:
        assert isinstance(failure, CaptureFailure)
        validate_outcome(failure.outcome, failure.reason_code)
    assert calls.count("https://k.com/robots.txt") == 1


def test_a_403_robots_txt_defers_every_page_of_the_host(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/robots.txt": (403, "", _TEXT), "/a": (200, "<html>a</html>", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        reasons = [fetcher.fetch_page(f"https://k.com/{p}") for p in ("a", "b")]
    assert [(r.outcome, r.reason_code) for r in reasons if isinstance(r, CaptureFailure)] == [
        ("skipped", "robots_unavailable"),
        ("skipped", "robots_unavailable"),
    ]
    assert calls == ["https://k.com/robots.txt"]


def test_retry_after_holds_the_host_in_this_run_and_the_next(tmp_path: Path) -> None:
    calls: list[str] = []
    clock = FakeClock()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/busy":
            return httpx.Response(503, headers={"retry-after": "120"})
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": _HTML})

    with _fetcher(tmp_path, {}, calls=calls, clock=clock, handler=handle) as fetcher:
        fetcher.fetch_page("https://k.com/busy")
        held = fetcher.fetch_page("https://k.com/a")
    assert isinstance(held, CaptureFailure) and held.reason_code == "http_503"
    assert "https://k.com/a" not in calls

    clock.wall += 60  # a new run (a new fetcher and host state): still held
    with _fetcher(tmp_path, {}, calls=calls, clock=clock, handler=handle) as fetcher:
        assert isinstance(fetcher.fetch_page("https://k.com/b"), CaptureFailure)
    assert "https://k.com/b" not in calls

    clock.wall += 61  # past Retry-After
    with _fetcher(tmp_path, {}, calls=calls, clock=clock, handler=handle) as fetcher:
        assert not isinstance(fetcher.fetch_page("https://k.com/c"), CaptureFailure)
    assert calls[-1] == "https://k.com/c"


def test_a_429_robots_retry_after_is_honoured_by_a_later_run(tmp_path: Path) -> None:
    calls: list[str] = []
    clock = FakeClock()

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": str(30 * 24 * 3600)})

    with _fetcher(tmp_path, {}, calls=calls, clock=clock, handler=handle) as fetcher:
        assert not fetcher.allowed("https://k.com/menu")
    clock.wall += 8 * 24 * 3600  # the cached robots.txt has expired; Retry-After has not
    with _fetcher(tmp_path, {}, calls=calls, clock=clock, handler=handle) as fetcher:
        assert not fetcher.allowed("https://k.com/menu")
    assert calls == ["https://k.com/robots.txt"]


def test_retry_after_s_reads_seconds_and_http_dates() -> None:
    now = 1_800_000_000.0
    later = datetime.fromtimestamp(now + 90, UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    earlier = datetime.fromtimestamp(now - 90, UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert retry_after_s("120", now) == 120.0
    assert retry_after_s(later, now) == 90.0
    assert retry_after_s(earlier, now) == 0.0
    assert retry_after_s("soon", now) is None
    assert retry_after_s(None, now) is None


def test_a_robots_entry_cached_under_an_older_policy_is_read_again(tmp_path: Path) -> None:
    # (review R10) an entry from before Amendment 8 lost the challenge signal: a fresh read
    # of this 404 is a challenge, so the site is deferred, not allowed from the old entry
    url = "https://k.com/robots.txt"
    old_entry = {
        "fetched_at": FakeClock().wall,
        "reason_code": None,
        "result": {
            "url": url,
            "status": 404,
            "body_b64": "",
            "encoding": "utf-8",
            "content_type": _TEXT,
            "content_hash": "sha256:" + hashlib.sha256(b"").hexdigest(),
        },
    }
    (tmp_path / f"{hashlib.sha256(url.encode()).hexdigest()}.json").write_text(
        json.dumps(old_entry), encoding="utf-8"
    )
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, headers={"cf-mitigated": "challenge"})

    with _fetcher(tmp_path, {}, calls=calls, handler=handle) as fetcher:
        assert not fetcher.allowed("https://k.com/menu")
    assert calls == [url]


def test_a_cached_refusal_stops_the_host_in_a_restarted_run(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {"/robots.txt": (404, "", _TEXT), "/a": (429, "slow", _HTML), "/b": (200, "b", _HTML)}
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:
        fetcher.fetch_page("https://k.com/a")
    with _fetcher(tmp_path, routes, calls=calls) as fetcher:  # restarted: the cache answers
        fetcher.fetch_page("https://k.com/a")
        held = fetcher.fetch_page("https://k.com/b")
    assert isinstance(held, CaptureFailure) and held.reason_code == "http_429"
    assert calls == ["https://k.com/robots.txt", "https://k.com/a"]
