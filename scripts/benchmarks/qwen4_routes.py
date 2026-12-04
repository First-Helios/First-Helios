"""Summarize actual standalone fallback time and the largest routed page's contribution."""
# ruff: noqa: S101 - verify replay selection against the scored run.

import json

from scripts.benchmarks.qwen4_menu import OUT

for model in ("baseline", "candidate"):
    folder = OUT / model
    scores = json.loads((folder / "scores.json").read_text())
    outlier = max(scores, key=lambda k: len(scores[k]["selected"]))
    per_page = {}
    for pid, score in scores.items():
        timing = json.loads((folder / "selected-timing" / f"{pid}.json").read_text())
        assert timing["selected"] == score["selected"]
        per_page[pid] = timing["wall_s"]
    print(
        model,
        "elapsed",
        round(sum(per_page.values()), 2),
        "s",
        "outlier",
        outlier,
        round(per_page[outlier], 2),
        "s",
        "selected",
        len(scores[outlier]["selected"]),
        "outlier found",
        scores[outlier]["fallback"]["counts"]["found_price"],
    )
    (folder / "selected-elapsed.json").write_text(json.dumps(per_page, indent=2))
