"""CLI: resolve website + menu-URL for discovered venues (ADR-0010).

Run after Overture seeding, on the Orange Pi against the staging database::

    python -m apps.discovery.resolve_urls --config config/sources.yaml

Idempotent and re-runnable: a venue whose website and menu-URL records are
current and unchanged is skipped without writing or crawling, and commits land
every 100 venues, so a re-run after an interruption skips the committed work.
Failed/skipped sites are recorded in Bronze and retried after 20 days. ``--limit`` counts only venues that
need work. Records a human put in ``needs_review`` are never re-assigned. A
saved menu URL is re-verified when the page verifier changes or 90 days after
its last pass, and withdrawn to ``needs_review`` if it no longer verifies
(ADR-0015); the report counts ``menu_urls_reverified``, ``menu_urls_withdrawn``,
``menu_urls_reverify_deferred`` and ``platform_ambiguous``. A site with no verified
menu page that links a menu-named PDF is recorded as ``failed/menu_pdf_only`` and
counted (``menu_pdf_only``, ADR-0013 Amendments 3-4). The page verifier
is the ADR-0013 page classifier (``classifier-v2``): it needs the ``menu`` extra
(the worker image) and model files matching ``config/models.yaml`` under
``--model-root`` (``python -m apps.menu_pipeline.models download potion-base-8M``). Crawls
live restaurant sites (robots + rate limited), so it makes network calls and is
not exercised in CI.

``--render`` renders platform pages the static fetch can't verify and
JavaScript-only own-site pages with headed Chromium (ADR-0013 §4, session S6f);
it needs the worker image and a display, so run it under ``xvfb-run -a``. It
stays off for Pi runs until the Pi measurement is recorded (ADR-0013 §4).

Every verified page also passes the place check ``place-v4``: not a store catalog
(ADR-0015 Amendment 4), not another metro's or state's page (Amendments 2 and 6),
not a page that names none of the venues sharing its website (Amendment 6),
and for an own-site page, not a URL naming another location of the metro (ADR-0025 D2′). Its area is read at the
start of the run from the Overture records and the stored menu-page bundles under
``--base-dir`` (the deploy directory). A re-checked URL it rejects is withdrawn
like one that fails the verifier (``menu_urls_wrong_place``,
``menu_urls_other_location``, ``menu_urls_unrelated_site``).

Websites are tried in order (ADR-0032 Amendment 1): the registry's or Overture's, then
the Foursquare and OSM records assigned to the venue (``python -m apps.discovery.leads
match-catalog`` then ``assign-catalog``). The next is tried only when the current one is a
wrong link (``dns_unresolved``, ``redirect_refused``, ``social_link``, a homepage
``http_404``, ``robots_unavailable``), or found no menu and the next is a branch page
on its host (``website_fallbacks``). ``--venues FILE`` limits a run to the listed venues
(one Establishment id or GERS id per line), e.g. a measured slice. ``--ignore-cooldown``
(only with ``--venues``; ADR-0010 Amendment 7) crawls the listed venues' websites whatever
the age of their last failure, e.g. once after a rule change; dead domains stay skipped.

A website whose homepage redirects to another host has moved (ADR-0010 Amendment 5): the
new host is crawled as the website for the attempt, and a page found there is kept only
when it, or the new homepage, shows the venue's street address or name (or the new host is
a sibling subdomain, ADR-0033 Q4), then passes ``place-v4``. Each such page is written to
stderr as one ``moved_page {...}`` JSON line, kept or dropped; the report counts
``moved_pages_kept_*`` and ``moved_pages_dropped``.

``--workers N`` (ADR-0034; the Pi uses 4) works N venues at once in threads of this
process (:mod:`apps.discovery.url_workers`), still at most one request per interval per
host whichever worker sends it. The run holds the lifecycle-writer lock throughout and
commits each venue on its own. SIGTERM or SIGINT then stops handing out venues, lets the
ones in flight finish, prints the report and exits ``128 + signal``. ``N = 1`` (the
default) is the sequential run, committing every 100 venues.

``--signed-identity`` (ADR-0035 Stage 1, off by default) adds a Web Bot Auth signature to
every static request (robots.txt, pages, each redirect hop), signed with the key in
``WEB_BOT_AUTH_KEY_FILE``. The User-Agent, robots.txt, pacing, the size cap and "never solve
a challenge" are unchanged, and renders stay unsigned. Not before Cloudflare registers the
key (ADR-0035 Stage 2).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from apps.discovery.place_check import load_place_area
from apps.discovery.registry import load_registry
from apps.discovery.url_pipeline import (
    MOVED_LOG,
    UrlDiscoveryReport,
    resolve_urls,
    robots_unavailable_hosts,
)
from apps.discovery.url_workers import LockedVerifier, resolve_urls_parallel
from apps.discovery.web_client import HostState, SiteFetcher, retry_after_dir
from apps.menu_pipeline.classifier import load_verifier
from apps.menu_pipeline.models import DEFAULT_ROOT
from apps.menu_pipeline.render import BrowserRenderer, RenderStats
from packages.helios_core.db.session import get_engine, get_sessionmaker
from packages.helios_core.identity.models import CurrentResolution
from packages.helios_core.provenance.models import Source, SourceRecord
from packages.helios_core.web_bot_auth import KeyFileError, WebBotAuthSigner, signer_from_settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FrameType

    from sqlalchemy.orm import Session

    from apps.discovery.registry import RegistryEntry
    from apps.discovery.web_client import PageVerifier

_USER_AGENT = "helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)"
_DEFAULT_CONFIG = Path("config/sources.yaml")
# A connection each, plus the run lock's, within the engine's default pool (5 + 10 overflow).
MAX_WORKERS = 8


def _workers(value: str) -> int:
    workers = int(value)
    if not 1 <= workers <= MAX_WORKERS:
        raise argparse.ArgumentTypeError(f"--workers must be 1 to {MAX_WORKERS}")
    return workers


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m apps.discovery.resolve_urls", description=__doc__
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=f"registry file (default {_DEFAULT_CONFIG}; an explicit path must exist)",
    )
    parser.add_argument("--cache-dir", type=Path, default=Path("var/site-cache"))
    parser.add_argument(
        "--min-interval", type=float, default=1.0, help="seconds between requests per host"
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="max venues that need work (a write or crawl)"
    )
    parser.add_argument(
        "--model-root", type=Path, default=DEFAULT_ROOT, help="verified model files (ADR-0013)"
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path(),
        help="deploy directory that bundle paths (var/replay/...) are relative to",
    )
    parser.add_argument(
        "--render",
        action="store_true",
        help="render pages that need JavaScript with headed Chromium (run under xvfb-run -a)",
    )
    parser.add_argument(
        "--venues",
        type=Path,
        default=None,
        help="only these venues: a file of Establishment ids or GERS ids, one per line",
    )
    parser.add_argument(
        "--ignore-cooldown",
        action="store_true",
        help="with --venues: crawl the listed venues whatever their last failure's age",
    )
    parser.add_argument(
        "--follow-menu-hubs",
        action="store_true",
        help="try menu links on rejected candidates within the existing fetch cap",
    )
    parser.add_argument(
        "--workers",
        type=_workers,
        default=1,
        help="venues worked at once (ADR-0034; 1 = the sequential run, the Pi uses 4)",
    )
    add_signed_identity_flag(parser)
    args = parser.parse_args()
    if args.ignore_cooldown and args.venues is None:
        parser.error("--ignore-cooldown needs --venues (ADR-0010 Amendment 7)")
    return args


def add_signed_identity_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--signed-identity",
        action="store_true",
        help="sign every static request with Web Bot Auth (ADR-0035; key in WEB_BOT_AUTH_KEY_FILE)",
    )


def signed_identity_signer(enabled: bool) -> WebBotAuthSigner | None:  # noqa: FBT001
    """The ``--signed-identity`` signer, or ``None`` when the flag is off; exits on a bad key."""
    if not enabled:
        return None
    try:
        signer = signer_from_settings()
    except KeyFileError as error:
        raise SystemExit(f"--signed-identity: {error}") from error
    if signer is None:
        raise SystemExit(
            "--signed-identity needs WEB_BOT_AUTH_KEY_FILE, the Ed25519 key's path "
            "(mounted read-only on the Pi by infra/docker-compose.pi.yml)"
        )
    return signer


def parse_venue_list(text: str) -> tuple[frozenset[int], frozenset[str]]:
    """Establishment ids (digits) and GERS ids from a list; blanks and ``#`` comments skip."""
    ids: set[int] = set()
    gers: set[str] = set()
    for line in text.splitlines():
        value = line.split("#", 1)[0].strip()
        if value.isdigit():
            ids.add(int(value))
        elif value:
            gers.add(value)
    return frozenset(ids), frozenset(gers)


