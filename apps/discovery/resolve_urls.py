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

Every verified page also passes the place check ``place-v3``: not a store catalog
(ADR-0015 Amendment 4), not another metro's page (``place-v1``, ADR-0015 Amendment 2),
and for an own-site page, not a URL naming another location of the metro (ADR-0025 D2′). Its area is read at the
start of the run from the Overture records and the stored menu-page bundles under
``--base-dir`` (the deploy directory). A re-checked URL it rejects is withdrawn
like one that fails the verifier (``menu_urls_wrong_place``,
``menu_urls_other_location``).

Websites are tried in order (ADR-0032 Amendment 1): the registry's or Overture's, then
the Foursquare and OSM records assigned to the venue (``python -m apps.discovery.leads
match-catalog`` then ``assign-catalog``). The next is tried only when the current one is a
wrong link (``dns_unresolved``, ``redirect_refused``, ``social_link``, a homepage
``http_404``, ``robots_unavailable``), or found no menu and the next is a branch page
on its host (``website_fallbacks``). ``--venues FILE`` limits a run to the listed venues
(one Establishment id or GERS id per line), e.g. a measured slice.
"""

from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from apps.discovery.place_check import load_place_area
from apps.discovery.registry import load_registry
from apps.discovery.url_pipeline import resolve_urls, robots_unavailable_hosts
from apps.discovery.web_client import SiteFetcher
from apps.menu_pipeline.classifier import load_verifier
from apps.menu_pipeline.models import DEFAULT_ROOT
from apps.menu_pipeline.render import BrowserRenderer
from packages.helios_core.db.session import get_sessionmaker
from packages.helios_core.identity.models import CurrentResolution
from packages.helios_core.provenance.models import Source, SourceRecord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_USER_AGENT = "helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)"
_DEFAULT_CONFIG = Path("config/sources.yaml")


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
        "--follow-menu-hubs",
        action="store_true",
        help="try menu links on rejected candidates within the existing fetch cap",
    )
    return parser.parse_args()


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


def main() -> None:
    args = _parse_args()
    registry = load_registry(args.config or _DEFAULT_CONFIG, missing_ok=args.config is None)
    try:
        page_check = load_verifier(model_root=args.model_root)
    except ModuleNotFoundError as error:
        raise SystemExit(
            f"the page classifier needs the `menu` extra (worker image): {error}"
        ) from error
    now = datetime.now(UTC)
    renderer = BrowserRenderer(user_agent=_USER_AGENT) if args.render else None
    unavailable: dict[str, datetime] = {}  # (ADR-0010 Amendment 4) filled from Bronze below

    with (
        renderer or nullcontext(),
        SiteFetcher(
            cache_dir=args.cache_dir,
            user_agent=_USER_AGENT,
            min_interval_s=args.min_interval,
            page_check=page_check,
            renderer=renderer,
            follow_menu_hubs=args.follow_menu_hubs,
            robots_unavailable_since=unavailable.get,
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
        )
        session.commit()

    print(  # noqa: T201 - CLI output
        "url resolution complete: "
        + " ".join(f"{name}={value}" for name, value in asdict(report).items())
    )
    if renderer is not None:
        print("renders: " + json.dumps(renderer.stats.summary()))  # noqa: T201 - CLI output


if __name__ == "__main__":
    main()
