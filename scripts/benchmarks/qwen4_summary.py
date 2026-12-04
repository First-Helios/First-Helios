"""Summarize timed calls, validation results and resource samples."""

import json
import statistics
import sys
from collections import Counter
from typing import Any

from scripts.benchmarks.qwen4_menu import OUT


def summarize(model: str) -> None:
    directory = OUT / model
    scores = json.loads((directory / "scores.json").read_text())
    records = [json.loads((directory / "heldout" / f"{pid}.json").read_text()) for pid in scores]
    times = [p["wall_s"] for p in records]
    resources = [
        json.loads(line) for line in (directory / "resources.jsonl").read_text().splitlines()
    ]
    all_chunks = [ch for p in records for ch in p["chunks"]]
    attempts = [
        a for c in all_chunks for a in ([c["retry"]["first"]] if "retry" in c else []) + [c]
    ]

    def malformed(r: dict[str, Any]) -> bool:
        if "raw" not in r:
            return False
        try:
            obj = json.loads(r["raw"])
        except ValueError:
            return True
        return not isinstance(obj, dict) or not isinstance(obj.get("sections"), list)

    result = {
        "pages": len(records),
        "chunks": len(all_chunks),
        "attempts": len(attempts),
        "fresh_wall_s": sum(times),
        "median_page_s": statistics.median(times),
        "mean_page_s": statistics.mean(times),
        "max_page_s": max(times),
        "peak_server_rss_kib": max(r["rss_peak_kib"] for r in resources),
        "peak_device_mib": max(r["device_mib"] for r in resources),
        "errors": [c["error"] for c in all_chunks if "error" in c],
        "resent": sum(c.get("resent", 0) for c in all_chunks),
        "sparse_retries": sum("retry" in c for c in all_chunks),
        "malformed_attempts": sum(map(malformed, attempts)),
        "truncated_attempts": sum(a.get("finish") == "length" for a in attempts),
        "incomplete_pages": sum(
            any("error" in c or c.get("finish") != "stop" or malformed(c) for c in p["chunks"])
            for p in records
        ),
    }
    for route in ["full", "fallback"]:
        t = sum((Counter(p[route]["counts"]) for p in scores.values()), Counter())
        denominator = t["accepted_matched_priced"] + t["accepted_unmatched"]
        result[route] = {
            "found": t["found_price"],
            "gold": t["gold_prices"],
            "exact_rows": t["accepted_price_exact"],
            "accepted": denominator,
            "false_rows": denominator - t["accepted_price_exact"],
            "recall": t["found_price"] / t["gold_prices"],
            "precision": t["accepted_price_exact"] / denominator,
        }
    result["selected_chunks"] = sum(len(p["selected"]) for p in scores.values())
    result["selected_page_count"] = sum(bool(p["selected"]) for p in scores.values())
    print(json.dumps(result, indent=2))
    (directory / "summary.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    summarize(sys.argv[1])
