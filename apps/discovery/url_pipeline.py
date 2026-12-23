"""Resolve website + menu-URL for discovered venues, Bronze-first (ADR-0010).

For each current Establishment seeded from Overture (once, from its most
recently observed Overture record):

1. **Website** — take Overture's published website (or a registry override for
   that host), persist it as a Bronze ``website`` observation, and assign it to
   the venue's **Organization** Subject. ``identity_match_url`` stays ``None``: a
   website is an attribute here, never an Establishment match key, so two
   locations of one chain never collapse (ADR-0009 hazard, ADR-0010 §4).
2. **Menu-URL** — a registry ``menu_url`` always wins; otherwise crawl the site
   (robots-aware, rate-limited, cached) for a menu page, then persist + assign
   it the same way. The site's own menu pages, up to :data:`MAX_MENU_PAGES`, are
   keyed ``<gers>`` (the first, sticky while it verifies) and ``<gers>|<path>``
   (ADR-0022); each verified ordering-platform page linked from the homepage
   gets its own ``<gers>|<platform host>`` record, even when an own-site menu
   verifies (ADR-0011 §7, S6b). A saved menu-URL is reused until the registry or the
   website changes, or until it is due for re-verification (ADR-0015): saved
   by an older page verifier, or last verified more than
   :data:`REVERIFY_WINDOW` ago. A re-check that passes appends a Version; one
   that the page itself fails (see :data:`WITHDRAW_REASONS`) triggers
   re-discovery, and if nothing verifies the record is withdrawn to
   ``needs_review`` with a rejected observation as Evidence. Such a
   rule-withdrawn record is retried on the same schedule and re-assigned when a
   URL verifies again; a failure that says nothing about the page (network,
   5xx, robots) keeps the URL and retries next run.

Records are per venue (keyed by GERS id), not per chain (ADR-0010 Amendment 2).
An unchanged website/menu-URL is not re-persisted, a record a human put in
``needs_review`` is never re-assigned, and a venue whose Organization is no
longer current is counted and skipped. A chain homepage's platform links count
as ``platform_ambiguous`` unless exactly one shows the venue's address. A site
where no menu page verifies but a fetched page links a menu-named PDF has that PDF
read (ADR-0029 D2): a PDF the page check accepts is the menu URL; otherwise the site
is recorded as ``failed/menu_pdf_only`` (ADR-0013 Amendments 3-4), or as
``failed/not_pdf``, ``pdf_unreadable`` or ``pdf_no_text`` when it was fetched but not read.

Every write reuses the published Identity/Bronze commands (ADR-0011).
The menu-URL resolver is injected as a Protocol, so tests supply a fake and CI
makes no network calls.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from apps.discovery.menu_url import (
    address_on_page,
    name_on_page,
    ordering_platform_host,
    platform_signal,
    same_domain,
    same_resource,
)
from apps.discovery.models import DiscoveryLifecycleState
from apps.discovery.place_check import (
    PLACE_CHECK,
    PlaceArea,
    PlaceFailure,
    VenuePlace,
    place_failure,
    venue_place,
)
from apps.discovery.web_client import (
    CaptureFailure,
    MenuPdfLinked,
    MenuUrlDiscovery,
    PlatformAmbiguous,
    site_host,
)
from packages.helios_core.identity.commands import (
    DecisionMetadata,
    assign_source_record,
    remap_source_record,
    resolve_source_record_observation,
    unassign_source_record,
)
from packages.helios_core.identity.models import (
    CurrentResolution,
    Establishment,
    ResolutionEvent,
    SubjectCurrentness,
)
from packages.helios_core.provenance.contracts import (
    BronzeObservation,
    PersistedBronzeObservation,
    canonicalize_http_url,
    latest_capture_at,
    persist_source_record_observation,
    record_capture_attempt,
)
from packages.helios_core.provenance.models import (
    Capture,
    Source,
    SourceEndpoint,
    SourceRecord,
    SourceRecordVersion,
)
from packages.helios_parsing.segment import segment

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator

    from sqlalchemy.orm import Session

    from apps.discovery.registry import RegistryEntry

WEBSITE_NAMESPACE = "website-resolution"
MENU_URL_NAMESPACE = "menu-url-discovery"
# (ADR-0010 Amendment 4) the menu-URL payload note of a page read under the 30-day rule
ROBOTS_UNAVAILABLE_KEY = "robots_unavailable_since"
RECRAWL_WINDOW = timedelta(days=20)
# A saved menu URL is re-verified once its last passing check is this old (ADR-0015).
REVERIFY_WINDOW = timedelta(days=90)
# Re-verification failures that are a verdict on the page itself: it answered
# and isn't a menu (or is gone). Any other failure keeps the URL and retries.
WITHDRAW_REASONS = frozenset(
    {
        "no_menu_found",
        "not_html",
        "http_404",
        "http_410",
        "platform_root",
        "social_link",
        "wrong_place",  # (ADR-0015 Amendment 2) another place's menu
        "other_location",  # (ADR-0025 D2′) the URL names another location of the metro
        "article_page",  # (ADR-0015 Amendment 3) a blog post, news item or attachment page
        "store_catalog",  # (ADR-0015 Amendment 4) a store's product listing
        "unrelated_site",  # (ADR-0015 Amendment 6) names no venue of its website
        "product_page",  # (ADR-0015 Amendment 5) one shop product's page
        # (ADR-0029 D2) a saved PDF menu that is no longer a readable PDF
        "not_pdf",
        "pdf_unreadable",
        "pdf_no_text",
        # (ADR-0010 Amendment 5) a moved website's page that no longer shows the venue
        "moved_unconfirmed",
    }
)
WITHDRAW_METHOD = "menu-url-reverify"
# Several own-site menu pages per venue (ADR-0022): at most this many, the first
# keyed ``<gers>`` and each other ``<gers>|<path>``. (ADR-0024 Q5) 6, not 3: 61-71 % of
# the 4th to 6th verified pages are distinct menus; past that, other locations' grow.
MAX_MENU_PAGES = 6
# Own-site payloads written by the several-pages discovery carry this marker; a
# ``<gers>`` record without it is re-discovered once (ADR-0022 point 8).
PAGES_VERSION = "pages-v1"
# A further page whose block-text set has at least this Jaccard with a kept page's
# is a duplicate of it, and is not stored (ADR-0022 point 3).
DUPLICATE_PAGE_JACCARD = 0.9
# (ADR-0032 Amendment 1) Secondary website sources, tried after the registry/Overture website
# in this order; the value is the website payload's ``origin``.
SECONDARY_WEBSITE_ORIGINS = {"foursquare-os-places": "foursquare", "openstreetmap": "openstreetmap"}
# The OSM tags the leads staging reads a website from, in its coalesce order.
_OSM_WEBSITE_TAGS = ("website", "contact:website", "brand:website")
# (Amendment 1 decision 2) A candidate website's discovery verdicts that say the link is wrong,
# so the next candidate is tried. 403, 429, 5xx, network errors and robots_disallowed are the
# site's state or wish, and keep the candidate. An old ``non_public_host`` capture is retried
# after the cooldown, and a name with no DNS is then recorded as ``dns_unresolved``.
FALLBACK_REASONS = frozenset(
    {"dns_unresolved", "redirect_refused", "social_link", "http_404", "robots_unavailable"}
)
# Query parameters that don't make a different website (Amendment 1 decision 3).
_TRACKING_PARAMETERS = ("utm_", "y_source")

_Outcome = Literal["assigned", "updated", "unchanged", "needs_review"]
# (ADR-0010 Amendment 5) why a page found on a moved website's new host is kept
MovedGuard = Literal["same_site", "address", "name"]
# One JSON line per page found on a moved website's new host: kept (and why) or dropped.
MOVED_LOG = logging.getLogger("apps.discovery.moved")


class MenuUrlResolver(Protocol):
    """The one capability the pipeline needs from the site fetcher."""

    @property
    def verifier(self) -> str: ...

    def discover_menu_attempt(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery | PlatformAmbiguous | MenuPdfLinked, ...] | CaptureFailure: ...

    def verify_menu_attempt(
        self, website: str, menu_url: str, *, not_before: datetime
    ) -> MenuUrlDiscovery | CaptureFailure: ...


@dataclass(frozen=True, slots=True)
class SecondaryWebsite:
    """A website from a Foursquare/OSM record assigned to the venue (ADR-0032 Amendment 1).

    Only a crawl seed: it is tried after the registry/Overture website, and only
    what verifies on that site is kept.
    """

    origin: str  # foursquare | openstreetmap
    website: str  # as the source has it
    namespace: str
    external_key: str
    locator: str  # where in the record's payload the website is
    source_url: str  # the record version's Capture endpoint (the snapshot)
    content_hash: str  # the record version's content hash


@dataclass(frozen=True, slots=True)
class VenueToResolve:
    """A current venue and the Overture signal available to resolve its URLs."""

    establishment_subject_id: int
    organization_subject_id: int
    organization_is_current: bool
    gers_id: str
    overture_websites: tuple[str, ...]
    source_url: str
    content_hash: str
    address: str | None = None
    place: VenuePlace | None = None  # the Overture address fields (ADR-0015 Amendment 2)
    name: str | None = None  # the Overture primary name (the moved website's guard)
    secondary_websites: tuple[SecondaryWebsite, ...] = ()  # Foursquare first, then OSM


@dataclass(frozen=True, slots=True)
class _WebsiteCandidate:
    """One website to try for a venue, with what its website payload records."""

    website: str
    origin: str  # registry | overture | foursquare | openstreetmap
    entry: RegistryEntry | None  # the registry entry for the Overture website's host
    derived_from: dict[str, object] | None
    source_url: str | None  # None only for a registry entry without provenance (rejected)
    capture_hash: str | None


@dataclass(slots=True)
class UrlDiscoveryReport:
    """Counts from one website/menu-URL resolution run.

    ``*_resolved``/``*_found`` are new assignments, ``*_updated`` are new
    versions of an already-assigned record, ``*_reused`` wrote nothing.
    """

    venues: int = 0
    websites_resolved: int = 0
    websites_updated: int = 0
    websites_reused: int = 0
    without_website: int = 0
    menu_urls_found: int = 0
    menu_urls_updated: int = 0
    menu_urls_reused: int = 0
    menu_urls_absent: int = 0
    menu_urls_reverified: int = 0
    menu_urls_reverify_deferred: int = 0
    menu_urls_withdrawn: int = 0
    menu_urls_wrong_place: int = 0  # verified menu pages place-v1 rejects (another metro's)
    menu_urls_other_location: int = 0  # verified own-site pages another location's (D2′)
    menu_urls_store_catalog: int = 0  # verified pages that are store catalogs (Amendment 4)
    menu_urls_unrelated_site: int = 0  # verified pages naming no venue of the site (Am. 6)
    menu_pages_duplicate: int = 0  # further own-site pages that repeat a kept page
    menu_pages_over_cap: int = 0  # further own-site pages beyond MAX_MENU_PAGES
    platform_ambiguous: int = 0
    menu_pdf_only: int = 0
    menu_pdf_read: int = 0  # (ADR-0029 D2) a linked menu PDF taken as the menu
    menu_pdf_unread: int = 0  # a linked menu PDF fetched but not read (not_pdf, pdf_*)
    needs_review: int = 0
    org_not_current: int = 0
    cooldown_skipped: int = 0
    dns_unresolved_skipped: int = 0  # (ADR-0027 Q4) a dead domain's website, not retried
    website_fallbacks: int = 0  # (ADR-0032 Am 1) moved past a failed website to the next one
    # (ADR-0010 Amendment 5) pages found on a moved website's new host: kept after
    # place-v4 because the new host is a sibling subdomain (ADR-0033 Q4), or shows the
    # venue's address or its name; dropped by the guard (place-v4 never ran)
    moved_pages_kept_same_site: int = 0
    moved_pages_kept_address: int = 0
    moved_pages_kept_name: int = 0
    moved_pages_dropped: int = 0


@dataclass(frozen=True, slots=True)
class _SavedRecord:
    """A URL record's current resolution state and latest saved payload."""

    state: str
    payload: dict[str, object]
    subject_id: int | None


