"""Score saved model answers and compare completed runs using paired page resampling."""

# ruff: noqa: S101 - benchmark integrity assertions are part of the replay checks.

import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from decimal import Decimal
from typing import Any

from packages.helios_parsing import text_toolkit
from packages.helios_parsing.evaluation import (
    GoldPage,
    gold_page,
    match,
    page_clustered_change,
    score_verdicts,
)
from packages.helios_parsing.output import ExtractorOutput, parse_output
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.segment import Block, segment
from packages.helios_parsing.validator import parse_amount
from scripts.benchmarks.qwen4_menu import DATA, OUT, digest, pages


def score(
    gold: GoldPage, html: str, blocks: list[Block], outputs: list[ExtractorOutput]
) -> dict[str, Any]:
    verdicts = llm_stream(blocks, outputs, html).validation.verdicts
    counts = score_verdicts(gold, verdicts)
    hits: set[tuple[int, str]] = set()
    accepted: list[dict[str, Any]] = []
    for v in verdicts:
        if v.decision != "accept":
            continue
        i = match(v.row, gold.items)
        amount = parse_amount(v.row.amount)
        accepted.append(
            {
                "row": asdict(v.row),
                "gold_index": i,
                "name_evidence": v.name_evidence.block_id if v.name_evidence else None,
                "price_evidence": v.price_evidence.block_id if v.price_evidence else None,
            }
        )
        if (
            i is not None
            and amount is not None
            and any(amount == parse_amount(p.amount) for p in gold.items[i].prices)
        ):
            hits.add((i, str(amount.quantize(Decimal("0.01")))))
    assert len(hits) == counts["found_price"]
    return {"counts": counts, "hits": sorted(hits), "accepted": accepted}


def score_route(
    gold: GoldPage,
    html: str,
    blocks: list[Block],
    responses: list[dict[str, Any]],
    indices: Sequence[int],
    prefix: list[ExtractorOutput],
) -> dict[str, Any]:
    if any("error" in responses[k] for k in indices):
        return {"counts": score_verdicts(gold, []), "hits": [], "accepted": []}
    return score(gold, html, blocks, prefix + [parse_output(responses[k]["raw"]) for k in indices])


def score_model(model: str) -> None:
    results: dict[str, Any] = {}
    for pid, ch in pages("heldout"):
        record = json.loads((OUT / model / "heldout" / f"{pid}.json").read_text())
        assert [r["sha256"] for r in record["chunks"]] == [digest(c.encode()) for c in ch]
        html = (DATA / "pages" / f"{pid}.html").read_text()
        gold = gold_page(json.loads((DATA / "labels-blind" / f"{pid}.json").read_text()))
        blocks = segment(html)
        scan = text_toolkit.scan(blocks)
        tk = text_toolkit.as_output(scan.proposals)
        tk_verdicts = llm_stream(blocks, [tk], html).validation.verdicts
        remaining = {blocks[i].id for i in scan.scope}
        scope = remaining.copy()
        remaining.difference_update(
            v.price_evidence.block_id
            for v in tk_verdicts
            if v.decision == "accept" and v.price_evidence
        )
        selected: list[int] = []
        for k, chunk in enumerate(ch):
            in_scope = set(re.findall(r"^(b\d{4,}) \| ", chunk, re.M)) & scope
            if in_scope and len(in_scope & remaining) / len(in_scope) >= 0.25:
                selected.append(k)
        responses = record["chunks"]

        results[pid] = {
            "full": score_route(gold, html, blocks, responses, range(len(ch)), []),
            "fallback": score_route(gold, html, blocks, responses, selected, [tk]),
            "selected": selected,
        }
    (OUT / model / "scores.json").write_text(json.dumps(results))
    for route in ("full", "fallback"):
        totals = sum((Counter(page[route]["counts"]) for page in results.values()), Counter())
        print(
            model,
            route,
            totals["found_price"],
            totals["gold_prices"],
            totals["accepted_price_exact"],
            totals["accepted_matched_priced"] + totals["accepted_unmatched"],
        )
    print("selected", sum(len(p["selected"]) for p in results.values()))


def metric_counts(counts: dict[str, int]) -> list[tuple[int, int]]:
    return [
        (counts["found_price"], counts["gold_prices"]),
        (
            counts.get("accepted_price_exact", 0),
            counts.get("accepted_matched_priced", 0) + counts.get("accepted_unmatched", 0),
        ),
    ]


def compare(left_model: str = "baseline", right_model: str = "candidate") -> None:
    a, b = [
        json.loads((OUT / model / "scores.json").read_text()) for model in (left_model, right_model)
    ]
    assert a.keys() == b.keys() and all(a[k]["selected"] == b[k]["selected"] for k in a)
    report: dict[str, Any] = {}
    for route in ("full", "fallback"):
        only: list[list[tuple[Any, ...]]] = [[], []]
        count_pairs: list[list[list[tuple[int, int]]]] = []
        for k in a:
            left, right = (set(map(tuple, m[k][route]["hits"])) for m in (a, b))
            for i, diff in enumerate((left - right, right - left)):
                only[i].extend((k, *hit) for hit in sorted(diff))
            count_pairs.append([metric_counts(m[k][route]["counts"]) for m in (a, b)])
        intervals: list[tuple[float | None, float | None]] = []
        for i in range(2):
            delta = page_clustered_change(
                [(left[i], right[i]) for left, right in count_pairs], reps=4000, seed=20261204
            )
            intervals.append((delta.low, delta.high))
        report[route] = {
            "baseline_only": only[0],
            "candidate_only": only[1],
            "ci95": intervals,
        }
    name = (
        "comparison.json"
        if (left_model, right_model) == ("baseline", "candidate")
        else f"comparison-{left_model}-{right_model}.json"
    )
    (OUT / name).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    if sys.argv[1] == "compare":
        compare(*sys.argv[2:])
    else:
        score_model(sys.argv[1])
