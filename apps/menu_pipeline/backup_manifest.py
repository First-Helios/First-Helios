"""The facts a backup is checked against: the nightly manifest and the restore drills (ADR-0031).

    python -m apps.menu_pipeline.backup_manifest --db helios --db helios_work
    python -m apps.menu_pipeline.backup_manifest --db helios_work --snapshot <exported snapshot>
    python -m apps.menu_pipeline.backup_manifest --db helios_drill --expect manifest.json --as helios

Prints one JSON object keyed by database name. Each database gets its ``alembic_version``,
its ``gold.current_menu`` row count, its venues with a menu (the API's own ``_has_menu``,
counted as the swap gate counts them) and its newest Gold ``effective_instant``. Read-only.

``backup.sh`` writes the first form into each night's manifest (D1). A drill restores that
night's dump and runs the second form: ``--expect`` reads the manifest, compares this
database's facts with the manifest's entry for ``--as`` (default: the same name), and exits 1
on any difference. That is drill A's check and drill B's clock stop (D2, Q10).

``--snapshot`` (one ``--db``) reads in a snapshot another session exported with
``pg_export_snapshot()`` and holds open. ``backup.sh`` passes the same snapshot to that night's
``pg_dump --snapshot``, so the manifest describes exactly the data the dump holds, even while the
pipeline loop writes the master (review R9).
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from apps.menu_pipeline.swap_gate import _read_only, gold_facts
from packages.helios_core.config import get_database_url

if TYPE_CHECKING:
    from collections.abc import Callable

SNAPSHOT_ID = re.compile(r"[0-9A-F]+-[0-9A-F]+-[0-9]+")


def facts(session: Session) -> dict[str, Any]:
    """One database's manifest entry."""
    gold = gold_facts(session)
    newest = session.scalar(text("select max(effective_instant) from gold.current_menu"))
    return {
        "alembic_version": session.scalar(text("select version_num from alembic_version")),
        "current_menu_rows": gold.current_menu_rows,
        "venues_with_menu": len(gold.venues),
        "newest_effective": newest.isoformat() if newest is not None else None,
    }


def in_snapshot(dbname: str, snapshot: str) -> Session:
    """A read-only session on ``dbname`` that sees exactly ``snapshot`` (an exported one)."""
    if SNAPSHOT_ID.fullmatch(snapshot) is None:
        raise SystemExit(f"not an exported snapshot id: {snapshot!r}")
    url = make_url(get_database_url()).set(database=dbname)
    session = Session(create_engine(url))
    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    session.execute(text(f"SET TRANSACTION SNAPSHOT '{snapshot}'"))
    return session


def differences(found: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """``key: found != expected`` for each manifest key that differs."""
    return [
        f"{key}: {found.get(key)!r} != {expected.get(key)!r}"
        for key in sorted(set(found) | set(expected))
        if found.get(key) != expected.get(key)
    ]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m apps.menu_pipeline.backup_manifest",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--db", action="append", required=True, help="a database (repeatable)")
    parser.add_argument("--expect", type=Path, help="a night's manifest.json to compare with")
    parser.add_argument("--as", dest="as_name", help="the manifest entry to compare with")
    parser.add_argument("--snapshot", help="read in this exported snapshot (one --db)")
    args = parser.parse_args(argv)
    if args.expect is not None and len(args.db) != 1:
        parser.error("--expect compares one --db")
    if args.snapshot is not None and len(args.db) != 1:
        parser.error("--snapshot reads one --db")
    opener: Callable[[str], Session] = (
        _read_only if args.snapshot is None else lambda name: in_snapshot(name, args.snapshot)
    )
    found: dict[str, dict[str, Any]] = {}
    for name in args.db:
        with opener(name) as session:
            found[name] = facts(session)
    print(json.dumps(found, indent=1, sort_keys=True))  # noqa: T201 - CLI output
    if args.expect is None:
        return
    manifest = json.loads(args.expect.read_text(encoding="utf-8"))
    entry = args.as_name or args.db[0]
    expected = manifest["databases"].get(entry)
    if expected is None:
        raise SystemExit(f"{args.expect} has no database {entry!r}")
    diff = differences(found[args.db[0]], expected)
    for line in diff:
        print(f"mismatch {line}")  # noqa: T201 - CLI output
    if diff:
        raise SystemExit(1)
    print(f"match: {args.db[0]} equals {entry} in {args.expect}")  # noqa: T201 - CLI output


if __name__ == "__main__":
    main()