def venue_ids_from_list(session: Session, text: str) -> frozenset[int]:
    """The listed venues as Establishment ids; a GERS id names the venue it resolves to."""
    ids, gers = parse_venue_list(text)
    found = dict(
        session.execute(
            select(SourceRecord.external_key, CurrentResolution.subject_id)
            .join(Source, Source.id == SourceRecord.source_id)
            .join(CurrentResolution, CurrentResolution.source_record_id == SourceRecord.id)
            .where(
                Source.namespace == "overture",
                SourceRecord.external_key.in_(gers),
                CurrentResolution.state == "resolved",
            )
        )
        .tuples()
        .all()
    )
    if missing := sorted(gers - found.keys()):
        raise SystemExit(f"GERS ids not resolved to a venue: {', '.join(missing)}")
    return ids | frozenset(subject for subject in found.values() if subject is not None)


def batch_done() -> None:
    """The parallel run's ``on_batch``: every 100 venues, all already committed.

    A no-op hook, so a wrapper (e.g. a scan's progress log) can wrap it.
    """


@contextmanager
def stop_on_signals(stop: threading.Event) -> Iterator[list[int]]:
    """SIGTERM/SIGINT set ``stop`` (the run drains); a second one ends the process at once
    (its connections drop, so the venues in flight roll back).

    Yields the signals received; the previous handlers come back on exit.
    """
    received: list[int] = []

    def handle(signum: int, _frame: FrameType | None) -> None:
        if received:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
            return
        received.append(signum)
        stop.set()
        sys.stderr.write(
            f"{signal.Signals(signum).name}: no new venues; the ones in flight finish\n"
        )

    previous = {sig: signal.signal(sig, handle) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield received
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _print_report(report: UrlDiscoveryReport, renders: RenderStats | None) -> None:
    print(  # noqa: T201 - CLI output
        "url resolution complete: "
        + " ".join(f"{name}={value}" for name, value in asdict(report).items())
    )
    if renders is not None:
        print("renders: " + json.dumps(renders.summary()))  # noqa: T201 - CLI output


def _main_parallel(
    args: argparse.Namespace,
    *,
    registry: dict[str, RegistryEntry],
    page_check: PageVerifier,
    now: datetime,
) -> None:
    """``--workers N > 1`` (ADR-0034): one shared host state, a resolver per worker."""
    hosts = HostState(
        min_interval_s=args.min_interval, retry_after_dir=retry_after_dir(args.cache_dir)
    )
    signer = signed_identity_signer(args.signed_identity)
    verifier = LockedVerifier(page_check)
    renderers: list[BrowserRenderer] = []
    unavailable: dict[str, datetime] = {}  # (ADR-0010 Amendment 4) filled from Bronze below

    @contextmanager
    def worker_resolver() -> Iterator[SiteFetcher]:
        # Called in the worker's thread: its browser starts and closes there.
        renderer = BrowserRenderer(user_agent=_USER_AGENT, hosts=hosts) if args.render else None
        if renderer is not None:
            renderers.append(renderer)
        with (
            renderer or nullcontext(),
            SiteFetcher(
                cache_dir=args.cache_dir,
                user_agent=_USER_AGENT,
                page_check=verifier,
                renderer=renderer,
                follow_menu_hubs=args.follow_menu_hubs,
                robots_unavailable_since=unavailable.get,
                hosts=hosts,
                signer=signer,
            ) as fetcher,
        ):
            yield fetcher

    with get_sessionmaker()() as session:
        unavailable.update(robots_unavailable_hosts(session))
        place_area = load_place_area(session, base_dir=args.base_dir)
        venue_ids = (
            venue_ids_from_list(session, args.venues.read_text(encoding="utf-8"))
            if args.venues is not None
            else None
        )
    stop = threading.Event()
    with stop_on_signals(stop) as received:
        report = resolve_urls_parallel(
            engine=get_engine(),
            workers=args.workers,
            make_resolver=worker_resolver,
            registry=registry,
            decided_at=now,
            observed_at=now,
            limit=args.limit,
            on_batch=batch_done,
            place_area=place_area,
            venue_ids=venue_ids,
            stop=stop,
            ignore_cooldown=args.ignore_cooldown,
        )
    renders = None
    if args.render:
        renders = RenderStats()
        for renderer in renderers:
            renders.add(renderer.stats)
    _print_report(report, renders)
    if received:
        raise SystemExit(128 + received[0])


def _log_moved_pages() -> None:
    """Write each moved website's page line to stderr (ADR-0010 Amendment 5)."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("moved_page %(message)s"))
    MOVED_LOG.addHandler(handler)
    MOVED_LOG.setLevel(logging.INFO)
    MOVED_LOG.propagate = False


def main() -> None:
    args = _parse_args()
    _log_moved_pages()
    registry = load_registry(args.config or _DEFAULT_CONFIG, missing_ok=args.config is None)
    try:
        page_check = load_verifier(model_root=args.model_root)
    except ModuleNotFoundError as error:
        raise SystemExit(
            f"the page classifier needs the `menu` extra (worker image): {error}"
        ) from error
    now = datetime.now(UTC)
    if args.workers > 1:
        _main_parallel(args, registry=registry, page_check=page_check, now=now)
        return
    signer = signed_identity_signer(args.signed_identity)
    # One host state for the fetcher and the renderer: pacing, robots.txt and refusals.
    hosts = HostState(
        min_interval_s=args.min_interval, retry_after_dir=retry_after_dir(args.cache_dir)
    )
    renderer = BrowserRenderer(user_agent=_USER_AGENT, hosts=hosts) if args.render else None
    unavailable: dict[str, datetime] = {}  # (ADR-0010 Amendment 4) filled from Bronze below

    with (
        renderer or nullcontext(),
        SiteFetcher(
            cache_dir=args.cache_dir,
            user_agent=_USER_AGENT,
            page_check=page_check,
            renderer=renderer,
            follow_menu_hubs=args.follow_menu_hubs,
            robots_unavailable_since=unavailable.get,
            hosts=hosts,
            signer=signer,
        ) as fetcher,
        get_sessionmaker()() as session,
    ):
        unavailable.update(robots_unavailable_hosts(session))
        place_area = load_place_area(session, base_dir=args.base_dir)
        venue_ids = (
            venue_ids_from_list(session, args.venues.read_text(encoding="utf-8"))
            if args.venues is not None
            else None
        )
        report = resolve_urls(
            session,
            resolver=fetcher,
            registry=registry,
            decided_at=now,
            observed_at=now,
            limit=args.limit,
            on_batch=session.commit,  # commit every 100 venues (D3.3)
            place_area=place_area,
            venue_ids=venue_ids,
            ignore_cooldown=args.ignore_cooldown,
        )
        session.commit()

    _print_report(report, renderer.stats if renderer is not None else None)


if __name__ == "__main__":
    main()