def _sha(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _coerce_website(value: str) -> str | None:
    """Canonicalize an Overture website string, tolerating a missing scheme.

    The ``https://`` retry is only trusted when it parses into a real
    hostname (one with a dot). Without that guard, garbage like
    ``'http:/site.com'`` (a typo'd single slash) parses on retry as scheme
    ``https``, host ``http`` — a URL-shaped string, but not a website
    (R76) — silently "fixing" it into ``https://http/site.com``.
    """
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return canonicalize_http_url(candidate)
    except ValueError:
        pass
    retry = f"https://{candidate}"
    try:
        canonical = canonicalize_http_url(retry)
    except ValueError:
        return None
    if "." not in (urlsplit(canonical).hostname or ""):
        return None
    return canonical


def _is_tracking(name: str) -> bool:
    return name.lower().startswith(_TRACKING_PARAMETERS)


def _without_tracking(url: str) -> str:
    """``url`` without ``utm_*``/``y_source`` query parameters (other parameters keep order)."""
    split = urlsplit(url)
    pairs = parse_qsl(split.query, keep_blank_values=True)
    kept = [(name, value) for name, value in pairs if not _is_tracking(name)]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(split._replace(query=urlencode(kept)))


def website_identity(url: str) -> str:
    """What makes two website URLs the same site page (ADR-0032 Amendment 1 decision 3).

    Scheme, ``www.``, a trailing slash and ``utm_*``/``y_source`` parameters don't count.
    """
    split = urlsplit(url)
    query = urlencode(
        sorted(
            (name, value)
            for name, value in parse_qsl(split.query, keep_blank_values=True)
            if not _is_tracking(name)
        )
    )
    path = split.path.rstrip("/")
    return f"{_host_of(url)}{path}" + (f"?{query}" if query else "")


def _branch_path_of(candidate: str, failed: str) -> bool:
    """``candidate`` is a page path (a branch page) on the host of the ``failed`` website."""
    return (
        _host_of(candidate) == _host_of(failed)
        and urlsplit(candidate).path.strip("/") != ""
        and website_identity(candidate) != website_identity(failed)
    )


def moves_on(reason_code: str | None, failed: str, candidate: str) -> bool:
    """Whether a website's discovery verdict sends the venue to ``candidate`` (Amendment 1).

    A wrong link (:data:`FALLBACK_REASONS`) moves on to any later website;
    ``no_menu_found`` only to a branch path on the failed website's host (owner Q2).
    """
    if reason_code in FALLBACK_REASONS:
        return True
    return reason_code == "no_menu_found" and _branch_path_of(candidate, failed)


def _secondary_website(namespace: str, payload: object) -> tuple[str, str] | None:
    """A Foursquare/OSM record's website and its payload locator, as the leads staging reads it."""
    if not isinstance(payload, dict):
        return None
    if namespace == "openstreetmap":
        tags = payload.get("tags")
        if not isinstance(tags, dict):
            return None
        for tag in _OSM_WEBSITE_TAGS:
            value = tags.get(tag)
            if isinstance(value, str) and value.strip():
                return value, f"$.tags['{tag}']"
        return None
    value = payload.get("website")
    return (value, "$.website") if isinstance(value, str) and value.strip() else None


def _secondary_websites(
    session: Session, subject_ids: list[int]
) -> dict[int, tuple[SecondaryWebsite, ...]]:
    """Websites of the Foursquare/OSM records resolved to each Establishment, Foursquare first."""
    if not subject_ids:
        return {}
    rows = session.execute(
        select(
            CurrentResolution.subject_id,
            Source.namespace,
            SourceRecord.external_key,
            SourceRecordVersion.source_payload,
            SourceEndpoint.canonical_uri,
            SourceRecordVersion.content_hash,
        )
        .select_from(CurrentResolution)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .join(Capture, Capture.id == SourceRecordVersion.capture_id)
        .join(SourceEndpoint, SourceEndpoint.id == Capture.source_endpoint_id)
        .where(
            CurrentResolution.subject_id.in_(subject_ids),
            CurrentResolution.state == "resolved",
            Source.namespace.in_(SECONDARY_WEBSITE_ORIGINS),
            Capture.outcome == "succeeded",
        )
        .distinct(SourceRecordVersion.source_record_id)
        .order_by(
            SourceRecordVersion.source_record_id,
            SourceRecordVersion.observed_at.desc(),
            SourceRecordVersion.id.desc(),
        )
    ).all()
    order = list(SECONDARY_WEBSITE_ORIGINS)
    found: dict[int, list[SecondaryWebsite]] = {}
    for subject_id, namespace, key, payload, source_url, content_hash in rows:
        website = _secondary_website(namespace, payload)
        if website is None:
            continue
        found.setdefault(subject_id, []).append(
            SecondaryWebsite(
                SECONDARY_WEBSITE_ORIGINS[namespace],
                website[0],
                namespace,
                key,
                website[1],
                source_url,
                content_hash,
            )
        )
    return {
        subject_id: tuple(sorted(items, key=lambda s: (order.index(s.namespace), s.external_key)))
        for subject_id, items in found.items()
    }


def iter_venues_to_resolve(session: Session, *, page_size: int = 100) -> Iterator[VenueToResolve]:
    """Yield each current Establishment once, with its latest Overture websites.

    It also carries the websites of the Foursquare/OSM records resolved to the
    Establishment (ADR-0032 Amendment 1), the fallbacks :func:`_resolve_venue` tries.

    An Establishment deduped from several Overture records yields one venue: the
    most recently observed version wins (by ``observed_at``, not id, so a
    backfilled older release can't drive resolution), and a tie goes to the
    oldest Source Record so the per-GERS URL records keep a stable key. Pages
    by subject id so the caller can commit between pages.
    """
    organization_currentness = aliased(SubjectCurrentness)
    place_currentness = aliased(SubjectCurrentness)
    statement = (
        select(
            Establishment.subject_id,
            Establishment.organization_subject_id,
            organization_currentness.is_current,
            SourceRecord.external_key,
            SourceRecordVersion.source_payload,
            SourceEndpoint.canonical_uri,
            SourceRecordVersion.content_hash,
        )
        .join(SubjectCurrentness, SubjectCurrentness.subject_id == Establishment.subject_id)
        .join(place_currentness, place_currentness.subject_id == Establishment.place_subject_id)
        .outerjoin(
            organization_currentness,
            organization_currentness.subject_id == Establishment.organization_subject_id,
        )
        .join(CurrentResolution, CurrentResolution.subject_id == Establishment.subject_id)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .join(Capture, Capture.id == SourceRecordVersion.capture_id)
        .join(SourceEndpoint, SourceEndpoint.id == Capture.source_endpoint_id)
        .where(
            SubjectCurrentness.is_current.is_(True),
            CurrentResolution.state == "resolved",
            place_currentness.is_current.is_(True),
            Establishment.operating_status != "closed",
            or_(Establishment.valid_to.is_(None), Establishment.valid_to > func.now()),
            Capture.outcome == "succeeded",
            Source.namespace == "overture",
        )
        .distinct(Establishment.subject_id)
        .order_by(
            Establishment.subject_id,
            SourceRecordVersion.observed_at.desc(),
            SourceRecord.id,
            SourceRecordVersion.id.desc(),
        )
        .limit(page_size)
    )

    after: int | None = None
    while True:
        page = statement if after is None else statement.where(Establishment.subject_id > after)
        rows = session.execute(page).all()
        secondary = _secondary_websites(session, [row[0] for row in rows])
        for (
            subject_id,
            org_subject_id,
            org_is_current,
            external_key,
            payload,
            source_url,
            content_hash,
        ) in rows:
            from apps.discovery.lifecycle import winning_version

            record_id = session.scalar(
                select(SourceRecord.id)
                .join(Source)
                .where(Source.namespace == "overture", SourceRecord.external_key == external_key)
            )
            if record_id is None or winning_version(session, record_id) is None:
                continue
            raw = payload.get("websites") if isinstance(payload, dict) else None
            websites = (
                tuple(str(item) if item is not None else "" for item in raw)
                if isinstance(raw, list)
                else ()
            )
            addresses = payload.get("addresses") if isinstance(payload, dict) else None
            first = addresses[0] if isinstance(addresses, list) and addresses else None
            freeform = first.get("freeform") if isinstance(first, dict) else None
            name = payload.get("name") if isinstance(payload, dict) else None
            yield VenueToResolve(
                establishment_subject_id=subject_id,
                organization_subject_id=org_subject_id,
                organization_is_current=org_is_current is True,
                gers_id=str(external_key),
                overture_websites=websites,
                source_url=source_url,
                content_hash=content_hash,
                address=freeform if isinstance(freeform, str) else None,
                place=venue_place(payload) if isinstance(payload, dict) else None,
                secondary_websites=secondary.get(subject_id, ()),
                name=name if isinstance(name, str) else None,
            )
        if len(rows) < page_size:
            return
        after = rows[-1][0]


def _saved_record(session: Session, *, namespace: str, external_key: str) -> _SavedRecord | None:
    row = session.execute(
        select(
            CurrentResolution.state,
            SourceRecordVersion.source_payload,
            CurrentResolution.subject_id,
        )
        .select_from(SourceRecord)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(CurrentResolution, CurrentResolution.source_record_id == SourceRecord.id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .where(Source.namespace == namespace, SourceRecord.external_key == external_key)
        .order_by(SourceRecordVersion.observed_at.desc(), SourceRecordVersion.id.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    state, payload, subject_id = row
    return _SavedRecord(state=state, payload=payload, subject_id=subject_id)


def _observation(
    *,
    namespace: str,
    kind: str,
    external_key: str,
    payload: dict[str, object],
    locator: str,
    source_url: str,
    capture_hash: str,
    fetched_at: datetime,
    observed_at: datetime,
) -> BronzeObservation:
    content_hash = _sha(json.dumps(payload, sort_keys=True, default=str))
    return BronzeObservation(
        source_namespace=namespace,
        source_kind=kind,
        external_key=external_key,
        observed_at=observed_at,
        content_hash=content_hash,
        source_payload=payload,
        evidence_locator=locator,
        source_url=source_url,
        capture_content_hash=capture_hash,
        fetched_at=fetched_at,
    )


def _decision(method: str, *, decided_at: datetime, observed_at: datetime) -> DecisionMetadata:
    return DecisionMetadata(
        confidence=Decimal("1"),
        method=method,
        method_version="1",
        actor_class="rule",
        decided_at=decided_at,
        effective_at=observed_at,
    )


def _persist_and_assign(
    session: Session,
    *,
    saved: _SavedRecord | None,
    observation: BronzeObservation,
    to_subject_id: int,
    method: str,
    decided_at: datetime,
    allow_remap: bool = False,
    refresh: bool = False,
    reassign: bool = False,
) -> _Outcome:
    """Persist a URL observation unless unchanged; assign it only if unresolved.

    ``refresh`` appends the observation even when its payload is unchanged (a
    passing re-verification). ``reassign`` assigns a record re-verification
    withdrew to ``needs_review``; any other ``needs_review`` record is skipped
    by the caller, and this can still return ``needs_review`` when the resolver
    unassigns a record whose Subject was retired without a successor.
    """
    if (
        not refresh
        and saved is not None
        and saved.state == "resolved"
        and saved.subject_id == to_subject_id
        and saved.payload == dict(observation.source_payload)
    ):
        return "unchanged"
    result = resolve_source_record_observation(
        session, observation=observation, decided_at=decided_at
    )
    if result.state == "resolved":
        if result.subject_id != to_subject_id:
            if (
                not allow_remap
                or saved is None
                or result.subject_id is None
                or result.subject_id != saved.subject_id
            ):
                return "needs_review"
            remap_source_record(
                session,
                source_record_id=result.source_record_id,
                from_subject_id=result.subject_id,
                to_subject_id=to_subject_id,
                evidence_ids=[result.evidence_id],
                decision=_decision(
                    "overture-lifecycle-derived-url",
                    decided_at=decided_at,
                    observed_at=observation.observed_at,
                ),
            )
            from apps.discovery.lifecycle import LifecycleReport, refresh_readiness

            refresh_readiness(session, report=LifecycleReport(), organization_id=result.subject_id)
        return "updated"  # a new version of an already-assigned record
    if result.state == "needs_review" and not reassign:
        return "needs_review"
    assign_source_record(
        session,
        source_record_id=result.source_record_id,
        to_subject_id=to_subject_id,
        decision=_decision(method, decided_at=decided_at, observed_at=observation.observed_at),
        evidence_ids=[result.evidence_id],
    )
    return "assigned"


def _with_fetch_notes(payload: dict[str, object], menu: MenuUrlDiscovery) -> dict[str, object]:
    """Record how the page was read; a pass without the note drops it.

    ``render``: the renderer, when a browser verified the page. ``robots_unavailable_since``
    (ADR-0010 Amendment 4): the page's robots.txt was unreachable, and had been since then,
    when the 30-day rule let it be read; the fetch stage reads the page under the same rule.
    """
    notes = ("render", ROBOTS_UNAVAILABLE_KEY)
    out = {name: value for name, value in payload.items() if name not in notes}
    if menu.render:
        out["render"] = menu.render
    if menu.robots_unavailable_since is not None:
        out[ROBOTS_UNAVAILABLE_KEY] = menu.robots_unavailable_since.isoformat()
    return out


def robots_unavailable_hosts(session: Session) -> dict[str, datetime]:
    """(ADR-0010 Amendment 4) Since when each host's robots.txt has been unreachable, by Bronze.

    Two records, keyed by :func:`~apps.discovery.web_client.site_host`:

    - a host whose latest discovery Captures (any of its websites) are
      ``robots_unavailable``: the first Capture of that trailing run. Any other
      verdict means robots.txt was read (or the site was gone), which ends the run;
    - a resolved menu URL whose latest Version was read under the 30-day rule: its
      ``robots_unavailable_since`` (a successful discovery there ends the Capture run,
      but robots.txt was never read).

    A host with both keeps the earlier start.
    """
    captures = session.execute(
        select(SourceEndpoint.canonical_uri, Capture.fetched_at, Capture.reason_code)
        .join(SourceEndpoint, SourceEndpoint.id == Capture.source_endpoint_id)
        .join(Source, Source.id == Capture.source_id)
        .where(Source.namespace == MENU_URL_NAMESPACE)
        .order_by(Capture.fetched_at, Capture.id)
    ).all()
    since: dict[str, datetime] = {}
    for uri, fetched_at, reason in captures:
        host = site_host(urlsplit(uri).hostname or "")
        if reason == "robots_unavailable":
            since.setdefault(host, fetched_at)
        else:
            since.pop(host, None)
    latest = (
        select(func.max(SourceRecordVersion.id))
        .join(SourceRecord, SourceRecord.id == SourceRecordVersion.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == MENU_URL_NAMESPACE)
        .group_by(SourceRecordVersion.source_record_id)
    )
    marked = session.execute(
        select(
            SourceRecordVersion.source_payload["menu_url"].astext,
            SourceRecordVersion.source_payload[ROBOTS_UNAVAILABLE_KEY].astext,
        )
        .join(
            CurrentResolution,
            CurrentResolution.source_record_id == SourceRecordVersion.source_record_id,
        )
        .where(
            SourceRecordVersion.id.in_(latest),
            CurrentResolution.state == "resolved",
            SourceRecordVersion.source_payload.has_key(ROBOTS_UNAVAILABLE_KEY),
        )
    ).all()
    for menu_url, value in marked:
        host = site_host(urlsplit(menu_url or "").hostname or "")
        start = datetime.fromisoformat(value)
        since[host] = min(start, since.get(host, start))
    return since


def _place_failure(
    venue: VenueToResolve, menu: MenuUrlDiscovery, place_area: PlaceArea | None, website: str
) -> PlaceFailure | None:
    """Why ``place-v4`` rejects a verified page (:func:`place_failure`), or ``None``.

    ``store_catalog``: a store's product listing (ADR-0015 Amendment 4).
    ``wrong_place``: another metro's or state's page (ADR-0015 Amendments 2 and 6).
    ``unrelated_site``: names no venue that has ``website`` (ADR-0015 Amendment 6).
    ``other_location``: an own-site page whose URL names another location of the
    venue's metro (ADR-0025 D2′). Only a page the resolver read can be judged: a
    registry menu, or a result without its page, passes.
    """
    if place_area is None or venue.place is None or menu.page_html is None:
        return None
    return place_failure(
        menu.menu_url,
        segment(menu.page_html),
        venue.place,
        place_area,
        own_site=ordering_platform_host(menu.menu_url) is None,
        website=website,
    )


def _count_place_failure(report: UrlDiscoveryReport, reason: PlaceFailure) -> None:
    if reason == "wrong_place":
        report.menu_urls_wrong_place += 1
    elif reason == "store_catalog":
        report.menu_urls_store_catalog += 1
    elif reason == "unrelated_site":
        report.menu_urls_unrelated_site += 1
    else:
        report.menu_urls_other_location += 1


def moved_guard(venue: VenueToResolve, menu: MenuUrlDiscovery, website: str) -> MovedGuard | None:
    """Why a page found on a moved website's new host may be kept, or ``None`` to drop it.

    (ADR-0010 Amendment 5) The page already passed the page check; ``place-v4`` runs
    after this. ``same_site``: the new host is a sibling subdomain of the website's
    domain, one site under ADR-0033 Q4, so its pages are own-site pages. Otherwise the
    page or the new homepage must show the venue's street address (``address_on_page``)
    or every distinctive token of its name (``name_on_page``, ADR-0033 Amendment 1
    item 2); the address decides first. A parked or hijacked domain shows neither.
    """
    if menu.moved_to is not None and same_domain(website, menu.moved_to):
        return "same_site"
    pages = [html for html in (menu.page_html, menu.site_html) if html]
    if any(address_on_page(html, venue.address) for html in pages):
        return "address"
    if any(name_on_page(html, venue.name) for html in pages):
        return "name"
    return None


def _log_moved(
    venue: VenueToResolve,
    menu: MenuUrlDiscovery,
    website: str,
    *,
    guard: MovedGuard | None,
    place: PlaceFailure | None,
) -> None:
    MOVED_LOG.info(
        json.dumps(
            {
                "gers_id": venue.gers_id,
                "website": website,
                "moved_to": menu.moved_to,
                "menu_url": menu.menu_url,
                "guard": guard,
                "place": place,
                "kept": guard is not None and place is None,
            }
        )
    )


def _count_moved_kept(report: UrlDiscoveryReport, guard: MovedGuard) -> None:
    if guard == "same_site":
        report.moved_pages_kept_same_site += 1
    elif guard == "address":
        report.moved_pages_kept_address += 1
    else:
        report.moved_pages_kept_name += 1


def _check_site(payload: dict[str, object], website: str) -> str:
    """The website a saved menu URL is re-checked against: a moved website's new homepage."""
    moved_to = payload.get("moved_to")
    return moved_to if isinstance(moved_to, str) else website


def _moved_unconfirmed(
    venue: VenueToResolve,
    key: str,
    payload: dict[str, object],
    result: MenuUrlDiscovery,
    website: str,
) -> bool:
    """A saved own-site page of a moved website whose re-check no longer passes the guard.

    Its re-check read the new homepage, so the page or that homepage must still show the
    venue. A platform key's re-check reads no homepage and keeps the platform rules.
    """
    moved_to = payload.get("moved_to")
    return (
        isinstance(moved_to, str)
        and _is_own_key(venue.gers_id, key)
        and moved_guard(venue, replace(result, moved_to=moved_to), website) is None
    )


def _checked(payload: dict[str, object], place_area: PlaceArea | None) -> dict[str, object]:
    """Record the place check that accepted a menu URL, when one ran."""
    return payload if place_area is None else dict(payload, place_check=PLACE_CHECK)


def _menu_key(gers_id: str, menu_url: str) -> str:
    platform = ordering_platform_host(menu_url)
    return f"{gers_id}|{platform}" if platform else gers_id


def _path_key(gers_id: str, menu_url: str) -> str:
    """A further own-site page's key, ``<gers>|<path[?query]>`` (ADR-0022 point 1).

    A platform key's suffix is a host, with no leading ``/``, so the two never meet.
    """
    split = urlsplit(menu_url)
    path = split.path or "/"
    return f"{gers_id}|{path}?{split.query}" if split.query else f"{gers_id}|{path}"


def _is_own_key(gers_id: str, key: str) -> bool:
    """``<gers>`` or ``<gers>|<path>``: one of the venue's own-site page records."""
    return key == gers_id or key.startswith(gers_id + "|/")


def _key_accepts(gers_id: str, key: str, menu_url: str) -> bool:
    """Whether ``menu_url`` (a re-check's final URL) still belongs under ``key``.

    An own-site key takes any own-site URL (a redirect may move the page); a
    platform key only a page on its own platform host.
    """
    if _is_own_key(gers_id, key):
        return ordering_platform_host(menu_url) is None
    return key == _menu_key(gers_id, menu_url)


def _page_blocks(menu: MenuUrlDiscovery) -> frozenset[str]:
    """The page's segmented block texts, for the duplicate rule (ADR-0022 point 3)."""
    if menu.page_html is None:
        return frozenset()
    return frozenset(text for block in segment(menu.page_html) if (text := block.text.strip()))


def _duplicate_page(a: frozenset[str], b: frozenset[str]) -> bool:
    return bool(a | b) and len(a & b) / len(a | b) >= DUPLICATE_PAGE_JACCARD


def _assign_own_pages(
    session: Session,
    venue: VenueToResolve,
    pages: list[MenuUrlDiscovery],
    *,
    website: str,
    failed: dict[str, CaptureFailure],
    report: UrlDiscoveryReport,
) -> list[tuple[MenuUrlDiscovery, str]]:
    """Key each verified own-site page, rank order in, up to :data:`MAX_MENU_PAGES`.

    ADR-0022 points 1-3. A page whose URL an existing own-site key holds keeps
    that key, and those pages count first. ``<gers>`` is free when it has no
    record, its URL just failed its re-check, it is rule-withdrawn, or it was
    saved for another website; a free ``<gers>`` takes the first-ranked other
    page, and the rest take path keys. Live keys of this website not seen this
    run still count towards the cap. A page that is the same resource as, or a
    near copy of, a page already taken is dropped.
    """
    keys = [key for key in _menu_keys(session, venue.gers_id) if _is_own_key(venue.gers_id, key)]
    saved = {
        key: _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key) for key in keys
    }
    held: dict[str, str] = {}  # key -> its saved URL
    for key, record in saved.items():
        url = record.payload.get("menu_url") if record else None
        if isinstance(url, str):
            held[key] = url
    live = {
        key
        for key, record in saved.items()
        if record is not None
        and record.state == "resolved"
        and record.payload.get("website") == website
        and key not in failed
    }
    gers = saved.get(venue.gers_id)
    gers_free = (
        gers is None
        or venue.gers_id in failed
        or gers.payload.get("website") != website
        or (gers.state == "needs_review" and _rule_withdrawn(session, venue.gers_id))
    )

    def holder(page: MenuUrlDiscovery) -> str | None:
        return next((k for k, url in held.items() if same_resource(url, page.menu_url)), None)

    taken: list[tuple[MenuUrlDiscovery, str, frozenset[str]]] = []
    ordered = [p for p in pages if holder(p) is not None] + [p for p in pages if holder(p) is None]
    for page in ordered:
        blocks = _page_blocks(page)
        if any(
            same_resource(page.menu_url, other.menu_url) or _duplicate_page(blocks, other_blocks)
            for other, _, other_blocks in taken
        ):
            report.menu_pages_duplicate += 1
            continue
        page_key = holder(page)
        if page_key is None and gers_free and all(k != venue.gers_id for _, k, _ in taken):
            page_key = venue.gers_id
        elif page_key is None:
            page_key = _path_key(venue.gers_id, page.menu_url)
        if page_key not in live and len(live | {k for _, k, _ in taken}) >= MAX_MENU_PAGES:
            report.menu_pages_over_cap += 1
            continue
        taken.append((page, page_key, blocks))
    return [(page, key) for page, key, _ in taken]


def _menu_keys(session: Session, gers_id: str) -> list[str]:
    """Every menu-URL record key of one venue: ``<gers>`` and each ``<gers>|<host>``."""
    return sorted(
        session.scalars(
            select(SourceRecord.external_key)
            .join(Source)
            .where(
                Source.namespace == MENU_URL_NAMESPACE,
                or_(
                    SourceRecord.external_key == gers_id,
                    SourceRecord.external_key.startswith(gers_id + "|"),
                ),
            )
        ).all()
    )


def _last_capture_at(session: Session, key: str, *, succeeded_only: bool) -> datetime | None:
    statement = (
        select(func.max(Capture.fetched_at))
        .select_from(SourceRecordVersion)
        .join(Capture, Capture.id == SourceRecordVersion.capture_id)
        .join(SourceRecord, SourceRecord.id == SourceRecordVersion.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == MENU_URL_NAMESPACE, SourceRecord.external_key == key)
    )
    if succeeded_only:
        statement = statement.where(Capture.outcome == "succeeded")
    return session.scalar(statement)


def _rule_withdrawn(session: Session, key: str) -> bool:
    """True when the record's latest Identity decision is a re-verification withdrawal."""
    method = session.scalar(
        select(ResolutionEvent.method)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == MENU_URL_NAMESPACE, SourceRecord.external_key == key)
        .order_by(ResolutionEvent.id.desc())
        .limit(1)
    )
    return method == WITHDRAW_METHOD


def _reverify_due(
    session: Session, key: str, saved: _SavedRecord, *, verifier: str, observed_at: datetime
) -> bool:
    """A newer verifier, or a last check (a pass; for a withdrawn record, any) past the window.

    Registry menu URLs are never re-verified: the registry wins (D3.2).
    """
    if saved.payload.get("signal") == "registry":
        return False
    if saved.payload.get("verifier") != verifier:
        return True
    last = _last_capture_at(session, key, succeeded_only=saved.state == "resolved")
    return last is None or observed_at - last >= REVERIFY_WINDOW


def _reverify_menus(
    session: Session,
    venue: VenueToResolve,
    *,
    website: str,
    resolver: MenuUrlResolver,
    observed_at: datetime,
    decided_at: datetime,
    report: UrlDiscoveryReport,
    place_area: PlaceArea | None = None,
    force_own: bool = False,
) -> tuple[bool, dict[str, CaptureFailure]]:
    """Re-check each of the venue's due menu URLs; return (fetched?, failed key → verdict).

    A pass appends a Version with the current verifier (resetting the window),
    and an own-site key's carries :data:`PAGES_VERSION`. A failure in
    :data:`WITHDRAW_REASONS` is returned for re-discovery; any other failure is
    recorded as a Capture and the URL is kept. ``force_own`` re-checks every
    own-site key whatever its window (the venue predates ADR-0022's discovery).
    """
    worked = False
    failed: dict[str, CaptureFailure] = {}
    for key in _menu_keys(session, venue.gers_id):
        saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
        url = saved.payload.get("menu_url") if saved else None
        if (
            saved is None
            or saved.state != "resolved"
            or saved.subject_id != venue.organization_subject_id
            or saved.payload.get("website") != website
            or not isinstance(url, str)
            or not (
                (force_own and _is_own_key(venue.gers_id, key))
                or _reverify_due(
                    session, key, saved, verifier=resolver.verifier, observed_at=observed_at
                )
            )
        ):
            continue
        result = resolver.verify_menu_attempt(
            _check_site(saved.payload, website), url, not_before=observed_at
        )
        worked = True
        if isinstance(result, CaptureFailure):
            if result.reason_code in WITHDRAW_REASONS:
                failed[key] = result
                continue
            record_capture_attempt(
                session,
                source_namespace=MENU_URL_NAMESPACE,
                source_kind="menu_url",
                source_url=url,
                fetched_at=result.fetched_at,
                outcome=result.outcome,
                reason_code=result.reason_code,
            )
            report.menu_urls_reverify_deferred += 1
            continue
        if not _key_accepts(venue.gers_id, key, result.menu_url):
            failed[key] = CaptureFailure("failed", "no_menu_found", result.fetched_at)
            continue
        if _moved_unconfirmed(venue, key, saved.payload, result, website):
            failed[key] = CaptureFailure("failed", "moved_unconfirmed", result.fetched_at)
            continue
        if (place_failure := _place_failure(venue, result, place_area, website)) is not None:
            _count_place_failure(report, place_failure)
            failed[key] = CaptureFailure("failed", place_failure, result.fetched_at)
            continue
        fields: dict[str, object] = {"menu_url": result.menu_url, "verifier": resolver.verifier}
        if _is_own_key(venue.gers_id, key):
            fields["pages"] = PAGES_VERSION
        payload = _with_fetch_notes(_checked(dict(saved.payload, **fields), place_area), result)
        _persist_and_assign(
            session,
            saved=saved,
            observation=_observation(
                namespace=MENU_URL_NAMESPACE,
                kind="menu_url",
                external_key=key,
                payload=payload,
                locator="$.menu_url",
                source_url=result.menu_url,
                capture_hash=result.content_hash,
                fetched_at=result.fetched_at,
                observed_at=observed_at,
            ),
            to_subject_id=venue.organization_subject_id,
            method=f"menu-url-{payload.get('signal')}",
            decided_at=decided_at,
            refresh=True,
        )
        report.menu_urls_reverified += 1
    return worked, failed


def _withdraw_menu(
    session: Session,
    venue: VenueToResolve,
    key: str,
    failure: CaptureFailure,
    *,
    verifier: str,
    observed_at: datetime,
    decided_at: datetime,
    report: UrlDiscoveryReport,
    pages: bool = False,
) -> None:
    """Move a menu URL the current verifier rejects to ``needs_review`` (ADR-0015 item 3).

    The rejected check is persisted as a ``rejected/menu_not_verified``
    observation, whose Evidence supports the unassignment. ``pages`` marks it
    as decided by ADR-0022's discovery (:data:`PAGES_VERSION`).
    """
    saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
    url = saved.payload.get("menu_url") if saved else None
    if (
        saved is None
        or saved.state != "resolved"
        or saved.subject_id != venue.organization_subject_id
        or not isinstance(url, str)
    ):
        return
    payload = dict(saved.payload, verifier=verifier, verification_failure=failure.reason_code)
    if pages:
        payload["pages"] = PAGES_VERSION
    persisted = _persist_rejected(session, key, payload, url, failure, observed_at=observed_at)
    unassign_source_record(
        session,
        source_record_id=persisted.source_record_id,
        from_subject_id=venue.organization_subject_id,
        decision=_decision(WITHDRAW_METHOD, decided_at=decided_at, observed_at=observed_at),
        evidence_ids=[persisted.evidence_id],
    )
    report.menu_urls_withdrawn += 1


def _persist_rejected(
    session: Session,
    key: str,
    payload: dict[str, object],
    url: str,
    failure: CaptureFailure,
    *,
    observed_at: datetime,
) -> PersistedBronzeObservation:
    """A ``rejected/menu_not_verified`` observation of one menu-URL record."""
    return persist_source_record_observation(
        session,
        BronzeObservation(
            source_namespace=MENU_URL_NAMESPACE,
            source_kind="menu_url",
            external_key=key,
            observed_at=observed_at,
            content_hash=_sha(json.dumps(payload, sort_keys=True, default=str)),
            source_payload=payload,
            evidence_locator="$.menu_url",
            source_url=url,
            fetched_at=failure.fetched_at,
            capture_outcome="rejected",
            reason_code="menu_not_verified",
        ),
    )


def _mark_withdrawn_retried(
    session: Session,
    key: str,
    failure: CaptureFailure,
    *,
    verifier: str,
    observed_at: datetime,
) -> None:
    """Record that discovery retried a rule-withdrawn own-site key and found nothing for it.

    The record stays in ``needs_review``. The rejected observation carries the
    current verifier and :data:`PAGES_VERSION` and restarts the key's
    re-verification window (ADR-0015), so the retry is not repeated every run.
    """
    saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
    url = saved.payload.get("menu_url") if saved else None
    if saved is None or saved.state != "needs_review" or not isinstance(url, str):
        return
    payload = dict(
        saved.payload,
        verifier=verifier,
        verification_failure=failure.reason_code,
        pages=PAGES_VERSION,
    )
    _persist_rejected(session, key, payload, url, failure, observed_at=observed_at)


def _first_overture_website(websites: tuple[str, ...]) -> str | None:
    for raw in websites:
        website = _coerce_website(raw)
        if website is not None:
            return website
    return None


def _transition_at(session: Session, venue: VenueToResolve) -> datetime | None:
    return session.scalar(
        select(func.max(DiscoveryLifecycleState.recorded_at))
        .select_from(ResolutionEvent)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(Establishment, Establishment.subject_id == ResolutionEvent.to_subject_id)
        .join(
            DiscoveryLifecycleState,
            (DiscoveryLifecycleState.subject_id == Establishment.subject_id)
            & (DiscoveryLifecycleState.source_record_id == SourceRecord.id)
            & (DiscoveryLifecycleState.release_at == ResolutionEvent.effective_at)
            & (DiscoveryLifecycleState.action == "projected"),
        )
        .where(
            Source.namespace == "overture",
            SourceRecord.external_key == venue.gers_id,
            ResolutionEvent.method == "overture-lifecycle-rebrand",
            Establishment.organization_subject_id == venue.organization_subject_id,
        )
    )


def _predecessor_organization(
    session: Session, venue: VenueToResolve, organization_id: int | None
) -> bool:
    """Only transfer records belonging to this GERS lifecycle ancestry."""
    rows = session.execute(
        select(ResolutionEvent.from_subject_id, ResolutionEvent.to_subject_id)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(
            Source.namespace == "overture",
            SourceRecord.external_key == venue.gers_id,
            ResolutionEvent.operation == "remap",
            ResolutionEvent.method.startswith("overture-lifecycle-"),
        )
    ).all()
    pending, seen = [venue.establishment_subject_id], set()
    while pending:
        child = pending.pop()
        if child in seen:
            continue
        seen.add(child)
        for parent, successor in rows:
            if successor == child and parent is not None:
                est = session.get(Establishment, parent)
                if est is not None and est.organization_subject_id == organization_id:
                    return True
                pending.append(parent)
    return False


def _transfer_menus(
    session: Session,
    venue: VenueToResolve,
    *,
    website: str,
    resolver: MenuUrlResolver,
    observed_at: datetime,
    decided_at: datetime,
    not_before: datetime,
    report: UrlDiscoveryReport,
    place_area: PlaceArea | None = None,
) -> bool:
    worked = False
    for key in _menu_keys(session, venue.gers_id):
        saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
        if saved is None or saved.subject_id == venue.organization_subject_id:
            continue
        if (
            saved.state != "resolved"
            or observed_at < not_before
            or not _predecessor_organization(session, venue, saved.subject_id)
        ):
            report.needs_review += 1
            continue
        url = saved.payload.get("menu_url")
        if not isinstance(url, str):
            continue
        result = resolver.verify_menu_attempt(
            _check_site(saved.payload, website), url, not_before=not_before
        )
        worked = True
        if isinstance(result, CaptureFailure):
            record_capture_attempt(
                session,
                source_namespace=MENU_URL_NAMESPACE,
                source_kind="menu_url",
                source_url=url,
                fetched_at=result.fetched_at,
                outcome=result.outcome,
                reason_code=result.reason_code,
            )
            report.menu_urls_absent += 1
            continue
        if result.fetched_at < not_before:
            report.menu_urls_absent += 1
            continue
        if not _key_accepts(venue.gers_id, key, result.menu_url):
            report.needs_review += 1
            continue
        if _moved_unconfirmed(venue, key, saved.payload, result, website):
            report.menu_urls_absent += 1
            continue
        if (place_failure := _place_failure(venue, result, place_area, website)) is not None:
            _count_place_failure(report, place_failure)
            report.menu_urls_absent += 1
            continue
        payload = _with_fetch_notes(
            _checked(
                dict(
                    saved.payload,
                    menu_url=result.menu_url,
                    website=website,
                    signal=result.signal,
                    found_via=result.found_via,
                    verifier=resolver.verifier,
                ),
                place_area,
            ),
            result,
        )
        outcome = _persist_and_assign(
            session,
            saved=saved,
            observation=_observation(
                namespace=MENU_URL_NAMESPACE,
                kind="menu_url",
                external_key=key,
                payload=payload,
                locator="$.menu_url",
                source_url=result.menu_url,
                capture_hash=result.content_hash,
                fetched_at=result.fetched_at,
                observed_at=observed_at,
            ),
            to_subject_id=venue.organization_subject_id,
            method="overture-lifecycle-menu-url",
            allow_remap=True,
            decided_at=decided_at,
        )
        if outcome == "needs_review":
            report.needs_review += 1
        else:
            report.menu_urls_updated += 1
    return worked


def _resolve_venue(
    session: Session,
    venue: VenueToResolve,
    *,
    resolver: MenuUrlResolver,
    registry: dict[str, RegistryEntry],
    decided_at: datetime,
    observed_at: datetime,
    report: UrlDiscoveryReport,
    place_area: PlaceArea | None = None,
    ignore_cooldown: bool = False,
) -> bool:
    """Resolve one venue's website and menu-URL. True if it wrote or crawled.

    With ``place_area``, a verified page ``place-v4`` rejects (a store catalog, another
    metro's, or an own-site page whose URL names another location) is not the venue's menu: a
    re-check withdraws it like a failed one, and discovery drops it.

    (ADR-0032 Amendment 1) The websites are tried in order: registry or Overture, then
    the Foursquare and OSM records resolved to the venue. The next one is tried only when
    the current one's discovery acquired nothing for a reason :func:`moves_on` accepts.
    A website whose last recorded verdict already moves on is not crawled again while it
    is cooling down, a dead domain never is, and neither is one whose later website holds
    the venue's verified menu. Every website gets the same crawl, page verifier and place
    check, and the website record names the last one tried.

    ``ignore_cooldown`` (ADR-0010 Amendment 7, ``--ignore-cooldown`` with ``--venues``)
    crawls the venue's websites whatever the age of their last failure; a dead domain is
    still never retried.
    """
    if not venue.organization_is_current:
        report.org_not_current += 1  # e.g. merged/retired; venue lifecycle fixes it
        return False
    candidates = _website_candidates(venue, registry)
    if not candidates:
        report.without_website += 1
        return False
    held = _menu_websites(session, venue) if len(candidates) > 1 else frozenset[str]()
    worked = False
    index = 0
    while True:
        candidate, later = candidates[index], candidates[index + 1 :]
        reason = (
            None
            if candidate.website in held
            else _known_wrong_link(
                session,
                candidate,
                later,
                held,
                observed_at=observed_at,
                ignore_cooldown=ignore_cooldown,
            )
        )
        if reason is None:
            crawled, reason = _resolve_with_website(
                session,
                venue,
                candidate,
                resolver=resolver,
                decided_at=decided_at,
                observed_at=observed_at,
                report=report,
                place_area=place_area,
                ignore_cooldown=ignore_cooldown,
            )
            worked |= crawled
        elif reason == "dns_unresolved":
            report.dns_unresolved_skipped += 1
        step = next(
            (i for i, c in enumerate(later) if moves_on(reason, candidate.website, c.website)),
            None,
        )
        if reason is None or step is None:
            return worked
        report.website_fallbacks += 1
        index += 1 + step


def _website_candidates(
    venue: VenueToResolve, registry: dict[str, RegistryEntry]
) -> list[_WebsiteCandidate]:
    """The venue's websites in trial order, each site page once (ADR-0032 Amendment 1).

    The registry's website for the Overture website's host replaces it. Foursquare and
    OSM websites follow, without ``utm_*``/``y_source`` parameters, unless an earlier one
    is the same page (:func:`website_identity`).
    """
    overture_website = _first_overture_website(venue.overture_websites)
    entry = registry.get(_host_of(overture_website)) if overture_website else None
    candidates: list[_WebsiteCandidate] = []
    if entry is not None and entry.website is not None:
        candidates.append(
            _WebsiteCandidate(
                entry.website, "registry", entry, None, entry.source_url, entry.content_hash or None
            )
        )
    elif overture_website is not None:
        index = next(
            i
            for i, raw in enumerate(venue.overture_websites)
            if _coerce_website(raw) == overture_website
        )
        derived: dict[str, object] = {
            "namespace": "overture",
            "external_key": venue.gers_id,
            "locator": f"$.websites[{index}]",
        }
        candidates.append(
            _WebsiteCandidate(
                overture_website, "overture", entry, derived, venue.source_url, venue.content_hash
            )
        )
    seen = {website_identity(c.website) for c in candidates}
    for secondary in venue.secondary_websites:
        coerced = _coerce_website(secondary.website)
        if coerced is None:
            continue
        website = _without_tracking(coerced)
        if (identity := website_identity(website)) in seen:
            continue
        seen.add(identity)
        candidates.append(
            _WebsiteCandidate(
                website,
                secondary.origin,
                None,
                {
                    "namespace": secondary.namespace,
                    "external_key": secondary.external_key,
                    "locator": secondary.locator,
                },
                secondary.source_url,
                secondary.content_hash,
            )
        )
    return candidates


def _menu_websites(session: Session, venue: VenueToResolve) -> frozenset[str]:
    """The websites the venue's verified menu-URL records were found on."""
    found: set[str] = set()
    for key in _menu_keys(session, venue.gers_id):
        saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
        if (
            saved is not None
            and saved.state == "resolved"
            and saved.subject_id == venue.organization_subject_id
            and isinstance(website := saved.payload.get("website"), str)
        ):
            found.add(website)
    return frozenset(found)


def _known_wrong_link(
    session: Session,
    candidate: _WebsiteCandidate,
    later: list[_WebsiteCandidate],
    held: frozenset[str],
    *,
    observed_at: datetime,
    ignore_cooldown: bool = False,
) -> str | None:
    """The website's last verdict when it already sends the venue on, so it isn't crawled.

    Only a verdict that moves on to a later website counts, and only while it is
    cooling down, for a dead domain (never retried, ADR-0027 Q4), or when a later
    website holds the venue's verified menu. Otherwise the website is crawled again.
    """
    latest = latest_capture_at(session, MENU_URL_NAMESPACE, candidate.website)
    if latest is None or latest.outcome not in {"failed", "skipped"}:
        return None
    if not any(moves_on(latest.reason_code, candidate.website, c.website) for c in later):
        return None
    if (
        latest.reason_code == "dns_unresolved"
        or (not ignore_cooldown and observed_at - latest.fetched_at < RECRAWL_WINDOW)
        or any(c.website in held for c in later)
    ):
        return latest.reason_code
    return None


def _resolve_with_website(
    session: Session,
    venue: VenueToResolve,
    candidate: _WebsiteCandidate,
    *,
    resolver: MenuUrlResolver,
    decided_at: datetime,
    observed_at: datetime,
    report: UrlDiscoveryReport,
    place_area: PlaceArea | None = None,
    ignore_cooldown: bool = False,
) -> tuple[bool, str | None]:
    """Resolve the venue's website record and menu-URL from one candidate website.

    Returns whether it wrote or crawled, and the site's discovery verdict when
    discovery ran and acquired nothing (``None`` otherwise).
    """
    website, origin, entry = candidate.website, candidate.origin, candidate.entry
    saved_website = _saved_record(session, namespace=WEBSITE_NAMESPACE, external_key=venue.gers_id)
    transition_at = _transition_at(session, venue)
    if (
        saved_website
        and saved_website.state == "resolved"
        and saved_website.subject_id != venue.organization_subject_id
    ) and (
        transition_at is None
        or observed_at < transition_at
        or not _predecessor_organization(session, venue, saved_website.subject_id)
    ):
        report.needs_review += 1
        return False, None
    if saved_website is not None and saved_website.state == "needs_review":
        report.needs_review += 1  # a human disputed this website: don't write or crawl
        return False, None
    if candidate.source_url is None or candidate.capture_hash is None:
        raise ValueError("registry provenance requires file bytes and a repo-relative path")
    website_payload: dict[str, object] = {
        "website": website,
        "origin": origin,
        "host": _host_of(website),
        "location_unique": entry.location_unique if entry else False,
    }
    if candidate.derived_from is not None:
        website_payload["derived_from"] = candidate.derived_from
    website_outcome = _persist_and_assign(
        session,
        saved=saved_website,
        observation=_observation(
            namespace=WEBSITE_NAMESPACE,
            kind="website",
            external_key=venue.gers_id,
            payload=website_payload,
            locator="$.website",
            source_url=candidate.source_url,
            capture_hash=candidate.capture_hash,
            fetched_at=observed_at,
            observed_at=observed_at,
        ),
        to_subject_id=venue.organization_subject_id,
        method=f"website-{origin}",
        allow_remap=transition_at is not None,
        decided_at=decided_at,
    )
    if website_outcome == "needs_review":
        report.needs_review += 1
        return True, None
    if website_outcome == "assigned":
        report.websites_resolved += 1
    elif website_outcome == "updated":
        report.websites_updated += 1
    else:
        report.websites_reused += 1
    worked = website_outcome != "unchanged"
    from apps.discovery.lifecycle import LifecycleReport, refresh_readiness

    refresh_readiness(
        session, report=LifecycleReport(), organization_id=venue.organization_subject_id
    )
    # Every existing own-site/platform key is independently verified on transfer.
    if transition_at is not None:
        worked |= _transfer_menus(
            session,
            venue,
            website=website,
            resolver=resolver,
            observed_at=observed_at,
            decided_at=decided_at,
            not_before=transition_at,
            report=report,
            place_area=place_area,
        )

    platform_host = ordering_platform_host(entry.menu_url if entry and entry.menu_url else website)
    menu_key = (
        f"{venue.gers_id}|{platform_host}"
        if platform_signal(entry.menu_url if entry and entry.menu_url else website)
        else venue.gers_id
    )
    saved_menu = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=menu_key)
    if saved_menu is None:
        # A venue can hold several platform records (S6b); any saved verified
        # menu for this unchanged website keeps S6's no-recrawl behavior.
        platform_keys = session.scalars(
            select(SourceRecord.external_key)
            .join(Source)
            .where(
                Source.namespace == MENU_URL_NAMESPACE,
                SourceRecord.external_key.startswith(venue.gers_id + "|"),
            )
        ).all()
        for key in sorted(platform_keys):
            platform_saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
            if platform_saved and platform_saved.payload.get("website") == website:
                menu_key, saved_menu = key, platform_saved
                break
    # A <gers> record from before several-pages discovery is re-discovered once (ADR-0022).
    pages_due = (
        menu_key == venue.gers_id
        and saved_menu is not None
        and saved_menu.payload.get("signal") != "registry"
        and saved_menu.payload.get("pages") != PAGES_VERSION
    )
    if saved_menu is not None and saved_menu.state == "needs_review":
        # Only a rule-withdrawn record is retried: when the registry now names a
        # menu, when the verifier or the window says it's due (ADR-0015), or once
        # for several-pages discovery.
        if not (
            _rule_withdrawn(session, menu_key)
            and (
                (entry is not None and entry.menu_url is not None)
                or pages_due
                or _reverify_due(
                    session,
                    menu_key,
                    saved_menu,
                    verifier=resolver.verifier,
                    observed_at=observed_at,
                )
            )
        ):
            report.needs_review += 1
            return worked, None
    elif (
        saved_menu
        and saved_menu.subject_id != venue.organization_subject_id
        and (
            transition_at is None
            or (saved_menu.payload.get("website") == website and not (entry and entry.menu_url))
        )
    ):
        # An unchanged site's failed verification was already attempted per-key.
        return worked, None
    acquired: tuple[MenuUrlDiscovery, ...]
    failed: dict[str, CaptureFailure] = {}
    # Rule-withdrawn own-site keys this run's discovery retries (ADR-0015): due path
    # keys, and <gers> when it passed the retry gate above.
    retry_keys = _withdrawn_pages_due(
        session, venue, website=website, verifier=resolver.verifier, observed_at=observed_at
    )
    if menu_key == venue.gers_id and saved_menu is not None and saved_menu.state == "needs_review":
        retry_keys.append(venue.gers_id)
    # Discovery's verdict on the site when nothing was acquired (no_menu_found otherwise).
    page_verdict = CaptureFailure("failed", "no_menu_found", observed_at)
    if entry is not None and entry.menu_url is not None:
        # The registry always wins, and is never crawled for platform links.
        if not entry.content_hash or entry.source_url is None:
            raise ValueError("registry provenance requires file bytes and a repo-relative path")
        acquired = (
            MenuUrlDiscovery(entry.menu_url, "registry", observed_at, entry.content_hash, None),
        )
        registry_source_url: str | None = entry.source_url
    else:
        if (
            saved_menu is not None
            and saved_menu.state == "resolved"
            and saved_menu.subject_id == venue.organization_subject_id
            and saved_menu.payload.get("website") == website
        ):
            reverified, failed = _reverify_menus(
                session,
                venue,
                website=website,
                resolver=resolver,
                observed_at=observed_at,
                decided_at=decided_at,
                report=report,
                place_area=place_area,
                force_own=pages_due,
            )
            worked |= reverified
            if not failed and not pages_due and not retry_keys:
                if not reverified:
                    report.menu_urls_reused += 1
                return worked, None
            # A saved URL failed its re-check, a withdrawn further page is due, or the
            # venue predates several-pages discovery: re-discover, whatever the cooldown.
        elif saved_menu is None or saved_menu.state != "needs_review":
            # (A due rule-withdrawn record is retried whatever the cooldown.)
            latest = latest_capture_at(session, MENU_URL_NAMESPACE, website)
            if latest and latest.reason_code == "dns_unresolved":
                # (ADR-0027 Q4) a dead domain is not retried on the cooldown; a changed
                # Overture website is another URL, so its first attempt is never skipped
                report.dns_unresolved_skipped += 1
                return worked, None
            if (
                not ignore_cooldown
                and latest
                and latest.outcome in {"failed", "skipped"}
                and observed_at - latest.fetched_at < RECRAWL_WINDOW
            ):
                report.cooldown_skipped += 1
                return worked, None
        discovery = resolver.discover_menu_attempt(website, address=venue.address)
        worked = True
        # The own-site menu (if any) plus one per ordering platform (S6b).
        verified = (
            ()
            if isinstance(discovery, CaptureFailure)
            else tuple(item for item in discovery if isinstance(item, MenuUrlDiscovery))
        )
        # (ADR-0010 Amendment 5) a moved website's pages pass its guard before place-v4
        guards = {id(m): moved_guard(venue, m, website) for m in verified if m.moved_to}
        for menu in verified:
            if menu.moved_to and guards[id(menu)] is None:
                report.moved_pages_dropped += 1
                _log_moved(venue, menu, website, guard=None, place=None)
        verified = tuple(m for m in verified if not m.moved_to or guards[id(m)] is not None)
        place_failures = [_place_failure(venue, m, place_area, website) for m in verified]
        acquired = tuple(m for m, why in zip(verified, place_failures, strict=True) if why is None)
        for why in place_failures:
            if why is not None:
                _count_place_failure(report, why)
        for menu, why in zip(verified, place_failures, strict=True):
            if (guard := guards.get(id(menu))) is not None:
                _log_moved(venue, menu, website, guard=guard, place=why)
                if why is None:
                    _count_moved_kept(report, guard)
        report.menu_pdf_read += sum(m.signal == "pdf" for m in acquired)
        if not isinstance(discovery, CaptureFailure):
            report.platform_ambiguous += sum(
                isinstance(item, PlatformAmbiguous) for item in discovery
            )
        if not acquired:
            if isinstance(discovery, CaptureFailure):
                failure = discovery
            elif guards:
                # (ADR-0010 Amendment 5) a moved website that kept nothing keeps its verdict,
                # so the venue's next website is still tried (ADR-0032 Amendment 1)
                failure = CaptureFailure("skipped", "redirect_refused", observed_at)
            elif verified:
                # Every verified page was another place's (ADR-0015 Amendment 2),
                # another location's (ADR-0025 D2′), a store catalog (Amendment 4) or an
                # unrelated site's (Amendment 6); the first of these reasons decides.
                reason = next(
                    r
                    for r in ("wrong_place", "store_catalog", "unrelated_site", "other_location")
                    if r in place_failures
                )
                failure = CaptureFailure("failed", reason, observed_at)
            elif linked := [item for item in discovery if isinstance(item, MenuPdfLinked)]:
                # Counted where it is seen: the venue's menu is likely PDF-only (ADR-0013
                # Amendment 3) and its PDF wasn't taken (ADR-0029 D2): unfetched or rejected
                # (menu_pdf_only), or fetched but not read (not_pdf, pdf_unreadable, pdf_no_text).
                failure = CaptureFailure("failed", linked[0].reason, observed_at)
                if linked[0].reason == "menu_pdf_only":
                    report.menu_pdf_only += 1
                else:
                    report.menu_pdf_unread += 1
            else:
                failure = CaptureFailure("failed", "no_menu_found", observed_at)
            page_verdict = failure
            record_capture_attempt(
                session,
                source_namespace=MENU_URL_NAMESPACE,
                source_kind="menu_url",
                source_url=website,
                fetched_at=failure.fetched_at,
                outcome=failure.outcome,
                reason_code=failure.reason_code,
            )
            report.menu_urls_absent += 1
        registry_source_url = None

    assignments = (
        [(menu, _menu_key(venue.gers_id, menu.menu_url)) for menu in acquired]
        if registry_source_url is not None
        else [
            *_assign_own_pages(
                session,
                venue,
                [m for m in acquired if ordering_platform_host(m.menu_url) is None],
                website=website,
                failed=failed,
                report=report,
            ),
            *(
                (m, _menu_key(venue.gers_id, m.menu_url))
                for m in acquired
                if ordering_platform_host(m.menu_url) is not None
            ),
        ]
    )
    for menu, key in assignments:
        worked |= _persist_menu(
            session,
            venue,
            menu,
            menu_key=key,
            source_url=registry_source_url or menu.menu_url,
            website=website,
            resolver=resolver,
            transition_at=transition_at,
            observed_at=observed_at,
            decided_at=decided_at,
            report=report,
            refresh=key in failed,
            place_area=place_area,
        )
    rediscovered = {key for _, key in assignments}
    for key, failure in sorted(failed.items()):
        if key not in rediscovered:
            _withdraw_menu(
                session,
                venue,
                key,
                failure,
                verifier=resolver.verifier,
                observed_at=observed_at,
                decided_at=decided_at,
                report=report,
                pages=_is_own_key(venue.gers_id, key),
            )
    # A retried key discovery did not re-acquire keeps needs_review with a marked
    # rejected check, unless the site's failure says nothing about its pages.
    if registry_source_url is None and page_verdict.reason_code in WITHDRAW_REASONS | {
        "menu_pdf_only"
    }:
        for key in retry_keys:
            if key not in rediscovered:
                _mark_withdrawn_retried(
                    session, key, page_verdict, verifier=resolver.verifier, observed_at=observed_at
                )
    # (ADR-0032 Amendment 1) the site's verdict when discovery acquired nothing: the caller
    # may try the venue's next website
    if registry_source_url is None and not acquired:
        return worked, page_verdict.reason_code
    return worked, None


def _withdrawn_pages_due(
    session: Session,
    venue: VenueToResolve,
    *,
    website: str,
    verifier: str,
    observed_at: datetime,
) -> list[str]:
    """The venue's rule-withdrawn ``<gers>|<path>`` keys of this website due a retry."""
    due: list[str] = []
    for key in _menu_keys(session, venue.gers_id):
        if key == venue.gers_id or not _is_own_key(venue.gers_id, key):
            continue
        saved = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=key)
        if (
            saved is not None
            and saved.state == "needs_review"
            and saved.payload.get("website") == website
            and _rule_withdrawn(session, key)
            and _reverify_due(session, key, saved, verifier=verifier, observed_at=observed_at)
        ):
            due.append(key)
    return due


