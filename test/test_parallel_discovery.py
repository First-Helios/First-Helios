"""Host-parallel discovery (ADR-0034): pacer, shared robots.txt, grouping, the coordinator.

No database and no network: fetchers use a mock transport, ``_resolve_venue`` is
faked for the coordinator tests. The PostgreSQL run with two workers is in
``test_parallel_discovery_db.py``.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import fields
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy.exc import DBAPIError

import apps.discovery.url_pipeline as url_pipeline
from apps.discovery.resolve_urls import MAX_WORKERS, _parse_args, _workers, stop_on_signals
from apps.discovery.url_pipeline import SecondaryWebsite, UrlDiscoveryReport, VenueToResolve
from apps.discovery.url_workers import (
    WORKER_THREAD_PREFIX,
    LockedVerifier,
    add_report,
    host_groups,
    run_workers,
)
from apps.discovery.web_client import HeuristicVerifier, HostState, SiteFetcher
from apps.menu_pipeline.render import RenderStats, RobotsAnswer, RobotsCache
from test.test_web_client import FakeClock

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_HTML = "text/html"
_TEXT = "text/plain"
_NOW = datetime(2026, 12, 5, tzinfo=UTC)


def _shared_fetcher(
    cache_dir: Path,
    hosts: HostState,
    handle: Callable[[httpx.Request], httpx.Response],
    *,
    clock: FakeClock | None = None,
) -> SiteFetcher:
    return SiteFetcher(
        cache_dir=cache_dir,
        user_agent="helios-test/1.0",
        client=httpx.Client(transport=httpx.MockTransport(handle)),
        resolve=lambda _host: ["93.184.216.34"],
        clock=clock.time if clock else time.time,
        hosts=hosts,
    )


# -- the shared host pacer -------------------------------------------------------


def test_one_host_gets_one_request_at_a_time_an_interval_apart_across_threads() -> None:
    hosts = HostState(min_interval_s=0.05)
    spans: list[tuple[float, float]] = []
    lock = threading.Lock()

    def requests() -> None:
        for _ in range(3):
            hosts.acquire("k.com")
            start = time.monotonic()
            time.sleep(0.01)
            end = time.monotonic()
            hosts.release("k.com")
            with lock:
                spans.append((start, end))

    threads = [threading.Thread(target=requests) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    spans.sort()
    assert len(spans) == 12
    gaps = [later[0] - earlier[1] for earlier, later in zip(spans, spans[1:], strict=False)]
    assert min(gaps) >= 0.05 - 0.002, "each request starts an interval after the last one ended"


def test_different_hosts_are_requested_concurrently() -> None:
    hosts = HostState(min_interval_s=10.0)
    both_in_flight = threading.Barrier(2, timeout=2)
    errors: list[BaseException] = []

    def request(host: str) -> None:
        try:
            for _ in range(2):  # the second request to the same host would wait 10 s
                hosts.acquire(host)
                try:
                    both_in_flight.wait()
                finally:
                    hosts.release(host)
                break
        except BaseException as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [threading.Thread(target=request, args=(host,)) for host in ("a.com", "b.com")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [], "a.com and b.com were in flight at the same time"


def test_a_renderers_pace_waits_for_another_threads_request_to_end() -> None:
    hosts = HostState(min_interval_s=0.05)
    held = threading.Event()
    ended: list[float] = []

    def fetch() -> None:
        hosts.acquire("k.com")
        held.set()
        time.sleep(0.05)
        ended.append(time.monotonic())
        hosts.release("k.com")

    thread = threading.Thread(target=fetch)
    thread.start()
    held.wait(timeout=2)
    hosts.pace("k.com")  # the renderer's hook: a navigation starting now
    paced = time.monotonic()
    thread.join()
    assert paced - ended[0] >= 0.05 - 0.002


def test_two_fetchers_share_robots_and_crawl_delay(tmp_path: Path) -> None:
    clock = FakeClock()
    hosts = HostState(min_interval_s=1.0, monotonic=clock.monotonic, sleep=clock.sleep)
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 5", headers={})
        return httpx.Response(200, text="<p>page</p>", headers={"content-type": _HTML})

    # Separate cache directories: what one fetcher learnt reaches the other only via hosts.
    with (
        _shared_fetcher(tmp_path / "one", hosts, handle, clock=clock) as one,
        _shared_fetcher(tmp_path / "two", hosts, handle, clock=clock) as two,
    ):
        one.fetch("https://k.com/a")
        two.fetch("https://k.com/b")

    assert calls == ["https://k.com/robots.txt", "https://k.com/a", "https://k.com/b"]
    assert clock.sleeps == [5.0, 5.0], "the Crawl-delay one fetcher read paces the other"


def test_a_shared_robots_verdict_older_than_a_verify_floor_is_read_again(tmp_path: Path) -> None:
    clock = FakeClock()
    hosts = HostState(min_interval_s=0.0, monotonic=clock.monotonic, sleep=clock.sleep)
    robots = {"text": "User-agent: *\nDisallow: /menu"}
    calls: list[str] = []
    pages = {"/": "<a href='/menu'>Menu</a>", "/menu": "<title>Menu</title><p>Tacos $5</p>"}

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots["text"], headers={"content-type": _TEXT})
        status = 200 if request.url.path in pages else 404
        return httpx.Response(
            status, text=pages.get(request.url.path, ""), headers={"content-type": _HTML}
        )

    with (
        _shared_fetcher(tmp_path / "one", hosts, handle, clock=clock) as one,
        _shared_fetcher(tmp_path / "two", hosts, handle, clock=clock) as two,
    ):
        assert one.allowed("https://k.com/menu") is False
        read_at = clock.wall
        # Not older than the floor: the shared verdict stands.
        same = two.verify_menu_attempt(
            "https://k.com/", "https://k.com/menu", not_before=datetime.fromtimestamp(read_at, UTC)
        )
        assert calls.count("/robots.txt") == 1
        assert getattr(same, "reason_code", None) == "robots_disallowed"
        robots["text"] = "User-agent: *\nAllow: /"
        clock.wall += 60
        fresh = two.verify_menu_attempt(
            "https://k.com/",
            "https://k.com/menu",
            not_before=datetime.fromtimestamp(clock.wall, UTC),
        )
    assert calls.count("/robots.txt") == 2, "the verify re-read robots.txt under its floor"
    assert getattr(fresh, "menu_url", None) == "https://k.com/menu"


def test_renderers_share_browser_read_robots() -> None:
    hosts = HostState()
    loads: list[str] = []

    def loader(name: str) -> Callable[[str], RobotsAnswer]:
        def load(origin: str) -> RobotsAnswer:
            loads.append(f"{name} {origin}")
            return RobotsAnswer(200, "User-agent: *\nDisallow: /private")

        return load

    first = RobotsCache(loader("first"), "helios-test", hosts)
    second = RobotsCache(loader("second"), "helios-test", hosts)
    assert first.check("https://k.com/menu") == (None, 0.0)
    assert second.known("https://k.com/other")
    assert second.check("https://k.com/private")[0] == "robots_disallowed"
    assert loads == ["first https://k.com"]


def test_render_stats_add_up() -> None:
    one, two = RenderStats(renders=2, rendered=1, seconds=[1.0]), RenderStats(renders=1)
    one.failures["bot_challenge"] += 1
    two.failures["bot_challenge"] += 2
    two.seconds.append(3.0)
    total = RenderStats()
    total.add(one)
    total.add(two)
    assert (total.renders, total.rendered, total.failures["bot_challenge"]) == (3, 1, 3)
    assert sorted(total.seconds) == [1.0, 3.0]


def test_locked_verifier_keeps_the_name_and_verdict() -> None:
    verifier = LockedVerifier(HeuristicVerifier())
    assert verifier.name == "s4-v1"
    assert verifier.is_menu("<title>Menu</title>", "https://k.com/menu", trust_path=True)


# -- host-affinity groups ----------------------------------------------------------


def _venue(
    subject: int, org: int, *websites: str, secondary: tuple[str, ...] = ()
) -> VenueToResolve:
    return VenueToResolve(
        establishment_subject_id=subject,
        organization_subject_id=org,
        organization_is_current=True,
        gers_id=f"g{subject}",
        overture_websites=websites,
        source_url="s3://overture/fixture",
        content_hash="sha256:fixture",
        secondary_websites=tuple(
            SecondaryWebsite(
                "foursquare",
                website,
                "foursquare-os-places",
                f"fsq{subject}",
                "$.website",
                "s3://fsq/fixture",
                "sha256:fsq",
            )
            for website in secondary
        ),
    )


def test_venues_sharing_a_host_a_fallback_host_or_an_organization_form_one_group() -> None:
    venues = [
        _venue(9, 9),  # no website: alone
        _venue(1, 1, "https://www.chain.com/a"),
        _venue(2, 2, "chain.com/b"),  # www. ignored
        _venue(3, 3, "https://x.com/", secondary=("https://y.com/",)),
        _venue(4, 4, "https://y.com/"),  # shares the Foursquare fallback's host
        _venue(5, 3, "https://z.com/"),  # shares an Organization
        _venue(6, 6, "https://order.toasttab.com/online/six"),  # platforms join no group
        _venue(7, 7, "https://order.toasttab.com/online/seven"),
        _venue(8, 8, "https://www.facebook.com/eight", secondary=("https://chain.com/",)),
    ]

    groups = [[v.establishment_subject_id for v in group] for group in host_groups(venues, {})]

    assert groups == [[1, 2, 8], [3, 4, 5], [6], [7], [9]]  # ties: first subject id


# -- the summed report ----------------------------------------------------------------


def test_reports_add_field_by_field() -> None:
    names = [item.name for item in fields(UrlDiscoveryReport)]
    one = UrlDiscoveryReport(**{name: i for i, name in enumerate(names)})
    two = UrlDiscoveryReport(**dict.fromkeys(names, 10))
    total = UrlDiscoveryReport()
    add_report(total, one)
    add_report(total, two)
    assert [getattr(total, name) for name in names] == [i + 10 for i in range(len(names))]


# -- the coordinator -------------------------------------------------------------------


class _FakeSession:
    def __init__(self, log: list[tuple[str, str]]) -> None:
        self._log = log

    def commit(self) -> None:
        self._log.append((threading.current_thread().name, "commit"))

    def rollback(self) -> None:
        self._log.append((threading.current_thread().name, "rollback"))

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _groups(count: int, size: int) -> list[list[VenueToResolve]]:
    return [
        [_venue(g * 100 + i, g, f"https://site{g}.com/") for i in range(size)] for g in range(count)
    ]


def _run(
    groups: list[list[VenueToResolve]], session_log: list[tuple[str, str]], **kwargs: Any
) -> UrlDiscoveryReport:
    return run_workers(
        groups,
        workers=kwargs.pop("workers", 3),
        make_session=lambda: _FakeSession(session_log),  # type: ignore[arg-type,return-value]
        make_resolver=lambda: nullcontext(object()),  # type: ignore[arg-type]
        registry={},
        decided_at=_NOW,
        observed_at=_NOW,
        **kwargs,
    )


def test_workers_take_whole_groups_in_order_and_sum_their_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, int]] = []
    active: dict[int, str] = {}
    lock = threading.Lock()

    def fake(
        _session: object, venue: VenueToResolve, *, report: UrlDiscoveryReport, **_: Any
    ) -> bool:
        org = venue.organization_subject_id
        with lock:
            assert active.setdefault(org, threading.current_thread().name) == (
                threading.current_thread().name
            ), "a group runs in one worker"
            seen.append((threading.current_thread().name, venue.establishment_subject_id))
        time.sleep(0.001)
        report.websites_reused += 1
        return venue.establishment_subject_id % 2 == 0

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    batches: list[int] = []
    sessions: list[tuple[str, str]] = []

    report = _run(_groups(5, 7), sessions, batch_size=10, on_batch=lambda: batches.append(1))

    assert sorted(v for _, v in seen) == sorted(g * 100 + i for g in range(5) for i in range(7))
    for org in range(5):
        order = [v for _, v in seen if v // 100 == org]
        assert order == sorted(order), "subject-id order inside a group"
    assert (report.venues, report.websites_reused) == (35, 35)
    assert len(batches) == 3, "on_batch after every 10 completed venues"
    assert [what for _, what in sessions].count("commit") == 35, "one transaction per venue"
    assert all(name.startswith(WORKER_THREAD_PREFIX) for name, _ in sessions)


def test_limit_caps_worked_venues_across_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    worked: list[int] = []
    lock = threading.Lock()

    def fake(_session: object, venue: VenueToResolve, **_: Any) -> bool:
        time.sleep(0.002)
        needs_work = venue.establishment_subject_id % 2 == 0  # half the venues
        if needs_work:
            with lock:
                worked.append(venue.establishment_subject_id)
        return needs_work

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)

    report = _run(_groups(6, 8), [], workers=4, limit=7)

    assert len(worked) == 7, "exactly the limit, though four workers had venues in flight"
    assert report.venues < 48


def test_stop_hands_out_nothing_more_and_lets_venues_in_flight_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = threading.Event()
    started: list[float] = []
    finished: list[int] = []
    stopped_at: list[float] = []
    lock = threading.Lock()

    def fake(_session: object, venue: VenueToResolve, **_: Any) -> bool:
        with lock:
            started.append(time.monotonic())
            if len(started) == 5:
                stopped_at.append(time.monotonic())
                stop.set()
        time.sleep(0.02)
        with lock:
            finished.append(venue.establishment_subject_id)
        return True

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    sessions: list[tuple[str, str]] = []

    report = _run(_groups(4, 10), sessions, stop=stop)

    assert all(at <= stopped_at[0] + 0.001 for at in started), "no venue starts after the stop"
    assert len(finished) == len(started) == report.venues, "every started venue finished"
    assert [what for _, what in sessions].count("commit") == report.venues
    assert report.venues < 40


class _PgError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def test_a_deadlock_rolls_the_venue_back_and_runs_it_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    def fake(
        _session: object, venue: VenueToResolve, *, report: UrlDiscoveryReport, **_: Any
    ) -> bool:
        attempts.append(venue.establishment_subject_id)
        report.websites_resolved += 1
        if venue.establishment_subject_id == 101 and attempts.count(101) == 1:
            raise DBAPIError("INSERT ...", {}, _PgError("40P01"))
        return True

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    sessions: list[tuple[str, str]] = []

    report = _run(_groups(2, 3), sessions, workers=2)

    assert attempts.count(101) == 2
    assert (report.venues, report.websites_resolved) == (6, 6), "the failed attempt counts nothing"
    assert [what for _, what in sessions].count("rollback") == 1


def test_a_worker_error_stops_the_run_and_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(_session: object, venue: VenueToResolve, **_: Any) -> bool:
        if venue.establishment_subject_id == 2:
            raise DBAPIError("INSERT ...", {}, _PgError("23503"))  # not retried
        time.sleep(0.002)
        return True

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    sessions: list[tuple[str, str]] = []

    with pytest.raises(DBAPIError):
        _run(_groups(8, 5), sessions)

    assert [what for _, what in sessions].count("rollback") == 1
    assert [what for _, what in sessions].count("commit") < 39


def test_a_venue_held_too_long_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(_session: object, venue: VenueToResolve, **_: Any) -> bool:
        time.sleep(0.3 if venue.establishment_subject_id == 0 else 0)
        return True

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    logged: list[str] = []

    _run(_groups(1, 2), [], workers=1, stall_after_s=0.05, log=logged.append)

    assert logged == [f"{WORKER_THREAD_PREFIX}1 has held venue 0 for 0 min"]


# -- the CLI ------------------------------------------------------------------------------


def test_workers_must_be_one_to_the_maximum() -> None:
    assert _workers("4") == 4
    for value in ("0", str(MAX_WORKERS + 1)):
        with pytest.raises(argparse.ArgumentTypeError):
            _workers(value)


def test_sigterm_sets_stop_and_the_old_handler_comes_back() -> None:
    previous = signal.getsignal(signal.SIGTERM)
    stop = threading.Event()
    with stop_on_signals(stop) as received:
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 2
        while not stop.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
    assert stop.is_set()
    assert received == [signal.SIGTERM]
    assert signal.getsignal(signal.SIGTERM) == previous


def test_ignore_cooldown_reaches_every_venue(monkeypatch: pytest.MonkeyPatch) -> None:
    # (ADR-0010 Amendment 7) the one-time re-crawl flag is passed to each venue's resolution
    flags: list[bool] = []
    lock = threading.Lock()

    def fake(_session: object, _venue: VenueToResolve, *, ignore_cooldown: bool, **_: Any) -> bool:
        with lock:
            flags.append(ignore_cooldown)
        return True

    monkeypatch.setattr(url_pipeline, "_resolve_venue", fake)
    _run(_groups(2, 3), [], ignore_cooldown=True)
    assert flags == [True] * 6


def test_ignore_cooldown_needs_a_venue_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["resolve_urls", "--ignore-cooldown"])
    with pytest.raises(SystemExit) as exit_:
        _parse_args()
    assert exit_.value.code == 2  # noqa: PLR2004 - argparse's usage error
    monkeypatch.setattr(sys, "argv", ["resolve_urls", "--ignore-cooldown", "--venues", "v.txt"])
    assert _parse_args().ignore_cooldown is True
