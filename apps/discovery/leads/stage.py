"""Stage each lead source into one local parquet file, resumably.

Every source keeps its native identifiers and original fields; staging only
selects the metro bbox and adds parsed coordinates. A manifest records each
input's size and mtime so an unchanged source is not re-read, and a source
that is not ready (Foursquare still downloading) is recorded as ``incomplete``
and picked up by the next run.

The Helios catalog is read inside a READ ONLY transaction.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import duckdb
from sqlalchemy import create_engine, text

from apps.discovery.overture import MetroBbox

if TYPE_CHECKING:
    from pathlib import Path

MANIFEST = "manifest.json"


def sql_str(value: object) -> str:
    """A SQL string literal (single quotes doubled) for DuckDB paths and constants.

    DuckDB cannot bind ``COPY ... TO`` targets or table-function paths in every
    position, so paths are spliced as escaped literals; row data never is.
    """
    return "'" + str(value).replace("'", "''") + "'"


PARTIAL_SUFFIXES = (".tmp", ".part", ".partial", ".download", ".crdownload", ".incomplete")


@dataclass(frozen=True, slots=True)
class Inputs:
    """Input locations; defaults match the 2026-12-02 drop under ``var/Data``."""

    inspections: Path
    permits: Path
    overture: Path
    osm: Path
    fsq_release: Path
    fsq_expected_place_files: int = 100

    @classmethod
    def under(cls, data: Path) -> Inputs:
        return cls(
            inspections=data / "Food_Establishment_Inspection_Scores_20261202.csv",
            permits=data / "Mixed_Beverage_Tax_Permits_20261202.csv",
            overture=data / "overture-2026-11-18.0-austin-food.parquet",
            osm=data / "texas-261201.osm.pbf",
            fsq_release=data / "fsq-os-places" / "release" / "dt=2026-11-17",
        )


def _fingerprint(paths: list[Path]) -> list[dict[str, Any]]:
    return [
        {"path": str(p), "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
        for p in sorted(paths)
    ]


def load_manifest(work: Path) -> dict[str, Any]:
    path = work / "staged" / MANIFEST
    return json.loads(path.read_text()) if path.exists() else {}


def _save_manifest(work: Path, manifest: dict[str, Any]) -> None:
    path = work / "staged" / MANIFEST
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def _bbox_sql(bbox: MetroBbox, lat: str, lon: str) -> str:
    return (
        f"{lat} BETWEEN {bbox.lat_min} AND {bbox.lat_max} "
        f"AND {lon} BETWEEN {bbox.lon_min} AND {bbox.lon_max}"
    )


def _copy(con: duckdb.DuckDBPyConnection, select: str, out: Path) -> int:
    tmp = out.with_suffix(".parquet.tmp")
    con.execute(f"COPY ({select}) TO {sql_str(tmp)} (FORMAT parquet)")
    tmp.replace(out)
    count = con.execute(f"SELECT count(*) FROM read_parquet({sql_str(out)})").fetchone()
    return int(count[0]) if count else 0


# --- per-source readers ------------------------------------------------------


def stage_permits(con: duckdb.DuckDBPyConnection, src: Path, out: Path) -> int:
    """Texas Comptroller "Mixed Beverage Tax Permits" (data.texas.gov 8f4g-cpk9).

    Location key = Taxpayer Number + Location Number (documented as unique per
    location). Out of Business Date = "date the location stopped doing
    business"; Responsibility Begin Date = date the location opened its permit.
    Kept: Travis (227) and Williamson (246) county codes.
    """
    return _copy(
        con,
        f"""
        SELECT
            "Taxpayer Number" || '-' || "Location Number" AS location_key,
            "Taxpayer Number" AS taxpayer_number, "Location Number" AS location_number,
            "Location Name" AS name, "Location Address Number" AS address_number,
            "Location Address Text" AS address_text, "Location City" AS city,
            "Location State" AS state, "Location Zip Code" AS zip5, "Location ZIP +4" AS zip4,
            "Location County" AS county_code, "TABC Permit No." AS tabc_permit,
            "NAICS Code" AS naics, "Location Jurisdiction" AS inside_city_limits,
            "Sales" AS has_sales_tax_permit,
            strptime(nullif("Local City Annexation", ''), '%m/%d/%Y')::DATE AS city_annexation_date,
            strptime(nullif("Responsibility Begin Date", ''), '%m/%d/%Y')::DATE AS permit_begin_date,
            strptime(nullif("Out of Business Date", ''), '%m/%d/%Y')::DATE AS out_of_business_date
        FROM read_csv({sql_str(src)}, all_varchar = true)
        WHERE "Location County" IN ('227', '246')
        ORDER BY location_key
        """,
        out,
    )


def stage_overture(con: duckdb.DuckDBPyConnection, src: Path, out: Path) -> int:
    return _copy(
        con,
        f"""
        SELECT id AS gers_id, names."primary" AS name, brand.names."primary" AS brand_name,
            addresses[1].freeform AS street_line, addresses[1].locality AS locality,
            addresses[1].postcode AS postcode,
            (bbox.ymin + bbox.ymax) / 2 AS latitude, (bbox.xmin + bbox.xmax) / 2 AS longitude,
            websites, phones, socials, taxonomy."primary" AS category, basic_category,
            operating_status, confidence,
            list_transform(sources, s -> s.dataset) AS source_datasets
        FROM read_parquet({sql_str(src)})
        ORDER BY gers_id
        """,
        out,
    )


_OSM_AMENITY = (
    "restaurant",
    "fast_food",
    "cafe",
    "bar",
    "pub",
    "food_court",
    "ice_cream",
    "biergarten",
    "nightclub",
    "canteen",
    "marketplace",
    "fuel",
)
_OSM_SHOP = (
    "supermarket",
    "convenience",
    "bakery",
    "deli",
    "butcher",
    "coffee",
    "tea",
    "confectionery",
    "pastry",
    "alcohol",
    "beverages",
    "greengrocer",
    "seafood",
    "ice_cream",
    "wine",
    "chocolate",
    "cheese",
    "frozen_food",
    "health_food",
    "kiosk",
    "food",
    "department_store",
    "wholesale",
)


def stage_osm(con: duckdb.DuckDBPyConnection, src: Path, out: Path, bbox: MetroBbox) -> int:
    """Named food-related OSM nodes, ways and multipolygon relations.

    Areas (closed ways, multipolygon relations) get a centroid from their node
    refs and keep their outer ring(s) as ``rings`` ([[lon, lat], ...]) so a lead
    point can be tested for containment. Requires DuckDB's ``spatial`` extension
    (``ST_ReadOSM``) for this step only.
    """
    con.execute("INSTALL spatial; LOAD spatial;")
    amen = ", ".join(f"{sql_str(a)}" for a in _OSM_AMENITY)
    shop = ", ".join(f"{sql_str(s)}" for s in _OSM_SHOP)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE osm_poi AS
        SELECT kind::VARCHAR AS kind, id, tags, refs, lat, lon, ref_types, ref_roles
        FROM ST_ReadOSM({sql_str(src)})
        WHERE tags['name'] IS NOT NULL
          AND (tags['amenity'] IN ({amen}) OR tags['shop'] IN ({shop})
               OR tags['cuisine'] IS NOT NULL OR tags['craft'] IN ('brewery', 'winery', 'distillery'))
    """)
    # Outer member ways of POI relations.
    con.execute("""
        CREATE OR REPLACE TEMP TABLE rel_member AS
        SELECT id AS rel_id, unnest(refs) AS way_id, unnest(ref_types)::VARCHAR AS t,
               unnest(ref_roles) AS role
        FROM osm_poi WHERE kind = 'relation'
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE member_way AS
        SELECT id, refs FROM ST_ReadOSM({sql_str(src)})
        WHERE kind = 'way' AND id IN (SELECT way_id FROM rel_member WHERE t = 'way' AND role IN ('outer', ''))
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE need_node AS
        SELECT DISTINCT unnest(refs) AS node_id FROM osm_poi WHERE kind = 'way'
        UNION SELECT DISTINCT unnest(refs) FROM member_way
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE node_xy AS
        SELECT id, lat, lon FROM ST_ReadOSM({sql_str(src)})
        WHERE kind = 'node' AND id IN (SELECT node_id FROM need_node)
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE way_ring AS
        SELECT w.id, list(struct_pack(lon := n.lon, lat := n.lat) ORDER BY r.ord) AS ring
        FROM (SELECT id, refs FROM osm_poi WHERE kind = 'way' UNION ALL SELECT id, refs FROM member_way) w,
             unnest(w.refs) WITH ORDINALITY AS r(node_id, ord)
        JOIN node_xy n ON n.id = r.node_id
        GROUP BY w.id
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE osm_geo AS
        SELECT p.kind, p.id, p.tags, p.lat, p.lon, NULL AS rings FROM osm_poi p WHERE p.kind = 'node'
        UNION ALL
        SELECT p.kind, p.id, p.tags,
               list_avg(list_transform(wr.ring, x -> x.lat)), list_avg(list_transform(wr.ring, x -> x.lon)),
               [wr.ring]
        FROM osm_poi p JOIN way_ring wr ON wr.id = p.id WHERE p.kind = 'way'
        UNION ALL
        SELECT p.kind, p.id, p.tags,
               list_avg(flatten(list(list_transform(wr.ring, x -> x.lat)))),
               list_avg(flatten(list(list_transform(wr.ring, x -> x.lon)))),
               list(wr.ring)
        FROM osm_poi p JOIN rel_member m ON m.rel_id = p.id AND m.t = 'way'
        JOIN way_ring wr ON wr.id = m.way_id
        WHERE p.kind = 'relation'
        GROUP BY p.kind, p.id, p.tags
    """)
    return _copy(
        con,
        f"""
        SELECT kind || '/' || id AS osm_ref, kind AS osm_type, id AS osm_id,
            tags['name'] AS name, tags['brand'] AS brand,
            tags['addr:housenumber'] AS housenumber, tags['addr:street'] AS street,
            tags['addr:unit'] AS unit, tags['addr:city'] AS city, tags['addr:postcode'] AS postcode,
            coalesce(tags['phone'], tags['contact:phone']) AS phone,
            coalesce(tags['website'], tags['contact:website'], tags['brand:website']) AS website,
            coalesce(tags['contact:facebook'], tags['contact:instagram']) AS social,
            tags['amenity'] AS amenity, tags['shop'] AS shop, tags['cuisine'] AS cuisine,
            tags['opening_hours'] AS opening_hours,
            (tags['disused:amenity'] IS NOT NULL OR tags['was:amenity'] IS NOT NULL) AS disused,
            lat AS latitude, lon AS longitude, kind <> 'node' AS is_area, rings,
            to_json(tags)::VARCHAR AS tags_json
        FROM osm_geo
        WHERE lat IS NOT NULL AND {_bbox_sql(bbox, "lat", "lon")}
        ORDER BY osm_ref
        """,
        out,
    )


