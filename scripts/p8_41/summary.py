"""Aggregate the dev measurement JSONL, resampling paired whole pages."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np


def metrics(route: str, subset: list[Any], sample: Any) -> tuple[Any, Any]:
    matrix = np.array(
        [
            [
                p["routes"][route][k] if k in p["routes"][route] else p[k]
                for k in (
                    "pairs",
                    "items",
                    "exact",
                    "matched",
                    "gold_prices",
                    "gold_items",
                    "accepted",
                    "kept",
                )
            ]
            for p in subset
        ]
    )

    def ratios(counts: Any) -> Any:
        return np.divide(
            counts[..., :4],
            counts[..., 4:],
            out=np.full(counts[..., :4].shape, np.nan),
            where=counts[..., 4:] != 0,
        )

    return ratios(matrix.sum(axis=0)), ratios(matrix[sample].sum(axis=1))


def write_summary(path: Path) -> None:
    pages = [json.loads(line) for line in (path / "pages.jsonl").read_text().splitlines()]
    groups: dict[str, list[Any]] = {"all": pages}
    for p in pages:
        source = (
            "both"
            if p["proposals"] and p["ld"]
            else "embedded"
            if p["proposals"]
            else "ld"
            if p["ld"]
            else "other"
        )
        for group in ("format/" + p["format"], "source/" + source, "payload/" + p["state_shape"]):
            groups.setdefault(group, []).append(p)
    output = []
    for group, subset in groups.items():
        sample = np.random.default_rng(41).integers(len(subset), size=(4000, len(subset)))

        _, reference = metrics("baseline", subset, sample)
        for route in pages[0]["routes"]:
            ratios, draws = metrics(route, subset, sample)
            rows = [p["routes"][route] for p in subset]
            row = {
                "stratum": group,
                "route": route,
                "pages": len(rows),
                "helped": sum(r["gained"] > 0 for r in rows),
                "harmed": sum(r["lost"] > 0 for r in rows),
                **{k: sum(r[k] for r in rows) for k in rows[0]},
            }
            for count in ("gained", "lost", "false_added", "item_gained", "item_lost"):
                totals = np.array([r[count] for r in rows])[sample].sum(axis=1)
                row[count + "_lo"], row[count + "_hi"] = np.percentile(totals, [2.5, 97.5])
            for j, k in enumerate(("usable", "item_recall", "price_precision", "kept_precision")):
                delta = draws[:, j] - reference[:, j]
                row[k] = round(ratios[j], 6)
                if np.isfinite(delta).any():
                    lo, hi = np.nanpercentile(delta, [2.5, 97.5])
                    row[k + "_delta_lo"] = round(lo, 6)
                    row[k + "_delta_hi"] = round(hi, 6)
            output.append(row)
    with (path / "summary.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=output[0])
        writer.writeheader()
        writer.writerows(output)


if __name__ == "__main__":
    write_summary(Path(sys.argv[1]))
