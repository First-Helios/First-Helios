"""Host-parallel website + menu-URL resolution (ADR-0034).

``python -m apps.discovery.resolve_urls --workers N`` (N > 1) runs
:func:`apps.discovery.url_pipeline._resolve_venue`, unchanged, in N threads of one
process:

- **One run, one lock.** The coordinator holds the lifecycle-writer lock
  ``(48454, 13)`` at session level for the whole run, on a connection of its own,
  and releases it at the end or on any exit. Workers never take it: nothing a
  worker runs calls :func:`apps.discovery.lifecycle.lock_lifecycle` (the
  sequential driver :func:`~apps.discovery.url_pipeline.resolve_urls` does; the
  workers bypass it). The strict DB test fails if a worker thread sends lock 13.
- **Host-affinity groups.** Venues that share a website host (``www.`` ignored,
  every candidate website, the Foursquare/OSM fallbacks included) or an
  Organization form one group (union-find). A group is worked by one worker, in
  subject-id order; groups are handed out largest first. A website on an ordering
  platform or a social site joins no group (one platform would chain much of the
  catalog into one group); the shared host pacer covers those hosts.
- **Per worker:** its own resolver (a ``SiteFetcher`` and ``BrowserRenderer``
  built in the worker's thread, sharing one
  :class:`~apps.discovery.web_client.HostState`) and its own database session.
- **One transaction per venue** (owner answer Q2), committed when the venue is
  done. A deadlock (``40P01``), unique violation (``23505``) or Identity
  :class:`~packages.helios_core.identity.contracts.ResolutionConflictError` rolls
  the venue back and runs it once more; its counts only land when it commits.
- **One report:** the workers' counts are summed. ``limit`` caps worked venues
  across workers; ``on_batch`` runs in the coordinator's thread after every
  ``batch_size`` completed venues (a progress hook: workers have committed already).
- **Stop:** once ``stop`` is set (the CLI sets it on SIGTERM/SIGINT), no venue
  starts; the venues in flight finish and commit, then the run returns. Resume is a
  plain re-run (the 20-day and 90-day windows skip finished work).
"""

from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import fields
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

import apps.discovery.url_pipeline as url_pipeline
from apps.discovery.menu_url import platform_signal
from apps.discovery.url_pipeline import UrlDiscoveryReport, VenueToResolve
from packages.helios_core.identity.contracts import ResolutionConflictError

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator
    from contextlib import AbstractContextManager
    from datetime import datetime

    from sqlalchemy.engine import Engine

    from apps.discovery.place_check import PlaceArea
    from apps.discovery.registry import RegistryEntry
    from apps.discovery.url_pipeline import MenuUrlResolver
    from apps.discovery.web_client import PageVerifier

# The coordinator logs a worker that has held one venue this long (ADR-0034 Consequences).
STALL_AFTER_S = 15 * 60
_RETRY_SQLSTATES = frozenset({"40P01", "23505"})  # deadlock, unique violation
WORKER_THREAD_PREFIX = "discovery-worker-"