def _persist_menu(
    session: Session,
    venue: VenueToResolve,
    menu: MenuUrlDiscovery,
    *,
    menu_key: str,
    source_url: str,
    website: str,
    resolver: MenuUrlResolver,
    transition_at: datetime | None,
    observed_at: datetime,
    decided_at: datetime,
    report: UrlDiscoveryReport,
    refresh: bool = False,
    place_area: PlaceArea | None = None,
) -> bool:
    """Persist one menu URL under its key: ``<gers>``, ``<gers>|<path>`` or ``<gers>|<host>``.

    Each key is checked on its own (ADR-0011 §7): a disputed key, or one held by
    an Organization outside this GERS lifecycle, is counted and kept as history
    without blocking the venue's other menu records. A key re-verification
    withdrew is re-assigned. ``refresh`` appends a Version even when unchanged
    (the key just failed its re-check and discovery verified it again). True if
    it wrote or crawled.
    """
    worked = False
    platform = ordering_platform_host(menu.menu_url)
    saved_menu = _saved_record(session, namespace=MENU_URL_NAMESPACE, external_key=menu_key)
    withdrawn = (
        saved_menu is not None
        and saved_menu.state == "needs_review"
        and _rule_withdrawn(session, menu_key)
    )
    if saved_menu is not None and saved_menu.state == "needs_review" and not withdrawn:
        report.needs_review += 1
        return worked
    remapping = (
        saved_menu is not None
        and not withdrawn
        and saved_menu.subject_id != venue.organization_subject_id
    )
    if (
        saved_menu is not None
        and remapping
        and (
            transition_at is None
            or not _predecessor_organization(session, venue, saved_menu.subject_id)
        )
    ):
        report.needs_review += 1
        return worked
    if transition_at is not None and (remapping or saved_menu is None):
        verified = resolver.verify_menu_attempt(
            menu.moved_to or website, menu.menu_url, not_before=transition_at
        )
        worked = True
        if isinstance(verified, CaptureFailure):
            record_capture_attempt(
                session,
                source_namespace=MENU_URL_NAMESPACE,
                source_kind="menu_url",
                source_url=menu.menu_url,
                fetched_at=verified.fetched_at,
                outcome=verified.outcome,
                reason_code=verified.reason_code,
            )
            report.menu_urls_absent += 1
            return worked
        if (
            verified.fetched_at < transition_at
            or ordering_platform_host(verified.menu_url) != platform
            or _place_failure(venue, verified, place_area, website) is not None
        ):
            report.menu_urls_absent += 1
            return worked
        verified = replace(verified, moved_to=menu.moved_to)
        if verified.moved_to is not None and moved_guard(venue, verified, website) is None:
            report.menu_urls_absent += 1
            return worked
        menu, source_url = verified, verified.menu_url
    menu_payload: dict[str, object] = {
        "menu_url": menu.menu_url,
        "signal": menu.signal,
        "website": website,
        "found_via": menu.found_via,
    }
    if platform:
        menu_payload["platform"] = platform
    if menu.moved_to is not None:
        # (ADR-0010 Amendment 5) found on the moved website's new host; ``website`` stays
        # the venue's own (Overture) website, never the new host
        menu_payload["moved_from"] = website
        menu_payload["moved_to"] = menu.moved_to
        menu_payload["moved_guard"] = moved_guard(venue, menu, website)
    if menu.signal != "registry":  # a registry menu is never re-verified (D3.2)
        menu_payload["verifier"] = resolver.verifier
        menu_payload = _checked(menu_payload, place_area)
        if not platform:
            menu_payload["pages"] = PAGES_VERSION
    menu_payload = _with_fetch_notes(menu_payload, menu)
    menu_outcome = _persist_and_assign(
        session,
        saved=saved_menu,
        observation=_observation(
            namespace=MENU_URL_NAMESPACE,
            kind="menu_url",
            external_key=menu_key,
            payload=menu_payload,
            locator="$.menu_url",
            source_url=source_url,
            capture_hash=menu.content_hash,
            fetched_at=menu.fetched_at,
            observed_at=observed_at,
        ),
        to_subject_id=venue.organization_subject_id,
        method=f"menu-url-{menu.signal}",
        allow_remap=remapping,
        decided_at=decided_at,
        refresh=refresh,
        reassign=withdrawn,
    )
    if menu_outcome == "needs_review":
        report.needs_review += 1
    elif menu_outcome == "assigned":
        report.menu_urls_found += 1
    elif menu_outcome == "updated":
        report.menu_urls_updated += 1
    else:
        report.menu_urls_reused += 1
    return worked or menu_outcome != "unchanged"