def fsq_status(release: Path, expected_place_files: int) -> dict[str, Any]:
    """Readiness of a Foursquare OS Places release directory.

    Complete only when places/categories parquet exist, the places file count is
    at least ``expected_place_files``, no partial-download files remain and
    every parquet footer is readable.
    """
    places = sorted((release / "places" / "parquet").glob("*.parquet")) if release.exists() else []
    cats = (
        sorted((release / "categories" / "parquet").glob("*.parquet")) if release.exists() else []
    )
    partial = (
        [str(p) for p in release.rglob("*") if p.name.endswith(PARTIAL_SUFFIXES)]
        if release.exists()
        else []
    )
    problems: list[str] = []
    if not places:
        problems.append("no places parquet files")
    if len(places) < expected_place_files:
        problems.append(f"{len(places)} of {expected_place_files} places files")
    if not cats:
        problems.append("no categories parquet")
    if partial:
        problems.append(f"{len(partial)} partial-download files")
    rows = 0
    if not problems:
        con = duckdb.connect()
        for path in places:
            try:
                got = con.execute(
                    f"SELECT sum(num_rows) FROM (SELECT DISTINCT row_group_id, row_group_num_rows AS num_rows "
                    f"FROM parquet_metadata({sql_str(path)}))"
                ).fetchone()
                rows += int(got[0]) if got and got[0] is not None else 0
            except duckdb.Error as exc:
                problems.append(f"unreadable {path.name}: {str(exc)[:80]}")
    return {
        "complete": not problems,
        "problems": problems,
        "place_files": len(places),
        "rows": rows,
        "files": _fingerprint(places + cats) if not problems else [],
    }


