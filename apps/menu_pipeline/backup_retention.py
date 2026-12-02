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
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

NIGHT = re.compile(r"night-\d{8}T\d{6}Z")
MANIFEST_PATH = "/manifest.json"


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


def main() -> None:
    try:
        nights = kept_nights(json.load(sys.stdin))
    except (json.JSONDecodeError, RetentionError) as exc:
        print(f"backup_retention: {exc}", file=sys.stderr)  # noqa: T201 - CLI error output
        sys.exit(1)
    print("\n".join(nights))  # noqa: T201 - CLI output, read by backup.sh


if __name__ == "__main__":
    main()
