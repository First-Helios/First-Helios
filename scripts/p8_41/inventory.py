"""Offline replay. Requires the reviewed dev loader on PYTHONPATH."""

from __future__ import annotations

import argparse
import gzip
import json
import pickle
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence
    from decimal import Decimal

    from packages.helios_parsing.evaluation import GoldPage
    from packages.helios_parsing.validator import Verdict

from packages.helios_parsing import jsonld, text_toolkit
from packages.helios_parsing.chunking import chunks
from packages.helios_parsing.evaluation import gold_page, match, score_verdicts
from packages.helios_parsing.output import parse_output
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.segment import segment, text_hash
from packages.helios_parsing.validator import parse_amount, validate


def priced(gold: GoldPage, verdicts: Sequence[Verdict]) -> set[tuple[int, Decimal]]:
    result = set()
    for v in verdicts:
        if v.decision != "accept":
            continue
        i = match(v.row, gold.items)
        amount = parse_amount(v.row.amount)
        if (
            i is not None
            and amount is not None
            and amount in {parse_amount(p.amount) for p in gold.items[i].prices}
        ):
            result.add((i, amount))
    return result


class ScriptTags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.payloads: list[str] = []
        self.active = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.active = (dict(attrs).get("type") or "").strip().lower() == "application/json"
            if self.active:
                self.payloads.append("")

    def handle_data(self, data: str) -> None:
        if self.active:
            self.payloads[-1] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.active = False


def scripts(html: str) -> list[str]:
    parser = ScriptTags()
    parser.feed(html)
    parser.close()
    return parser.payloads


def replay(page: Any, cache: Path) -> tuple[Any, ...]:
    gold = gold_page(page.label)
    html = page.html.read_text(errors="replace")
    blocks = segment(html)
    raw = import_module("devset").saved_answers(text_hash(blocks))
    if not gold.scorable or raw is None or len(raw) != len(chunks(blocks)):
        raise ValueError(f"Unaligned answers on {page.page_id}")
    items = jsonld.menu_items(html)
    ld = validate(blocks, jsonld.validator_rows(items)).verdicts
    model = llm_stream(blocks, [parse_output(r) for r in raw], html).validation.verdicts
    text = llm_stream(
        blocks, [text_toolkit.as_output(text_toolkit.propose(blocks))], html
    ).validation.verdicts
    tags = scripts(html)
    with gzip.open(cache / (page.page_id + ".pkl.gz"), "wb") as f:
        pickle.dump((gold, blocks, ld, model, text, tags, jsonld.json_ld_objects(html)), f)
    pairs = priced(gold, ld)
    return (
        page.page_id,
        bool(jsonld.json_ld_objects(html)),
        bool(items),
        bool(pairs),
        len(pairs),
        len(pairs - priced(gold, text)) if pairs else 0,
        bool(tags),
        score_verdicts(gold, model),
        score_verdicts(gold, text),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    args.cache.mkdir(exist_ok=True, parents=True)
    loader = import_module("devset")
    ref = {
        r["page"]: r
        for r in map(
            json.loads, (loader.MAIN / "var/text-first/out/bench-v5.jsonl").read_text().splitlines()
        )
        if r["scorable"] and r["has_answers"]
    }
    pages = [p for p in loader.pages() if p.page_id in ref]
    if len(ref) != 330 or len(pages) != 330:
        raise ValueError("dev cohort changed")
    with ProcessPoolExecutor(10) as pool:
        rows = list(pool.map(partial(replay, cache=args.cache), pages))
    for pid, *_, model, text in rows:
        if model != ref[pid]["llm"] or text != ref[pid]["tk"]:
            raise ValueError(f"stream counters differ on {pid}")
    counts = tuple(map(sum, zip(*(r[1:7] for r in rows), strict=True)))
    print(counts)
    if counts != (155, 34, 24, 1402, 236, 84):
        raise ValueError(f"inventory changed: {counts}")


if __name__ == "__main__":
    main()
