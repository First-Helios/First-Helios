"""Which backup nights to keep: retention by whole night (ADR-0031 D1).

    restic forget --host helios-pi --path /manifest.json --keep-daily 7 --keep-weekly 5 \\
        --keep-monthly 12 --dry-run --json | python -m apps.menu_pipeline.backup_retention

A night is four restic snapshots with one ``night-<stamp>`` tag: the two dumps, the files and,
last, ``/manifest.json``; a night with a manifest is complete. restic's own policy, grouped by
host and paths, would keep or forget each kind of snapshot on its own, so after a night that
failed before its manifest it can keep one night's manifest and forget that night's dumps.
``backup.sh`` therefore runs the policy over the manifests alone (as above), and this module
reads that dry run and prints the night tags it keeps, one per line. ``backup.sh`` then keeps
every snapshot with one of those tags and forgets the rest, incomplete nights included.

Exits 1, printing nothing, when the input isn't a dry run over the manifests alone or keeps no
night: forgetting with an empty keep list would forget everything.

``--snapshots FILE`` (``restic snapshots --json`` of the same host) also checks that every night it
keeps is whole in that repository: both dumps, the files and the manifest (:data:`MEMBERS`). If one
isn't, it exits 1 the same way, so nothing is forgotten until someone looks (review R9: a copy
whose own retention had dropped a kept night's dump). Stdlib only and Python 3.10 syntax: the
Pi's and the laptop's system ``python3`` run it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

NIGHT = re.compile(r"night-\d{8}T\d{6}Z")
MANIFEST_PATH = "/manifest.json"
FILES_MEMBER = "files"  # the snapshot of var/replay, var/pipeline-host and DEPLOYED_COMMIT
MEMBERS = (MANIFEST_PATH, "/helios.dump", "/helios_work.dump", FILES_MEMBER)


class RetentionError(ValueError):
    """The dry run can't be trusted to name the nights to keep."""


def kept_nights(groups: Any) -> list[str]:
    """The night tags of the manifest snapshots restic's policy keeps, oldest first."""
    if not isinstance(groups, list) or not groups:
        raise RetentionError("expected a non-empty list of restic forget groups")
    nights: set[str] = set()
    for group in groups:
        if not isinstance(group, dict) or group.get("paths") != [MANIFEST_PATH]:
            raise RetentionError(f"a group is not the manifests alone: {group.get('paths')!r}")
        for snapshot in group.get("keep") or []:
            tags = [tag for tag in snapshot.get("tags") or [] if NIGHT.fullmatch(tag)]
            if len(tags) != 1:
                raise RetentionError(f"a kept manifest has no single night tag: {tags!r}")
            nights.add(tags[0])
    if not nights:
        raise RetentionError("the policy keeps no night")
    return sorted(nights)


def _member(paths: list[str]) -> str | None:
    if len(paths) == 1 and paths[0] in MEMBERS:
        return paths[0]
    if any(path.endswith("/DEPLOYED_COMMIT") for path in paths):
        return FILES_MEMBER
    return None


def incomplete_nights(snapshots: Any, nights: list[str]) -> dict[str, list[str]]:
    """The members each of ``nights`` lacks in ``snapshots`` (``restic snapshots --json``)."""
    if not isinstance(snapshots, list):
        raise RetentionError("expected restic snapshots as a JSON list")
    present: dict[str, set[str]] = {night: set() for night in nights}
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            raise RetentionError("a snapshot is not an object")
        member = _member(snapshot.get("paths") or [])
        for tag in snapshot.get("tags") or []:
            if tag in present and member is not None:
                present[tag].add(member)
    return {
        night: [m for m in MEMBERS if m not in found]
        for night, found in present.items()
        if len(found) < len(MEMBERS)
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python3 -m apps.menu_pipeline.backup_retention")
    parser.add_argument("--snapshots", type=Path, help="restic snapshots --json of the same host")
    args = parser.parse_args(argv)
    try:
        nights = kept_nights(json.load(sys.stdin))
        if args.snapshots is not None:
            snapshots = json.loads(args.snapshots.read_text(encoding="utf-8"))
            missing = incomplete_nights(snapshots, nights)
            if missing:
                raise RetentionError(
                    "kept nights lack members, so nothing is forgotten: "
                    + "; ".join(f"{night} lacks {', '.join(m)}" for night, m in missing.items())
                )
    except (OSError, json.JSONDecodeError, RetentionError) as exc:
        print(f"backup_retention: {exc}", file=sys.stderr)  # noqa: T201 - CLI error output
        sys.exit(1)
    print("\n".join(nights))  # noqa: T201 - CLI output, read by backup.sh


if __name__ == "__main__":
    main()
