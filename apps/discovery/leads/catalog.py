"""Match catalog venues to staged Foursquare/OSM records, then assign them (ADR-0032 Am 1).

``match-catalog`` reads the target database's current Establishments in a READ ONLY
transaction and the staged ``fsq.parquet``/``osm.parquet``, applies the base §2 strong
rule (name >= 0.85; an address match, inside the OSM area, or <= 75 m; chains <= 40 m),
and writes a reviewable CSV. It writes nothing to the database.

``assign-catalog`` reads that CSV (a reviewer may delete rows first), persists each
``assign`` row's record in its §1 namespace and assigns it to the venue
(:func:`apps.discovery.leads.ingest.persist_and_assign`). The resolver then tries the
record's website after the venue's own (``resolve_urls``).

Decisions in the CSV:

* ``assign``: the only open strong record of its source for the venue, and strong for
  no other venue.
* ``ambiguous_venue``: the venue has two or more open strong records from one source,
  so it gets none of them (Amendment 1 decision 1).
* ``ambiguous_record``: the record is strong for two or more venues; a record can
  resolve to one Subject only, so none gets it.
* ``closed_record``: the record is marked closed (Foursquare ``date_closed`` or a
  closed/doesn't-exist flag, OSM ``disused:``/``was:``), so its website is not a seed.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
from sqlalchemy import create_engine, select, text

from apps.discovery.leads.bronze import (
    FSQ_LOCATOR,
    NAMESPACES,
    OSM_LOCATOR,
    bronze_observation,
    fsq_payloads,
    osm_payloads,
)
from apps.discovery.leads.ingest import persist_and_assign
from apps.discovery.leads.match import (
    CHAIN_NEAR_M,
    NEAR_M,
    Candidate,
    Lead,
    PairScore,
    score_pair,
)
from apps.discovery.leads.review import (
    CandidateIndex,
    fsq_candidate,
    osm_candidate,
    with_chain_flags,
)
from apps.discovery.leads.stage import _CATALOG_SQL, sql_str
from apps.discovery.leads.text import parse_address
from packages.helios_core.identity.models import SubjectCurrentness
from packages.helios_core.identity.normalize import haversine_m

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from sqlalchemy.orm import Session

SOURCES = ("fsq", "osm")
MATCH_METHOD = "leads-catalog-strong-match"
# The Foursquare OS Places release prefix (the bucket's layout, which the local copy
# under var/Data mirrors) and the Geofabrik directory of the dated Texas extract.
FSQ_RELEASE_URL = "s3://fsq-os-places-us-east-1/release/dt={dt}/places/parquet/"
MATCH_FIELDS = (
    "venue_id",
    "venue_name",
    "venue_address",
    "venue_website",
    "source",
    "namespace",
    "external_key",
    "source_name",
    "source_address",
    "name_score",
    "distance_m",
    "rule",
    "chain",
    "website",
    "closed_reason",
    "decision",
    "evidence",
)


@dataclass(frozen=True, slots=True)
class CatalogVenue:
    venue_id: int
    name: str
    address: str
    lat: float | None
    lon: float | None
    website: str = ""


# The resolver's current website per GERS key (reviewer context in the CSV). The record
# is assigned to the venue's Organization, so the catalog query's Establishment join
# doesn't reach it.
_WEBSITES_SQL = """
SELECT DISTINCT ON (r.external_key) r.external_key, v.source_payload->>'website'
FROM bronze.source_record r
JOIN bronze.source s ON s.id = r.source_id AND s.namespace = 'website-resolution'
JOIN bronze.source_record_version v ON v.source_record_id = r.id
ORDER BY r.external_key, v.observed_at DESC, v.id DESC
"""


def read_catalog(database_url: str) -> list[CatalogVenue]:
    """The current Establishments, read in a READ ONLY transaction (the leads catalog query)."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = [dict(r._mapping) for r in conn.execute(text(_CATALOG_SQL))]
            websites = dict(conn.execute(text(_WEBSITES_SQL)).tuples().all())
    finally:
        engine.dispose()
    return [
        CatalogVenue(
            int(r["venue_id"]),
            r["name"] or "",
            r["address"] or "",
            r["latitude"],
            r["longitude"],
            next(
                (websites[g] for g in (r["gers_ids"] or "").split(";") if websites.get(g)),
                "",
            ),
        )
        for r in rows
        if r["catalog_status"] == "current"
    ]


