"""Secondary websites for catalog venues (ADR-0032 Amendment 1).

Pure tests cover the fallback rule, URL variants, the venue list, the catalog
match decisions and the API contract. Database tests (strict in CI) run
``resolve_urls`` with a fake resolver: each fallback trigger and each
non-trigger, the no-website and dead-domain fall-through, a same-host branch
path after ``no_menu_found``, and the persist/assign idempotency of the leads
ingest function.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import duckdb
import pytest
from sqlalchemy import func, select

from apps.discovery.leads.bronze import (
    FSQ_LOCATOR,
    NAMESPACES,
    OSM_LOCATOR,
    bronze_observation,
)
from apps.discovery.leads.catalog import (
    FSQ_RELEASE_URL,
    MATCH_METHOD,
    CatalogVenue,
    assign_catalog,
    match_catalog,
    snapshot,
)
from apps.discovery.leads.ingest import persist_and_assign
from apps.discovery.leads.match import Candidate
from apps.discovery.leads.text import parse_address
from apps.discovery.overture import OverturePoi
from apps.discovery.pipeline import run_discovery
from apps.discovery.resolve_urls import parse_venue_list, venue_ids_from_list
from apps.discovery.url_pipeline import (
    MENU_URL_NAMESPACE,
    SECONDARY_WEBSITE_ORIGINS,
    WEBSITE_NAMESPACE,
    UrlDiscoveryReport,
    _secondary_website,
    _without_tracking,
    moves_on,
    resolve_urls,
    website_identity,
)
from apps.discovery.web_client import CaptureFailure, MenuUrlDiscovery
from packages.helios_core.identity.commands import DecisionMetadata, unassign_source_record
from packages.helios_core.identity.models import (
    CurrentResolution,
    Establishment,
    ResolutionEvent,
)
from packages.helios_core.provenance.contracts import record_capture_attempt
from packages.helios_core.provenance.models import Source, SourceRecord, SourceRecordVersion

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_NOW = datetime.now(UTC)
_FSQ_URL = FSQ_RELEASE_URL.format(dt="2026-11-17")
_OSM_URL = "https://download.geofabrik.de/north-america/us/texas-261201.osm.pbf"
_SNAPSHOT = datetime(2026, 11, 17, tzinfo=UTC)


# --- pure ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    ["dns_unresolved", "redirect_refused", "social_link", "http_404", "robots_unavailable"],
)
def test_wrong_link_verdicts_move_on_to_any_later_website(reason: str) -> None:
    assert moves_on(reason, "https://a.example/", "https://b.example/")


@pytest.mark.parametrize(
    "reason",
    [
        "http_403",
        "http_429",
        "http_503",
        "network_error",
        "robots_disallowed",
        "non_public_host",
        "wrong_place",
        "menu_pdf_only",
        None,
    ],
)
def test_the_sites_own_state_keeps_the_website(reason: str | None) -> None:
    assert not moves_on(reason, "https://a.example/", "https://a.example/locations/x")


def test_no_menu_found_moves_on_only_to_a_branch_path_on_the_same_host() -> None:
    failed = "https://brand.example/"
    assert moves_on("no_menu_found", failed, "https://www.brand.example/locations/tx/12")
    assert not moves_on("no_menu_found", failed, "https://other.example/locations/tx/12")
    assert not moves_on("no_menu_found", failed, "https://brand.example/")
    assert not moves_on("no_menu_found", failed, "http://brand.example/?utm_source=fsq")


def test_url_variants_are_one_website() -> None:
    base = website_identity("https://www.casa.example/")
    for variant in (
        "http://casa.example",
        "https://casa.example/?utm_source=foursquare&utm_medium=x",
        "https://www.casa.example/?y_source=1_MTIz",
    ):
        assert website_identity(variant) == base
    assert website_identity("https://casa.example/?page=menu") != base
    assert website_identity("https://casa.example/pflugerville") != base


def test_tracking_parameters_are_dropped_and_others_kept_in_order() -> None:
    assert _without_tracking("https://a.example/?b=2&utm_source=x&a=1&y_source=z") == (
        "https://a.example/?b=2&a=1"
    )
    assert _without_tracking("https://a.example/menu") == "https://a.example/menu"


def test_secondary_website_reads_the_staging_fields() -> None:
    assert _secondary_website("foursquare-os-places", {"website": "http://x.example"}) == (
        "http://x.example",
        "$.website",
    )
    assert _secondary_website("foursquare-os-places", {"website": None}) is None
    tags = {"brand:website": "https://brand.example", "contact:website": "https://c.example"}
    assert _secondary_website("openstreetmap", {"tags": tags}) == (
        "https://c.example",
        "$.tags['contact:website']",
    )
    assert _secondary_website("openstreetmap", {"tags": {"name": "x"}}) is None


def test_secondary_namespaces_match_the_leads_namespaces() -> None:
    assert list(SECONDARY_WEBSITE_ORIGINS) == [NAMESPACES["fsq"][0], NAMESPACES["osm"][0]]


def test_venue_list_takes_ids_and_gers_ids() -> None:
    ids, gers = parse_venue_list("12618\n\n# Pflugerville\n 25395 # A Touch by Tonya\nabc-def\n")
    assert ids == {12618, 25395}
    assert gers == {"abc-def"}


def test_snapshot_dates_and_release_endpoints() -> None:
    manifest = {
        "fsq": {"inputs": [{"path": "/x/fsq-os-places/release/dt=2026-11-17/places/p.parquet"}]},
        "osm": {"inputs": [{"path": "/x/var/Data/texas-261201.osm.pbf"}]},
    }
    assert snapshot(manifest, "fsq") == (_SNAPSHOT, _FSQ_URL)
    assert snapshot(manifest, "osm") == (datetime(2026, 12, 1, tzinfo=UTC), _OSM_URL)


def _cand(source: str, key: str, name: str, lat: float, lon: float, **kw: Any) -> Candidate:
    address = kw.pop("address", "")
    return Candidate(source, key, name, address, parse_address(address, ""), lat, lon, **kw)


def _venue(venue_id: int, name: str, lat: float, lon: float) -> CatalogVenue:
    return CatalogVenue(venue_id, name, "1 Main St, Pflugerville, TX, 78660", lat, lon)


def test_match_decisions() -> None:
    lat, lon = 30.4400, -97.6200
    near = 0.0003  # ~30 m
    venues = [
        _venue(1, "Casa Garcias", lat, lon),
        _venue(2, "Iron Fish", lat + 0.01, lon),
        _venue(3, "Tropical Curry", lat + 0.02, lon),
        _venue(4, "Tropical Curry", lat + 0.02, lon + near),
    ]
    candidates = [
        # venue 1: one open Foursquare record and a closed duplicate; one OSM record
        _cand("fsq", "f1", "Casa Garcia's", lat, lon + near, website="https://casa.example"),
        _cand("fsq", "f1-old", "Casa Garcias", lat, lon, closed=True, closed_reason="x"),
        _cand("osm", "node/1", "Casa Garcias", lat + near, lon, website="https://casa.example"),
        # venue 2: two open Foursquare records -> neither
        _cand("fsq", "f2a", "Iron Fish", lat + 0.01, lon + near),
        _cand("fsq", "f2b", "Iron Fish", lat + 0.01, lon - near),
        # venues 3 and 4: one record strong for both -> neither
        _cand("fsq", "f3", "Tropical Curry", lat + 0.02, lon + near / 2),
        # far away: not strong
        _cand("fsq", "f9", "Casa Garcias", lat + 0.5, lon),
    ]
    rows = match_catalog(venues, candidates)
    got = {(r["venue_id"], r["external_key"]): r["decision"] for r in rows}
    assert got == {
        ("1", "f1"): "assign",
        ("1", "f1-old"): "closed_record",
        ("1", "node/1"): "assign",
        ("2", "f2a"): "ambiguous_venue",
        ("2", "f2b"): "ambiguous_venue",
        ("3", "f3"): "ambiguous_record",
        ("4", "f3"): "ambiguous_record",
    }
    casa = next(r for r in rows if r["external_key"] == "f1")
    assert casa["namespace"] == "foursquare-os-places"
    assert casa["rule"] == "within_75m"
    assert casa["website"] == "https://casa.example"


def test_no_api_schema_or_read_path_carries_a_website() -> None:
    """The API serves no website, so no openstreetmap-origin website can reach it.

    A served menu URL is the fetched page's Capture endpoint (ADR-0008 Amendment 4),
    never the website-resolution payload. This fails if a response schema gains a
    website field or the API/Gold read code reads the website or lead namespaces.
    """
    from apps.api.main import app

    def keys(node: object) -> list[str]:
        if isinstance(node, dict):
            return [str(k) for k in node] + [k for v in node.values() for k in keys(v)]
        if isinstance(node, list):
            return [k for v in node for k in keys(v)]
        return []

    schema = app.openapi()
    assert not [k for k in keys(schema) if "website" in k.lower()]
    root = Path(__file__).resolve().parent.parent
    sources = [*root.glob("apps/api/**/*.py"), *root.glob("packages/helios_core/gold/**/*.py")]
    assert sources
    for path in sources:
        source = path.read_text(encoding="utf-8")
        for name in (WEBSITE_NAMESPACE, *SECONDARY_WEBSITE_ORIGINS, "WEBSITE_NAMESPACE"):
            assert name not in source, f"{path} reads {name}"


# --- database: resolver --------------------------------------------------------


class _Sites:
    """A resolver whose sites answer from a map: a menu URL or a failure."""

    verifier = "s4-v1"

    def __init__(self, sites: dict[str, str | CaptureFailure]) -> None:
        self.sites = sites
        self.calls: list[str] = []

    def discover_menu_attempt(
        self, website: str, *, address: str | None = None
    ) -> tuple[MenuUrlDiscovery, ...] | CaptureFailure:
        self.calls.append(website)
        outcome = self.sites.get(website, CaptureFailure("failed", "no_menu_found", _NOW))
        if isinstance(outcome, CaptureFailure):
            return outcome
        return (MenuUrlDiscovery(outcome, "crawled", _NOW, "sha256:fixture-page"),)

    def verify_menu_attempt(
        self, website: str, menu_url: str, *, not_before: datetime
    ) -> MenuUrlDiscovery | CaptureFailure:
        found = self.discover_menu_attempt(website)
        return found if isinstance(found, CaptureFailure) else found[0]


def _seed(session: Session, *websites: str) -> tuple[int, int, str]:
    """A current venue with these Overture websites: (establishment, organization, GERS id)."""
    gers = f"p842-{uuid4().hex}"
    name = f"Venue {gers[-6:]}"
    raw = {"id": gers, "name": name, "websites": list(websites)}
    run_discovery(
        session,
        [
            OverturePoi(
                gers_id=gers,
                name=name,
                primary_category="restaurant",
                alternate_categories=(),
                websites=websites,
                address=f"{name} address",
                latitude=30.44,
                longitude=-97.62,
                confidence=0.9,
                raw=raw,
            )
        ],
        decided_at=_NOW,
        observed_at=_NOW,
        release="s3://overturemaps-us-west-2/release/2026-01-01.0/theme=places/type=place/*",
    )
    est = session.scalar(
        select(CurrentResolution.subject_id)
        .join(SourceRecord, SourceRecord.id == CurrentResolution.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == "overture", SourceRecord.external_key == gers)
    )
    assert est is not None
    org = session.scalar(
        select(Establishment.organization_subject_id).where(Establishment.subject_id == est)
    )
    assert org is not None
    return est, org, gers


def _fsq(session: Session, venue: int, website: str | None, key: str | None = None) -> str:
    key = key or f"fsq-{uuid4().hex[:12]}"
    payload = {"fsq_place_id": key, "name": "Venue", "address": "1 Main St", "website": website}
    obs = bronze_observation("fsq", key, payload, _SNAPSHOT, FSQ_LOCATOR, _FSQ_URL)
    assert (
        persist_and_assign(session, obs, subject_id=venue, method=MATCH_METHOD, decided_at=_NOW)
        == "assigned"
    )
    return key


def _osm(session: Session, venue: int, website: str) -> str:
    key = f"node/{uuid4().int % 10**9}"
    payload = {"osm_ref": key, "tags": {"name": "Venue", "website": website}}
    obs = bronze_observation("osm", key, payload, _SNAPSHOT, OSM_LOCATOR, _OSM_URL)
    persist_and_assign(session, obs, subject_id=venue, method=MATCH_METHOD, decided_at=_NOW)
    return key


def _resolve(session: Session, sites: _Sites, *venues: int) -> UrlDiscoveryReport:
    return resolve_urls(
        session,
        resolver=sites,
        registry={},
        decided_at=_NOW,
        observed_at=_NOW,
        venue_ids=set(venues),
    )


def _latest(session: Session, namespace: str, key: str) -> tuple[str | None, dict[str, Any]]:
    row = session.execute(
        select(CurrentResolution.state, SourceRecordVersion.source_payload)
        .select_from(SourceRecord)
        .join(Source, Source.id == SourceRecord.source_id)
        .join(CurrentResolution, CurrentResolution.source_record_id == SourceRecord.id)
        .join(SourceRecordVersion, SourceRecordVersion.source_record_id == SourceRecord.id)
        .where(Source.namespace == namespace, SourceRecord.external_key == key)
        .order_by(SourceRecordVersion.observed_at.desc(), SourceRecordVersion.id.desc())
        .limit(1)
    ).one_or_none()
    return (None, {}) if row is None else (row[0], row[1])


def _versions(session: Session, namespace: str, key: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(SourceRecordVersion)
            .join(SourceRecord, SourceRecord.id == SourceRecordVersion.source_record_id)
            .join(Source, Source.id == SourceRecord.source_id)
            .where(Source.namespace == namespace, SourceRecord.external_key == key)
        )
        or 0
    )


def _first_method(session: Session, key: str) -> str | None:
    return session.scalar(
        select(ResolutionEvent.method)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(
            Source.namespace == WEBSITE_NAMESPACE,
            SourceRecord.external_key == key,
            ResolutionEvent.operation == "assign",
        )
        .order_by(ResolutionEvent.id)
        .limit(1)
    )


_DEAD = "https://dead.example/"
_FSQ_SITE = "https://fsq.example/"
_FSQ_MENU = "https://fsq.example/menu"


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("failed", "dns_unresolved"),
        ("skipped", "redirect_refused"),
        ("skipped", "social_link"),
        ("failed", "http_404"),
        ("skipped", "robots_unavailable"),
    ],
)
def test_a_wrong_link_falls_through_to_the_foursquare_website(
    session: Session, outcome: Any, reason: str
) -> None:
    est, org, gers = _seed(session, _DEAD)
    fsq = _fsq(session, est, "http://www.fsq.example/?utm_source=foursquare")
    seed = "http://www.fsq.example/"  # tracking parameters dropped, the rest as the source has it
    sites = _Sites({_DEAD: CaptureFailure(outcome, reason, _NOW), seed: _FSQ_MENU})

    report = _resolve(session, sites, est)

    assert sites.calls == [_DEAD, seed]
    assert report.website_fallbacks == 1
    assert report.menu_urls_found == 1
    state, menu = _latest(session, MENU_URL_NAMESPACE, gers)
    assert state == "resolved"
    assert menu["menu_url"] == _FSQ_MENU
    assert menu["website"] == seed
    _, website = _latest(session, WEBSITE_NAMESPACE, gers)
    assert website["origin"] == "foursquare"
    assert website["website"] == seed
    assert website["derived_from"] == {
        "namespace": "foursquare-os-places",
        "external_key": fsq,
        "locator": "$.website",
    }


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ("failed", "http_403"),
        ("failed", "http_429"),
        ("failed", "http_503"),
        ("failed", "network_error"),
        ("skipped", "robots_disallowed"),
        ("failed", "no_menu_found"),
    ],
)
def test_the_sites_own_state_does_not_fall_through(
    session: Session, outcome: Any, reason: str
) -> None:
    est, _, gers = _seed(session, _DEAD)
    _fsq(session, est, _FSQ_SITE)
    sites = _Sites({_DEAD: CaptureFailure(outcome, reason, _NOW), _FSQ_SITE: _FSQ_MENU})

    report = _resolve(session, sites, est)

    assert sites.calls == [_DEAD]
    assert report.website_fallbacks == 0
    assert _latest(session, MENU_URL_NAMESPACE, gers) == (None, {})
    assert _latest(session, WEBSITE_NAMESPACE, gers)[1]["origin"] == "overture"


def test_no_menu_found_tries_a_branch_path_on_the_same_host(session: Session) -> None:
    root, branch = "https://brand.example/", "https://brand.example/locations/pflugerville"
    est, _, gers = _seed(session, root)
    _fsq(session, est, "https://other.example/")
    _osm(session, est, branch)
    sites = _Sites({branch: "https://brand.example/locations/pflugerville/menu"})

    _resolve(session, sites, est)

    assert sites.calls == [root, branch]  # the other host is skipped
    _, website = _latest(session, WEBSITE_NAMESPACE, gers)
    assert website["origin"] == "openstreetmap"
    assert website["derived_from"]["locator"] == "$.tags['website']"
    assert _latest(session, MENU_URL_NAMESPACE, gers)[0] == "resolved"


def test_a_venue_without_a_website_uses_the_foursquare_one(session: Session) -> None:
    est, _, gers = _seed(session)
    _fsq(session, est, _FSQ_SITE)
    sites = _Sites({_FSQ_SITE: _FSQ_MENU})

    report = _resolve(session, sites, est)

    assert sites.calls == [_FSQ_SITE]
    assert report.without_website == 0
    assert _first_method(session, gers) == "website-foursquare"
    assert _latest(session, MENU_URL_NAMESPACE, gers)[1]["menu_url"] == _FSQ_MENU


def test_a_venue_whose_sources_have_no_website_stays_without(session: Session) -> None:
    est, _, _ = _seed(session)
    _fsq(session, est, None)
    sites = _Sites({})

    report = _resolve(session, sites, est)

    assert sites.calls == []
    assert report.without_website == 1


def test_a_known_dead_domain_is_not_crawled_again(session: Session) -> None:
    est, _, gers = _seed(session, _DEAD)
    _fsq(session, est, _FSQ_SITE)
    record_capture_attempt(
        session,
        source_namespace=MENU_URL_NAMESPACE,
        source_kind="menu_url",
        source_url=_DEAD,
        fetched_at=_NOW - timedelta(days=60),
        outcome="failed",
        reason_code="dns_unresolved",
    )
    sites = _Sites({_FSQ_SITE: _FSQ_MENU})

    report = _resolve(session, sites, est)

    assert sites.calls == [_FSQ_SITE]
    assert report.dns_unresolved_skipped == 1
    assert report.website_fallbacks == 1
    assert _first_method(session, gers) == "website-foursquare"


@pytest.mark.parametrize(("days", "recrawled"), [(1, False), (30, True)])
def test_a_wrong_link_is_recrawled_only_after_its_cooldown(
    session: Session, days: int, recrawled: bool
) -> None:
    est, _, _ = _seed(session, _DEAD)
    _fsq(session, est, _FSQ_SITE)
    record_capture_attempt(
        session,
        source_namespace=MENU_URL_NAMESPACE,
        source_kind="menu_url",
        source_url=_DEAD,
        fetched_at=_NOW - timedelta(days=days),
        outcome="skipped",
        reason_code="redirect_refused",
    )
    sites = _Sites(
        {_DEAD: CaptureFailure("skipped", "redirect_refused", _NOW), _FSQ_SITE: _FSQ_MENU}
    )

    _resolve(session, sites, est)

    assert sites.calls == ([_DEAD, _FSQ_SITE] if recrawled else [_FSQ_SITE])


def test_a_rerun_reuses_the_secondary_menu_without_new_versions(session: Session) -> None:
    est, _, gers = _seed(session, _DEAD)
    _fsq(session, est, _FSQ_SITE)
    sites = _Sites({_DEAD: CaptureFailure("failed", "dns_unresolved", _NOW), _FSQ_SITE: _FSQ_MENU})
    _resolve(session, sites, est)
    versions = _versions(session, WEBSITE_NAMESPACE, gers)
    sites.calls.clear()

    report = _resolve(session, sites, est)

    assert sites.calls == []
    assert report.menu_urls_reused == 1
    assert _versions(session, WEBSITE_NAMESPACE, gers) == versions


def test_a_url_variant_is_not_tried_twice_and_foursquare_comes_before_osm(
    session: Session,
) -> None:
    est, _, gers = _seed(session, "https://www.v.example/")
    _fsq(session, est, "http://v.example/?utm_source=x&y_source=1")
    _osm(session, est, "https://osm-seed.example/")
    sites = _Sites(
        {
            "https://www.v.example/": CaptureFailure("failed", "dns_unresolved", _NOW),
            "https://osm-seed.example/": "https://osm-seed.example/our-menu",
        }
    )

    _resolve(session, sites, est)

    assert sites.calls == ["https://www.v.example/", "https://osm-seed.example/"]
    assert _latest(session, WEBSITE_NAMESPACE, gers)[1]["origin"] == "openstreetmap"


def test_the_venue_list_limits_the_run(session: Session) -> None:
    one, _, _ = _seed(session, "https://one.example/")
    _, _, two_gers = _seed(session, "https://two.example/")
    sites = _Sites({})

    report = _resolve(session, sites, one)

    assert sites.calls == ["https://one.example/"]
    assert report.venues == 1
    assert _latest(session, WEBSITE_NAMESPACE, two_gers) == (None, {})


def test_the_venue_list_resolves_gers_ids(session: Session) -> None:
    one, _, gers = _seed(session, "https://one.example/")
    assert venue_ids_from_list(session, f"{gers}\n42\n") == {one, 42}
    with pytest.raises(SystemExit, match="not-a-venue"):
        venue_ids_from_list(session, "not-a-venue\n")


# --- database: persist and assign ----------------------------------------------


def test_persist_and_assign_is_idempotent(session: Session) -> None:
    est, _, _ = _seed(session)
    other, _, _ = _seed(session)
    key = f"fsq-{uuid4().hex[:12]}"
    payload = {"fsq_place_id": key, "name": "Venue", "address": "1 Main St", "website": None}
    obs = bronze_observation("fsq", key, payload, _SNAPSHOT, FSQ_LOCATOR, _FSQ_URL)

    def run(subject: int) -> str:
        return persist_and_assign(
            session, obs, subject_id=subject, method=MATCH_METHOD, decided_at=_NOW
        )

    assert run(est) == "assigned"
    assert run(est) == "unchanged"
    assert run(other) == "other_subject"
    assert _versions(session, "foursquare-os-places", key) == 1
    events = session.scalars(
        select(ResolutionEvent)
        .join(SourceRecord, SourceRecord.id == ResolutionEvent.source_record_id)
        .join(Source, Source.id == SourceRecord.source_id)
        .where(Source.namespace == "foursquare-os-places", SourceRecord.external_key == key)
    ).all()
    assert [(e.operation, e.to_subject_id, e.actor_class, e.method) for e in events] == [
        ("open", None, "rule", "deterministic-admission"),
        ("assign", est, "rule", MATCH_METHOD),
    ]
    record = events[0].source_record_id
    unassign_source_record(
        session,
        source_record_id=record,
        from_subject_id=est,
        decision=DecisionMetadata(
            confidence=events[0].confidence,
            method="reviewer",
            method_version="1",
            actor_class="human",
            decided_at=_NOW,
            effective_at=_NOW,
        ),
        evidence_ids=_evidence(session, record),
    )
    assert run(est) == "needs_review"


def _evidence(session: Session, record_id: int) -> list[int]:
    from packages.helios_core.provenance.models import Evidence

    return list(
        session.scalars(
            select(Evidence.id)
            .join(SourceRecordVersion, SourceRecordVersion.id == Evidence.source_record_version_id)
            .where(SourceRecordVersion.source_record_id == record_id)
        )
    )


def _staged(tmp_path: Path, fsq: list[dict[str, Any]], osm: list[dict[str, Any]]) -> Path:
    staged = tmp_path / "staged"
    staged.mkdir()
    con = duckdb.connect()
    for name, rows in (("fsq", fsq), ("osm", osm)):
        lines = tmp_path / f"{name}.jsonl"
        lines.write_text("".join(json.dumps(r) + "\n" for r in rows))
        con.execute(
            f"COPY (SELECT * FROM read_json_auto('{lines}')) TO '{staged / name}.parquet' "
            "(FORMAT parquet)"
        )
    return staged


def test_assign_catalog_persists_and_assigns_the_assign_rows(
    session: Session, tmp_path: Path
) -> None:
    est, _, _ = _seed(session)
    fsq_key, osm_key = f"fsq-{uuid4().hex[:12]}", f"way/{uuid4().int % 10**9}"
    staged = _staged(
        tmp_path,
        [{"fsq_place_id": fsq_key, "name": "Venue", "address": "1 Main", "website": _FSQ_SITE}],
        [
            {
                "osm_ref": osm_key,
                "osm_type": "way",
                "osm_id": 1,
                "latitude": 30.44,
                "longitude": -97.62,
                "is_area": True,
                "tags_json": json.dumps({"name": "Venue", "website": "https://o.example"}),
            }
        ],
    )
    manifest = {
        "fsq": {"inputs": [{"path": "/x/release/dt=2026-11-17/places/p.parquet"}]},
        "osm": {"inputs": [{"path": "/x/texas-261201.osm.pbf"}]},
    }
    rows = [
        {"source": "fsq", "external_key": fsq_key, "venue_id": str(est), "decision": "assign"},
        {"source": "osm", "external_key": osm_key, "venue_id": str(est), "decision": "assign"},
        {"source": "fsq", "external_key": "absent", "venue_id": str(est), "decision": "assign"},
        {"source": "fsq", "external_key": fsq_key, "venue_id": str(est), "decision": "x"},
    ]

    def run() -> dict[str, int]:
        return assign_catalog(session, rows, staged=staged, manifest=manifest, decided_at=_NOW)

    assert run() == {"assigned": 2, "record_not_staged": 1}
    assert run() == {"record_not_staged": 1, "unchanged": 2}
    state, payload = _latest(session, "openstreetmap", osm_key)
    assert state == "resolved"
    assert payload["tags"]["website"] == "https://o.example"