def resolve_urls(
    session: Session,
    *,
    resolver: MenuUrlResolver,
    registry: dict[str, RegistryEntry],
    decided_at: datetime,
    observed_at: datetime,
    limit: int | None = None,
    batch_size: int = 100,
    on_batch: Callable[[], None] | None = None,
    place_area: PlaceArea | None = None,
    venue_ids: Collection[int] | None = None,
    ignore_cooldown: bool = False,
) -> UrlDiscoveryReport:
    """Resolve website + menu-URL for current venues. Flushes; caller commits.

    ``limit`` caps the venues that need work (a write or a crawl); venues whose
    records are current and unchanged are skipped without counting, so chunked
    runs advance. ``on_batch`` (the CLI passes ``session.commit``) runs after
    every ``batch_size`` venues, bounding what one crash can lose.

    The registry is keyed by host, so it can override or augment a venue that
    Overture already gives a website for; supplying a website to a venue Overture
    has none for is a later unit (it needs a name/Subject key, not a host).

    ``place_area`` turns on the place check ``place-v4`` (ADR-0015 Amendments 2 and 4,
    ADR-0025 D2′; :func:`apps.discovery.place_check.load_place_area`).

    ``venue_ids`` (Establishment subject ids) limits the run to those venues, e.g. one
    measured slice; the others are not counted. ``ignore_cooldown`` crawls them whatever
    the age of their last failure (ADR-0010 Amendment 7; :func:`_resolve_venue`).
    """
    from apps.discovery.lifecycle import lock_lifecycle

    lock_lifecycle(session)
    report = UrlDiscoveryReport()
    worked = 0
    for venue in iter_venues_to_resolve(session, page_size=batch_size):
        if limit is not None and worked >= limit:
            break
        if venue_ids is not None and venue.establishment_subject_id not in venue_ids:
            continue
        report.venues += 1
        if _resolve_venue(
            session,
            venue,
            resolver=resolver,
            registry=registry,
            decided_at=decided_at,
            observed_at=observed_at,
            report=report,
            place_area=place_area,
            ignore_cooldown=ignore_cooldown,
        ):
            worked += 1
        if on_batch is not None and report.venues % batch_size == 0:
            on_batch()
            lock_lifecycle(session)
    return report