def _lead(venue: CatalogVenue) -> Lead:
    zmatch = re.search(r"(\d{5})(?:-\d{4})?\s*$", venue.address)
    return Lead(
        str(venue.venue_id),
        venue.name,
        venue.address,
        parse_address(venue.address.split(",")[0], zmatch.group(1) if zmatch else ""),
        venue.lat,
        venue.lon,
    )


def _rule(pair: PairScore) -> str:
    if pair.address_match:
        return "address"
    if pair.in_area:
        return "inside_osm_area"
    return f"within_{int(CHAIN_NEAR_M if pair.candidate.chain else NEAR_M)}m"


def _row(venue: CatalogVenue, pair: PairScore, decision: str) -> dict[str, str]:
    c = pair.candidate
    return {
        "venue_id": str(venue.venue_id),
        "venue_name": venue.name,
        "venue_address": venue.address,
        "venue_website": venue.website,
        "source": c.source,
        "namespace": NAMESPACES[c.source][0],
        "external_key": c.source_id,
        "source_name": c.name,
        "source_address": c.address_raw,
        "name_score": f"{pair.name_sim:.2f}",
        "distance_m": "" if pair.distance_m is None else f"{pair.distance_m:.0f}",
        "rule": _rule(pair),
        "chain": "yes" if c.chain else "",
        "website": c.website,
        "closed_reason": c.closed_reason,
        "decision": decision,
        "evidence": pair.evidence(),
    }


def _could_be_strong(lead: Lead, cand: Candidate) -> bool:
    """A cheap pre-filter: a strong pair needs a shared house number (for an address
    match), an OSM area (to contain the venue) or <= 75 m; :func:`score_pair` decides."""
    if lead.address.number and lead.address.number == cand.address.number:
        return True
    if cand.rings:
        return True
    if lead.lat is None or lead.lon is None or cand.lat is None or cand.lon is None:
        return False
    return haversine_m(lead.lat, lead.lon, cand.lat, cand.lon) <= NEAR_M


def match_catalog(
    venues: Iterable[CatalogVenue], candidates: Iterable[Candidate]
) -> list[dict[str, str]]:
    """Every strong (venue, Foursquare/OSM record) pair with its decision (module docstring).

    ``candidates`` carry their chain flags (:func:`with_chain_flags`).
    """
    index = CandidateIndex(c for c in candidates if c.source in SOURCES)
    pending: list[tuple[CatalogVenue, PairScore, str]] = []
    for venue in venues:
        lead = _lead(venue)
        strong = sorted(
            (
                p
                for c in index.block(lead, near_only=True)
                if _could_be_strong(lead, c) and (p := score_pair(lead, c)).pair_class == "strong"
            ),
            key=lambda p: (p.candidate.source, -p.name_sim, p.candidate.source_id),
        )
        for source in SOURCES:
            mine = [p for p in strong if p.candidate.source == source]
            open_count = sum(not p.candidate.closed for p in mine)
            for pair in mine:
                if pair.candidate.closed:
                    decision = "closed_record"
                elif open_count > 1:
                    decision = "ambiguous_venue"
                else:
                    decision = "assign"
                pending.append((venue, pair, decision))
    claims = Counter(
        (p.candidate.source, p.candidate.source_id) for _, p, d in pending if d == "assign"
    )
    rows = [
        _row(
            venue,
            pair,
            "ambiguous_record"
            if decision == "assign"
            and claims[(pair.candidate.source, pair.candidate.source_id)] > 1
            else decision,
        )
        for venue, pair, decision in pending
    ]
    return sorted(rows, key=lambda r: (int(r["venue_id"]), r["source"], r["external_key"]))


def _staged_rows(con: duckdb.DuckDBPyConnection, staged: Path, source: str) -> list[dict[str, Any]]:
    cur = con.execute(f"SELECT * FROM read_parquet({sql_str(f'{staged}/{source}.parquet')})")
    cols = [d[0] for d in cur.description or []]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def check_staged(staged: Path, manifest: dict[str, Any]) -> None:
    """Each staged file is complete and has the row count its manifest records."""
    con = duckdb.connect()
    for source in SOURCES:
        entry = manifest.get(source, {})
        if entry.get("status") != "complete":
            raise SystemExit(f"staged {source} is not complete in manifest.json")
        path = staged / f"{source}.parquet"
        found = con.execute(f"SELECT count(*) FROM read_parquet({sql_str(path)})").fetchone()
        if found is None or found[0] != entry.get("rows"):
            raise SystemExit(
                f"{path}: {found[0] if found else 0} rows, manifest.json says {entry.get('rows')}"
            )