def stage_fsq(con: duckdb.DuckDBPyConnection, release: Path, out: Path, bbox: MetroBbox) -> int:
    return _copy(
        con,
        f"""
        SELECT fsq_place_id, name, latitude, longitude, address, locality, region, postcode,
            tel, website, email, facebook_id, instagram, twitter,
            fsq_category_labels, date_created, date_refreshed, date_closed, unresolved_flags,
            placemaker_url
        FROM read_parquet({sql_str(f"{release}/places/parquet/*.parquet")})
        WHERE {_bbox_sql(bbox, "latitude", "longitude")}
        ORDER BY fsq_place_id
        """,
        out,
    )


_CATALOG_SQL = """
WITH latest AS (
    SELECT DISTINCT ON (v.source_record_id) v.source_record_id, v.source_payload
    FROM bronze.source_record_version v
    ORDER BY v.source_record_id, v.observed_at DESC, v.id DESC
), rec AS (
    SELECT s.namespace, r.external_key, cr.subject_id, cr.state, l.source_payload
    FROM bronze.source_record r
    JOIN bronze.source s ON s.id = r.source_id
        AND s.namespace IN ('overture', 'website-resolution', 'menu-url-discovery')
    JOIN identity.current_resolution cr ON cr.source_record_id = r.id AND cr.subject_id IS NOT NULL
    JOIN latest l ON l.source_record_id = r.id
), agg AS (
    SELECT subject_id,
        string_agg(external_key, ';' ORDER BY external_key) FILTER (WHERE namespace = 'overture') AS gers_ids,
        string_agg(DISTINCT source_payload->>'phones', ';') FILTER (WHERE namespace = 'overture') AS phones_json,
        min(source_payload->>'website') FILTER (WHERE namespace = 'website-resolution') AS website,
        min(source_payload->>'menu_url')
            FILTER (WHERE namespace = 'menu-url-discovery' AND state = 'resolved') AS menu_url,
        bool_or(source_payload ? 'place_check')
            FILTER (WHERE namespace = 'menu-url-discovery' AND state = 'resolved') AS menu_place_checked
    FROM rec GROUP BY subject_id
)
SELECT e.subject_id AS venue_id,
       CASE WHEN NOT c.is_current THEN 'retired'
            WHEN e.valid_to IS NOT NULL OR e.operating_status = 'closed' THEN 'closed'
            ELSE 'current' END AS catalog_status,
       o.canonical_name AS name, p.address, p.latitude::float8 AS latitude,
       p.longitude::float8 AS longitude,
       a.gers_ids, a.phones_json, a.website, a.menu_url, a.menu_place_checked
FROM identity.establishment e
JOIN identity.subject_currentness c ON c.subject_id = e.subject_id
JOIN identity.place p ON p.subject_id = e.place_subject_id
JOIN identity.organization o ON o.subject_id = e.organization_subject_id
LEFT JOIN agg a ON a.subject_id = e.subject_id
ORDER BY e.subject_id
"""