def _log(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


class LockedVerifier:
    """One page verifier the workers share, one page at a time.

    The classifier's embedding model is not documented as thread-safe, and a page
    check takes milliseconds next to seconds of network wait.
    """

    def __init__(self, verifier: PageVerifier) -> None:
        self._verifier = verifier
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._verifier.name

    def is_menu(self, html: str, url: str, *, trust_path: bool) -> bool:
        with self._lock:
            return self._verifier.is_menu(html, url, trust_path=trust_path)


def add_report(total: UrlDiscoveryReport, part: UrlDiscoveryReport) -> None:
    """Add ``part``'s counts to ``total`` (every report field is a counter)."""
    for item in fields(UrlDiscoveryReport):
        setattr(total, item.name, getattr(total, item.name) + getattr(part, item.name))


def _site_key(website: str) -> str | None:
    """The host a website groups by, or ``None`` for a platform or social site."""
    if platform_signal(website):
        return None
    # The pipeline's own host rule: lower case, a leading "www." dropped.
    return url_pipeline._host_of(website) or None  # noqa: SLF001


def host_groups(
    venues: Iterable[VenueToResolve], registry: dict[str, RegistryEntry]
) -> list[list[VenueToResolve]]:
    """Venues joined by a shared website host or Organization, largest group first.

    Each group is in subject-id order; groups of one size keep their first venue's order.
    """
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    listed = sorted(venues, key=lambda v: v.establishment_subject_id)
    for venue in listed:
        anchor = find(f"org:{venue.organization_subject_id}")
        candidates = url_pipeline._website_candidates(venue, registry)  # noqa: SLF001
        for candidate in candidates:
            if (key := _site_key(candidate.website)) is not None:
                parent[find(f"host:{key}")] = anchor
                anchor = find(anchor)
    grouped: dict[str, list[VenueToResolve]] = {}
    for venue in listed:
        grouped.setdefault(find(f"org:{venue.organization_subject_id}"), []).append(venue)
    return sorted(grouped.values(), key=lambda g: (-len(g), g[0].establishment_subject_id))


def _retryable(error: BaseException) -> bool:
    if isinstance(error, ResolutionConflictError):
        return True
    return isinstance(error, DBAPIError) and (
        getattr(error.orig, "sqlstate", None) in _RETRY_SQLSTATES
    )


def _resolve_one(
    session: Session,
    venue: VenueToResolve,
    *,
    resolver: MenuUrlResolver,
    registry: dict[str, RegistryEntry],
    decided_at: datetime,
    observed_at: datetime,
    place_area: PlaceArea | None,
    ignore_cooldown: bool = False,
) -> tuple[bool, UrlDiscoveryReport]:
    """One venue in its own transaction; one retry after a deadlock-class error."""
    for attempt in (1, 2):
        scratch = UrlDiscoveryReport(venues=1)
        try:
            # Looked up on the module at call time, so a wrapper of _resolve_venue applies.
            worked = url_pipeline._resolve_venue(  # noqa: SLF001
                session,
                venue,
                resolver=resolver,
                registry=registry,
                decided_at=decided_at,
                observed_at=observed_at,
                report=scratch,
                place_area=place_area,
                ignore_cooldown=ignore_cooldown,
            )
            session.commit()
        except Exception as error:
            session.rollback()
            if attempt == 2 or not _retryable(error):  # noqa: PLR2004
                raise
            _log(f"venue {venue.establishment_subject_id}: {type(error).__name__}, retrying once")
            continue
        except BaseException:
            session.rollback()
            raise
        return bool(worked), scratch
    raise AssertionError("unreachable")  # pragma: no cover


class _Run:
    """The coordinator's shared state: groups to hand out, counts, errors, stop."""

    def __init__(
        self,
        groups: list[list[VenueToResolve]],
        *,
        workers: int,
        limit: int | None,
        stop: threading.Event,
    ) -> None:
        self.cond = threading.Condition()
        self.groups = groups
        self.next_group = 0
        self.limit = limit
        self.stop = stop
        self.completed = 0
        self.worked = 0
        self.in_flight = 0
        self.live = workers
        self.errors: list[BaseException] = []
        self.holding: dict[int, tuple[int, float]] = {}  # worker -> (venue, since)
        self.reports = [UrlDiscoveryReport() for _ in range(workers)]

    def _closed(self) -> bool:
        return (
            self.stop.is_set()
            or bool(self.errors)
            or (self.limit is not None and self.worked >= self.limit)
        )

    def take_group(self) -> list[VenueToResolve] | None:
        with self.cond:
            if self._closed() or self.next_group >= len(self.groups):
                return None
            self.next_group += 1
            return self.groups[self.next_group - 1]

    def start_venue(self, worker: int, venue: VenueToResolve) -> bool:
        """Claim a venue slot; False once the run stops or ``limit`` is reached."""
        with self.cond:
            while True:
                if self._closed():
                    return False
                if self.limit is None or self.worked + self.in_flight < self.limit:
                    break
                self.cond.wait()  # in-flight venues may not count as worked
            self.in_flight += 1
            self.holding[worker] = (venue.establishment_subject_id, time.monotonic())
            return True

    def finish_venue(self, worker: int, part: UrlDiscoveryReport | None, *, worked: bool) -> None:
        with self.cond:
            self.in_flight -= 1
            self.holding.pop(worker, None)
            if part is not None:
                add_report(self.reports[worker], part)
                self.completed += 1
                self.worked += int(worked)
            self.cond.notify_all()

    def fail(self, error: BaseException) -> None:
        with self.cond:
            self.errors.append(error)
            self.cond.notify_all()

    def worker_done(self) -> None:
        with self.cond:
            self.live -= 1
            self.cond.notify_all()


def run_workers(  # noqa: PLR0913 - the sequential driver's arguments plus the workers'
    groups: list[list[VenueToResolve]],
    *,
    workers: int,
    make_session: Callable[[], Session],
    make_resolver: Callable[[], AbstractContextManager[MenuUrlResolver]],
    registry: dict[str, RegistryEntry],
    decided_at: datetime,
    observed_at: datetime,
    place_area: PlaceArea | None = None,
    limit: int | None = None,
    batch_size: int = 100,
    on_batch: Callable[[], None] | None = None,
    stop: threading.Event | None = None,
    stall_after_s: float = STALL_AFTER_S,
    log: Callable[[str], None] = _log,
    ignore_cooldown: bool = False,
) -> UrlDiscoveryReport:
    """Work ``groups`` in ``workers`` threads and return the summed report.

    ``make_resolver`` and ``make_session`` are called in each worker's own thread
    (Playwright's sync objects belong to the thread that starts them). The first
    error a worker raises stops the run; the others drain and it is raised here.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")
    run = _Run(groups, workers=workers, limit=limit, stop=stop or threading.Event())

    def work(index: int) -> None:
        try:
            with make_resolver() as resolver, make_session() as session:
                while (group := run.take_group()) is not None:
                    for venue in group:
                        if not run.start_venue(index, venue):
                            return
                        part, worked = None, False
                        try:
                            worked, part = _resolve_one(
                                session,
                                venue,
                                resolver=resolver,
                                registry=registry,
                                decided_at=decided_at,
                                observed_at=observed_at,
                                place_area=place_area,
                                ignore_cooldown=ignore_cooldown,
                            )
                        finally:
                            run.finish_venue(index, part, worked=worked)
        except BaseException as error:  # noqa: BLE001 - re-raised by the coordinator
            run.fail(error)
        finally:
            run.worker_done()

    threads = [
        threading.Thread(target=work, args=(i,), name=f"{WORKER_THREAD_PREFIX}{i + 1}", daemon=True)
        for i in range(workers)
    ]
    for thread in threads:
        thread.start()
    batches = 0
    warned: set[tuple[int, int]] = set()
    try:
        while True:
            with run.cond:
                if run.live == 0:
                    completed = run.completed
                    break
                run.cond.wait(timeout=min(5.0, stall_after_s))
                completed = run.completed
                holding = dict(run.holding)
            if on_batch is not None:
                while batches < completed // batch_size:
                    batches += 1
                    on_batch()
            now = time.monotonic()
            for worker, (venue_id, since) in holding.items():
                if now - since >= stall_after_s and (worker, venue_id) not in warned:
                    warned.add((worker, venue_id))
                    log(
                        f"{WORKER_THREAD_PREFIX}{worker + 1} has held venue {venue_id} "
                        f"for {int((now - since) // 60)} min"
                    )
    except BaseException:
        run.stop.set()  # e.g. KeyboardInterrupt: stop handing out, let in-flight venues end
        for thread in threads:
            thread.join()
        raise
    for thread in threads:
        thread.join()
    if on_batch is not None:
        while batches < completed // batch_size:
            batches += 1
            on_batch()
    if run.errors:
        raise run.errors[0]
    total = UrlDiscoveryReport()
    for report in run.reports:
        add_report(total, report)
    return total


@contextmanager
def run_lock(engine: Engine) -> Iterator[None]:
    """Hold the lifecycle-writer lock at session level on a dedicated connection.

    Waits like the sequential driver's batches do. The connection stays checked out
    until the lock is released; if releasing fails it is discarded, never pooled.
    """
    connection = engine.connect()
    try:
        connection.execute(text("SELECT pg_advisory_lock(48454, 13)"))
        connection.commit()
        try:
            yield
        finally:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(48454, 13)"))
                connection.commit()
            except BaseException:
                connection.invalidate()
                raise
    finally:
        connection.close()


def resolve_urls_parallel(  # noqa: PLR0913 - mirrors resolve_urls plus the workers'
    *,
    engine: Engine,
    workers: int,
    make_resolver: Callable[[], AbstractContextManager[MenuUrlResolver]],
    registry: dict[str, RegistryEntry],
    decided_at: datetime,
    observed_at: datetime,
    limit: int | None = None,
    batch_size: int = 100,
    on_batch: Callable[[], None] | None = None,
    place_area: PlaceArea | None = None,
    venue_ids: Collection[int] | None = None,
    stop: threading.Event | None = None,
    log: Callable[[str], None] = _log,
    ignore_cooldown: bool = False,
) -> UrlDiscoveryReport:
    """:func:`~apps.discovery.url_pipeline.resolve_urls` in ``workers`` threads (ADR-0034).

    Takes the run lock, loads the venues (as the sequential driver iterates them,
    ``venue_ids`` applied), groups them by host and works them; each venue commits
    on its own.
    """
    with run_lock(engine):
        with Session(engine) as session:
            venues = [
                venue
                for venue in url_pipeline.iter_venues_to_resolve(session, page_size=batch_size)
                if venue_ids is None or venue.establishment_subject_id in venue_ids
            ]
        groups = host_groups(venues, registry)
        log(
            f"parallel discovery: {workers} workers, {len(venues)} venues in "
            f"{len(groups)} host groups (largest {len(groups[0]) if groups else 0})"
        )
        return run_workers(
            groups,
            workers=workers,
            make_session=lambda: Session(engine, autoflush=False),
            make_resolver=make_resolver,
            registry=registry,
            decided_at=decided_at,
            observed_at=observed_at,
            place_area=place_area,
            limit=limit,
            batch_size=batch_size,
            on_batch=on_batch,
            stop=stop,
            log=log,
            ignore_cooldown=ignore_cooldown,
        )
