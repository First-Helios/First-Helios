"""Dev-only P8-40 replay. Put the established var/text-first dev loader on PYTHONPATH."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from packages.helios_parsing import text_toolkit as tk
from packages.helios_parsing.chunking import chunks
from packages.helios_parsing.evaluation import gold_page, score_verdicts
from packages.helios_parsing.output import parse_output
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.prices import price_tokens
from packages.helios_parsing.segment import segment, text_hash
from scripts.p8_39 import layouts
from scripts.p8_39.exact_records import reconcile

if TYPE_CHECKING:
    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict


def residual(chunks_: list[str], blocks: list[Block], verdicts: list[Verdict]) -> list[int]:
    claimed = {
        v.price_evidence.block_id for v in verdicts if v.decision == "accept" and v.price_evidence
    }
    prices = {
        b.id for b, ts in zip(blocks, price_tokens(blocks), strict=True) if ts and not b.in_chrome
    }
    sent = []
    for i, chunk in enumerate(chunks_):
        group = prices.intersection(re.findall(r"^(b\d{4,}) \| ", chunk, re.M))
        if group and 2 * len(group - claimed) >= len(group):
            sent.append(i)
    return sent


def replay(page: Any, stage: str) -> dict[str, Any] | None:
    gold = gold_page(page.label)
    if not gold.scorable:
        return None
    html = page.html.read_text(errors="replace")
    blocks = segment(html)
    raw = import_module("devset").saved_answers(text_hash(blocks))
    inputs = chunks(blocks)
    if raw is None or len(raw) != len(inputs):
        return None
    base = tk.propose(blocks)
    initial = list(llm_stream(blocks, [tk.as_output(base)], html).validation.verdicts)
    accepted = [v for v in initial if v.decision == "accept"]
    routes = {"v5": base}
    if stage == "baseline":
        alt = layouts.alternatives(blocks, html, base, accepted)
        routes["reviewed"] = layouts.reconcile_records(
            blocks, base, alt["records"][len(base) :], accepted
        )
    else:
        exact = reconcile(blocks, html, base, accepted)
        routes["exact"] = exact
        if stage in ("english", "cascade"):
            alt = layouts.alternatives(blocks, html, base, accepted)
            english = layouts.adjacent_english(blocks, alt["bilingual"])
            routes["english"] = english
            routes["combined"] = [
                e if x == p else x for p, x, e in zip(base, exact, english, strict=True)
            ]
    result: dict[str, Any] = {"page": page.page_id, "format": gold.format, "chunks": len(inputs)}
    for route, rows in routes.items():
        output = tk.as_output(rows)
        vs = (
            initial
            if rows == base
            else list(llm_stream(blocks, [output], html).validation.verdicts)
        )
        sent = residual(inputs, blocks, vs) if stage == "cascade" else []
        if sent:
            answers = [output, *(parse_output(raw[i]) for i in sent)]
            vs = list(llm_stream(blocks, answers, html).validation.verdicts)
        result[route] = {"c": dict(score_verdicts(gold, vs)), "sent": len(sent)}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["baseline", "exact", "english", "cascade"])
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    loader = import_module("devset")
    path = Path(loader.MAIN) / "var/text-first/out/bench-v5.jsonl"
    ref = {
        r["page"]: r
        for r in map(json.loads, path.read_text().splitlines())
        if r["scorable"] and r["has_answers"]
    }
    pages = loader.pages()
    with ProcessPoolExecutor(args.workers) as pool:
        results = [r for r in pool.map(replay, pages, [args.stage] * len(pages)) if r]
    if len(results) != 330 or set(ref) != {r["page"] for r in results}:
        raise ValueError("dev cohort differs from benchmark")
    for r in results:
        original = ref[r["page"]]
        expected = (
            original["sweep"]["t0.5"]
            if args.stage == "cascade"
            else {"c": original["tk"], "sent": 0}
        )
        if r["v5"] != expected:
            raise ValueError(f"v5 replay discrepancy on {r['page']}")
    if args.stage == "baseline":
        c = sum((Counter(r["reviewed"]["c"]) for r in results), Counter())
        if (
            c["found_price"],
            c["found_kept"],
            round(
                c["accepted_price_exact"]
                / (c["accepted_matched_priced"] + c["accepted_unmatched"]),
                5,
            ),
        ) != (19597, 18287, 0.85551):
            raise ValueError("reviewed record replay differs from #221")
    for r in results:
        print(json.dumps(r))


if __name__ == "__main__":
    main()