def run_match_catalog(
    database_url: str, staged: Path, manifest: dict[str, Any], out: Path
) -> dict[str, Any]:
    """Write ``out`` (the match CSV) and return its counts; no database writes."""
    check_staged(staged, manifest)
    venues = read_catalog(database_url)
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    external = [fsq_candidate(r) for r in _staged_rows(con, staged, "fsq")] + [
        osm_candidate(r) for r in _staged_rows(con, staged, "osm")
    ]
    # Chain counts take the current catalog venues as the leads review does.
    catalog = [
        Candidate("helios", str(v.venue_id), v.name, v.address, _lead(v).address, None, None)
        for v in venues
    ]
    candidates = [c for c in with_chain_flags(catalog + external) if c.source in SOURCES]
    rows = match_catalog(venues, candidates)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(MATCH_FIELDS))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(out)
    decisions = Counter(f"{r['source']}:{r['decision']}" for r in rows)
    assigned = [r for r in rows if r["decision"] == "assign"]
    return {
        "venues": len(venues),
        "pairs": dict(sorted(decisions.items())),
        "venues_with_assign": len({r["venue_id"] for r in assigned}),
        "assign_with_website": sum(bool(r["website"]) for r in assigned),
        "out": str(out),
    }


def snapshot(manifest: dict[str, Any], source: str) -> tuple[datetime, str]:
    """The staged source's snapshot date (``observed_at``) and release endpoint."""
    names = [str(i["path"]) for i in manifest[source]["inputs"]]
    if source == "fsq":
        found = next((m for n in names if (m := re.search(r"/dt=(\d{4}-\d{2}-\d{2})/", n))), None)
        if found is None:
            raise SystemExit("manifest.json names no Foursquare dt= release")
        day = date.fromisoformat(found.group(1))
        url = FSQ_RELEASE_URL.format(dt=day.isoformat())
    else:
        name = Path(names[0]).name
        found = re.fullmatch(r"[a-z-]+-(\d{2})(\d{2})(\d{2})\.osm\.pbf", name)
        if found is None:
            raise SystemExit(f"OSM extract name {name!r} has no Geofabrik YYMMDD date")
        day = date(2000 + int(found.group(1)), int(found.group(2)), int(found.group(3)))
        url = NAMESPACES["osm"][2].rsplit("/", 1)[0] + "/" + name
    return datetime(day.year, day.month, day.day, tzinfo=UTC), url


def assign_catalog(
    session: Session,
    rows: Iterable[dict[str, str]],
    *,
    staged: Path,
    manifest: dict[str, Any],
    decided_at: datetime,
    batch_size: int = 200,
    on_batch: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Persist and assign every ``assign`` row's record; returns outcome counts. Flushes."""
    wanted = [r for r in rows if r["decision"] == "assign"]
    con = duckdb.connect()
    payloads = {
        "fsq": fsq_payloads(
            con, staged, {r["external_key"] for r in wanted if r["source"] == "fsq"}
        ),
        "osm": osm_payloads(
            con, staged, {r["external_key"] for r in wanted if r["source"] == "osm"}
        ),
    }
    snapshots = {source: snapshot(manifest, source) for source in SOURCES}
    locators = {"fsq": FSQ_LOCATOR, "osm": OSM_LOCATOR}
    counts: Counter[str] = Counter()
    for n, row in enumerate(wanted, 1):
        source, key, venue_id = row["source"], row["external_key"], int(row["venue_id"])
        payload = payloads[source].get(key)
        if payload is None:
            counts["record_not_staged"] += 1
            continue
        current = session.scalar(
            select(SubjectCurrentness.is_current).where(SubjectCurrentness.subject_id == venue_id)
        )
        if current is not True:
            counts["venue_not_current"] += 1
            continue
        observed_at, source_url = snapshots[source]
        observation = bronze_observation(
            source, key, payload, observed_at, locators[source], source_url
        )
        counts[
            persist_and_assign(
                session,
                observation,
                subject_id=venue_id,
                method=MATCH_METHOD,
                decided_at=decided_at,
            )
        ] += 1
        if on_batch is not None and n % batch_size == 0:
            on_batch()
    return dict(sorted(counts.items()))
