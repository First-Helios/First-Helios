"""CLI: stage lead sources and build the inspection-lead review CSV.

Local only; makes no network calls except DuckDB's one-time ``spatial``
extension install for the OSM step. Reads the catalog in a READ ONLY
transaction and writes only under ``--work``::

    DATABASE_URL=postgresql+psycopg://.../helios_overture_20261118 \\
        python -m apps.discovery.leads run --work var/discovery-leads/20261202

Re-running is safe: unchanged sources are not re-staged, Foursquare is staged
once its release directory is complete, the cohort stays frozen, and reviewer
columns edited in ``review.csv`` are carried into ``decisions.csv`` and back.
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from apps.discovery.leads.bronze import write_bronze_staging
from apps.discovery.leads.review import CohortParams, build_review
from apps.discovery.leads.stage import Inputs, database_url_from_env, fsq_status, stage_all


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m apps.discovery.leads",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=("stage", "review", "bronze", "run", "fsq-status"))
    parser.add_argument("--work", type=Path, default=Path("var/discovery-leads/20261202"))
    parser.add_argument("--data", type=Path, default=Path("var/Data"))
    parser.add_argument(
        "--database-url", default=None, help="catalog database (default: $DATABASE_URL)"
    )
    parser.add_argument("--reference-date", type=date.fromisoformat, default=date(2026, 12, 2))
    parser.add_argument("--fsq-expected-place-files", type=int, default=100)
    parser.add_argument("--force", action="store_true", help="re-stage every source")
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


if __name__ == "__main__":
    main()
