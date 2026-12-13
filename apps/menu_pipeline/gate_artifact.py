"""The swap gate's report as an artifact a swap can trust (ADR-0030 Amendment 4, review R3)::

    python3 -m apps.menu_pipeline.gate_artifact <gate.json> [--awaiting <AWAITING_SWAP>]

Stdlib only and Python 3.10 syntax: ``swap.sh`` runs it with the Pi's system ``python3`` to
check the reviewed report before it dumps or restores anything. Prints ``passed`` or
``stopped`` and exits 0 for a valid report. Exits 3 (:data:`INVALID`), with the problems on
stderr, for anything else: unreadable JSON, a missing or mistyped field (``"passed": "false"``
is a string, not a verdict), a verdict that disagrees with its stop reasons, or a run other than
the one ``--awaiting`` names (when that marker file exists).

``swap_gate --reviewed`` uses :func:`problems` and :func:`differences` to hold a fresh gate on the
restored candidate against the reviewed report: the same public baseline and the same candidate,
down to the content digests, or no swap.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA = "helios.swap-gate/2"
INVALID = 3
_DIGEST = re.compile(r"[0-9a-f]{64}")
_INT = "int"
_OPTIONAL_INT = "int or null"
_TEXT = "text"
# One side's summary (public or master): what the gate counted and what it attests.
SUMMARY = {
    "alembic_version": _TEXT,
    "current_menu_rows": _INT,
    "price_index_rows": _INT,
    "median_minor": _OPTIONAL_INT,
    "priced_count": _OPTIONAL_INT,
    "index_venue_count": _OPTIONAL_INT,
    "venues_with_menu": _INT,
    "current_menu_digest": "digest",
    "price_index_digest": "digest",
    "venues_digest": "digest",
}
# What a fresh gate on the candidate must repeat exactly. ``run_id`` is the review's own.
BOUND = ("passed", "stop_reasons", "public", "master", "lost")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _summary_problems(side: str, summary: object) -> list[str]:
    if not isinstance(summary, dict):
        return [f"{side}: not an object"]
    out = []
    for key, kind in SUMMARY.items():
        value = summary.get(key)
        ok = {
            _INT: _is_int(value),
            _OPTIONAL_INT: value is None or _is_int(value),
            _TEXT: isinstance(value, str) and bool(value),
            "digest": isinstance(value, str) and _DIGEST.fullmatch(value) is not None,
        }[kind]
        if not ok:
            out.append(f"{side}.{key}: {value!r} is not {kind}")
    return out


def problems(doc: object, awaited_run: str | None = None) -> list[str]:
    """Why ``doc`` is not a valid gate report (empty: it is)."""
    if not isinstance(doc, dict):
        return ["not a JSON object"]
    out = []
    if doc.get("schema") != SCHEMA:
        out.append(f"schema: {doc.get('schema')!r}, not {SCHEMA!r} (a report from older code?)")
    passed, reasons = doc.get("passed"), doc.get("stop_reasons")
    if not isinstance(passed, bool):
        out.append(f"passed: {passed!r} is not true or false")
    if not isinstance(reasons, list) or not all(isinstance(r, str) for r in reasons):
        out.append("stop_reasons: not a list of text")
    elif isinstance(passed, bool) and passed == bool(reasons):
        out.append(f"passed is {passed} with {len(reasons)} stop reasons")
    run_id = doc.get("run_id")
    if run_id is not None and not (isinstance(run_id, str) and run_id):
        out.append(f"run_id: {run_id!r} is not text")
    if awaited_run is not None and run_id != awaited_run:
        out.append(f"run_id: {run_id!r}, but AWAITING_SWAP waits for run {awaited_run!r}")
    for side in ("public", "master"):
        out.extend(_summary_problems(side, doc.get(side)))
    lost = doc.get("lost")
    if not isinstance(lost, list) or not all(
        isinstance(v, dict) and _is_int(v.get("subject_id")) and isinstance(v.get("kinds"), list)
        for v in lost
    ):
        out.append("lost: not a list of venues with subject_id and kinds")
    return out


def _lost(doc: dict[str, Any]) -> list[tuple[int, list[str]]]:
    return [(v["subject_id"], v["kinds"]) for v in doc.get("lost") or []]


def differences(reviewed: dict[str, Any], fresh: dict[str, Any]) -> list[str]:
    """Where a fresh gate differs from the reviewed one in what binds the review (:data:`BOUND`)."""
    out: list[str] = []
    for key in BOUND:
        if key in {"public", "master"}:
            mine, theirs = reviewed.get(key) or {}, fresh.get(key) or {}
            out.extend(
                f"{key}.{field}: reviewed {mine.get(field)!r}, now {theirs.get(field)!r}"
                for field in SUMMARY
                if mine.get(field) != theirs.get(field)
            )
        elif key == "lost":
            if _lost(reviewed) != _lost(fresh):
                out.append("lost: the lost venues or their kinds differ")
        elif reviewed.get(key) != fresh.get(key):
            out.append(f"{key}: reviewed {reviewed.get(key)!r}, now {fresh.get(key)!r}")
    return out


def awaited_run(marker: Path) -> str | None:
    """The run ``AWAITING_SWAP`` names; ``None`` when there is no marker."""
    if not marker.exists():
        return None
    for line in marker.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == "run":
            return value.strip()
    return ""  # a marker without a run matches no report


def load(path: str) -> object:
    """The JSON at ``path`` (``-``: stdin); :class:`ValueError` when it isn't JSON."""
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    return json.loads(text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python3 -m apps.menu_pipeline.gate_artifact",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("gate", help="the reviewed gate.json")
    parser.add_argument("--awaiting", type=Path, help="var/pipeline-host/AWAITING_SWAP")
    args = parser.parse_args(argv)
    try:
        doc = load(args.gate)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"gate_artifact: {args.gate}: {error}\n")
        raise SystemExit(INVALID) from error
    found = problems(doc, awaited_run(args.awaiting) if args.awaiting else None)
    if found:
        sys.stderr.write("".join(f"gate_artifact: {line}\n" for line in found))
        raise SystemExit(INVALID)
    sys.stdout.write("passed\n" if doc["passed"] else "stopped\n")  # type: ignore[index]


if __name__ == "__main__":
    main()