def stage_catalog(
    database_url: str, con: duckdb.DuckDBPyConnection, out: Path
) -> tuple[int, dict[str, Any]]:
    """Read-only extract of every establishment (current, closed, retired) with its URLs."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = [dict(r._mapping) for r in conn.execute(text(_CATALOG_SQL))]
            db = conn.execute(
                text("SELECT current_database(), (SELECT version_num FROM alembic_version)")
            ).one()
    finally:
        engine.dispose()
    tmp = out.with_suffix(".jsonl")
    with tmp.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, default=str) + "\n")
    count = _copy(
        con,
        f"""SELECT * FROM read_json({sql_str(tmp)}, format = 'newline_delimited', columns = {{
            venue_id: 'BIGINT', catalog_status: 'VARCHAR', name: 'VARCHAR', address: 'VARCHAR',
            latitude: 'DOUBLE', longitude: 'DOUBLE', gers_ids: 'VARCHAR', phones_json: 'VARCHAR',
            website: 'VARCHAR', menu_url: 'VARCHAR', menu_place_checked: 'BOOLEAN'}})""",
        out,
    )
    tmp.unlink()
    current = sum(1 for r in rows if r["catalog_status"] == "current")
    return count, {"database": db[0], "alembic_revision": db[1], "current_establishments": current}


def _redact(url: str) -> str:
    return re.sub(r"//([^:/@]+):[^@]*@", r"//\1:***@", url)


def stage_all(
    work: Path,
    inputs: Inputs,
    database_url: str | None,
    *,
    bbox: MetroBbox | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Stage every ready source; skip a source whose inputs are unchanged since its last stage."""
    bbox = bbox or MetroBbox.austin()
    staged = work / "staged"
    staged.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(work)
    con = duckdb.connect()

    def run(name: str, paths: list[Path], fn: Any, extra: dict[str, Any] | None = None) -> None:
        fp = _fingerprint(paths)
        prior = manifest.get(name, {})
        out = staged / f"{name}.parquet"
        if (
            not force
            and prior.get("status") == "complete"
            and prior.get("inputs") == fp
            and out.exists()
        ):
            return
        rows = fn(con, out)
        manifest[name] = {
            "status": "complete",
            "rows": rows,
            "inputs": fp,
            "staged_at": _now(),
            **(extra or {}),
        }
        _save_manifest(work, manifest)

    run(
        "permits",
        [inputs.permits],
        lambda c, o: stage_permits(c, inputs.permits, o),
        {"meaning": "data.texas.gov 8f4g-cpk9; counties 227 Travis, 246 Williamson"},
    )
    run("overture", [inputs.overture], lambda c, o: stage_overture(c, inputs.overture, o))
    run("osm", [inputs.osm], lambda c, o: stage_osm(c, inputs.osm, o, bbox))

    status = fsq_status(inputs.fsq_release, inputs.fsq_expected_place_files)
    if status["complete"]:
        prior = manifest.get("fsq", {})
        out = staged / "fsq.parquet"
        if (
            force
            or prior.get("status") != "complete"
            or prior.get("inputs") != status["files"]
            or not out.exists()
        ):
            rows = stage_fsq(con, inputs.fsq_release, out, bbox)
            manifest["fsq"] = {
                "status": "complete",
                "rows": rows,
                "release_rows": status["rows"],
                "inputs": status["files"],
                "staged_at": _now(),
            }
    else:
        manifest["fsq"] = {
            "status": "incomplete",
            "problems": status["problems"],
            "checked_at": _now(),
        }
    _save_manifest(work, manifest)

    if database_url:
        out = staged / "catalog.parquet"
        if (
            force
            or not out.exists()
            or manifest.get("catalog", {}).get("database_url") != _redact(database_url)
        ):
            rows, meta = stage_catalog(database_url, con, out)
            manifest["catalog"] = {
                "status": "complete",
                "rows": rows,
                "database_url": _redact(database_url),
                "staged_at": _now(),
                **meta,
            }
            _save_manifest(work, manifest)
    elif "catalog" not in manifest:
        raise SystemExit("no staged catalog: pass --database-url (or set DATABASE_URL) once")
    return manifest


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def database_url_from_env() -> str | None:
    return os.environ.get("DATABASE_URL")
