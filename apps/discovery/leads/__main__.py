"""CLI: stage lead sources and build the inspection-lead review CSV.

Local only; makes no network calls except DuckDB's one-time ``spatial``
extension install for the OSM step. Reads the catalog in a READ ONLY
transaction and writes only under ``--work``::

    DATABASE_URL=postgresql+psycopg://.../helios_overture_20261118 \\
        python -m apps.discovery.leads run --work var/discovery-leads/20261202

Re-running is safe: unchanged sources are not re-staged, Foursquare is staged
once its release directory is complete, the cohort stays frozen, and reviewer
columns edited in ``review.csv`` are carried into ``decisions.csv`` and back.

ADR-0032 Amendment 1, catalog venues' secondary websites::

    python -m apps.discovery.leads match-catalog --staged <dir>/staged --matches matches.csv
    python -m apps.discovery.leads assign-catalog --staged <dir>/staged --matches matches.csv

``match-catalog`` only reads the database (current Establishments) and writes the
CSV. ``assign-catalog`` writes to the database: it persists and assigns the CSV's
``assign`` rows (see ``apps.discovery.leads.catalog``).

ADR-0036, Austin Public Health inspections for catalog venues::

    python -m apps.discovery.leads match-inspections --inspections <csv> --matches m.csv
    python -m apps.discovery.leads assign-inspections --inspections <csv> --matches m.csv

The same split: ``match-inspections`` reads, ``assign-inspections`` writes. Then run
``python -m apps.gold.refresh`` to serve the scores.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from apps.discovery.leads.bronze import write_bronze_staging
from apps.discovery.leads.catalog import (
    assign_catalog,
    assign_inspections,
    run_match_catalog,
    run_match_inspections,
)
from apps.discovery.leads.review import CohortParams, build_review
from apps.discovery.leads.stage import (
    MANIFEST,
    Inputs,
    database_url_from_env,
    fsq_status,
    stage_all,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m apps.discovery.leads",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "command",
        choices=(
            "stage",
            "review",
            "bronze",
            "run",
            "fsq-status",
            "match-catalog",
            "assign-catalog",
            "match-inspections",
            "assign-inspections",
        ),
    )
    parser.add_argument("--work", type=Path, default=Path("var/discovery-leads/20261202"))
    parser.add_argument("--data", type=Path, default=Path("var/Data"))
    parser.add_argument(
        "--database-url", default=None, help="catalog database (default: $DATABASE_URL)"
    )
    parser.add_argument("--reference-date", type=date.fromisoformat, default=date(2026, 12, 2))
    parser.add_argument("--fsq-expected-place-files", type=int, default=100)
    parser.add_argument("--force", action="store_true", help="re-stage every source")
    parser.add_argument(
        "--staged", type=Path, default=None, help="staged files (default: <work>/staged)"
    )
    parser.add_argument(
        "--matches", type=Path, default=None, help="catalog match CSV (default: <work>/...)"
    )
    parser.add_argument(
        "--inspections",
        type=Path,
        default=None,
        help="APH inspection CSV export (default: the --data drop's file)",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    base = Inputs.under(args.data)
    inputs = Inputs(
        base.inspections,
        base.permits,
        base.overture,
        base.osm,
        base.fsq_release,
        args.fsq_expected_place_files,
    )
    if args.command in {"match-catalog", "assign-catalog"}:
        _catalog(args)
        return
    if args.command in {"match-inspections", "assign-inspections"}:
        _inspections(args, args.inspections or inputs.inspections)
        return
    if args.command == "fsq-status":
        status = fsq_status(inputs.fsq_release, inputs.fsq_expected_place_files)
        print(json.dumps({k: v for k, v in status.items() if k != "files"}, indent=2))
        return
    args.work.mkdir(parents=True, exist_ok=True)
    if args.command in {"stage", "run"}:
        manifest = stage_all(
            args.work, inputs, args.database_url or database_url_from_env(), force=args.force
        )
        print(
            json.dumps(
                {k: {"status": v.get("status"), "rows": v.get("rows")} for k, v in manifest.items()}
            )
        )
    if args.command in {"review", "run"}:
        summary = build_review(
            args.work, inputs.inspections, CohortParams(reference=args.reference_date)
        )
        print(json.dumps(summary, indent=2))
    if args.command in {"bronze", "run"}:
        print(json.dumps(write_bronze_staging(args.work, inputs, args.reference_date), indent=2))


def _catalog(args: argparse.Namespace) -> None:
    staged = args.staged or args.work / "staged"
    matches = args.matches or args.work / "catalog_matches.csv"
    if not (staged / MANIFEST).exists():
        raise SystemExit(f"no {MANIFEST} in {staged}")
    manifest = json.loads((staged / MANIFEST).read_text(encoding="utf-8"))
    database_url = args.database_url or database_url_from_env()
    if database_url is None:
        raise SystemExit("pass --database-url or set DATABASE_URL")
    if args.command == "match-catalog":
        print(json.dumps(run_match_catalog(database_url, staged, manifest, matches), indent=2))
        return
    with matches.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    engine = create_engine(database_url)
    try:
        with Session(engine) as session:
            counts = assign_catalog(
                session,
                rows,
                staged=staged,
                manifest=manifest,
                decided_at=datetime.now(UTC),
                on_batch=session.commit,
            )
            session.commit()
    finally:
        engine.dispose()
    print(json.dumps(counts, indent=2))


def _inspections(args: argparse.Namespace, inspections: Path) -> None:
    matches = args.matches or args.work / "inspection_matches.csv"
    database_url = args.database_url or database_url_from_env()
    if database_url is None:
        raise SystemExit("pass --database-url or set DATABASE_URL")
    if args.command == "match-inspections":
        print(json.dumps(run_match_inspections(database_url, inspections, matches), indent=2))
        return
    with matches.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    engine = create_engine(database_url)
    try:
        with Session(engine) as session:
            counts = assign_inspections(
                session,
                rows,
                inspections_csv=inspections,
                decided_at=datetime.now(UTC),
                on_batch=session.commit,
            )
            session.commit()
    finally:
        engine.dispose()
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
