"""Dev-only set differences, record-level evidence and JSON-LD miss attribution."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import pickle
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from packages.helios_parsing.evaluation import GoldPage
    from packages.helios_parsing.segment import Block
    from packages.helios_parsing.validator import Verdict

from packages.helios_parsing.evaluation import match
from packages.helios_parsing.validator import norm_tokens, parse_amount
from scripts.p8_41.census import census
from scripts.p8_41.reader import embedded, grounded, repaired


def identity(v: Verdict) -> tuple[Any, ...]:
    n, e = v.name_evidence, v.price_evidence
    return (
        n.block_id if n else None,
        tuple(norm_tokens(v.row.item)),
        tuple(norm_tokens(v.row.variant or "")),
        parse_amount(v.row.amount),
        e.locator if e else None,
    )


def counts(
    gold: GoldPage, streams: Sequence[Sequence[Verdict]]
) -> tuple[dict[str, int], set[Any], set[Any], set[Any]]:
    kept: dict[tuple[Any, ...], int | None] = {}
    accepts = {}
    prices = set()
    false = set()
    gold_amounts = [{parse_amount(p.amount) for p in item.prices} for item in gold.items]
    for stream in streams:
        for v in stream:
            if v.decision == "reject" or not v.name_evidence:
                continue
            k = identity(v)
            i = match(v.row, gold.items)
            kept.setdefault(k[:2], i)
            if v.decision == "accept" and k not in accepts:
                correct = i is not None and k[3] in gold_amounts[i]
                accepts[k] = correct
                if correct:
                    prices.add((i, k[3]))
                else:
                    false.add(k)
    found = set(kept.values()) - {None}
    return (
        {
            "pairs": len(prices),
            "items": len(found),
            "exact": sum(accepts.values()),
            "accepted": len(accepts),
            "matched": sum(i is not None for i in kept.values()),
            "kept": len(kept),
        },
        prices,
        found,
        false,
    )


def audit(
    gold: GoldPage, blocks: list[Block], ld: Sequence[Verdict], objs: list[Any], ld_pairs: set[Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    # Reconstruct production walk/input order, keeping script and offer indexes.
    nodes: list[tuple[list[Any], dict[str, Any]]] = []

    def visit(obj: Any, path: list[Any]) -> None:
        if isinstance(obj, list):
            for i, x in enumerate(obj):
                visit(x, [*path, i])
        if isinstance(obj, dict):
            if obj.get("@type") == "MenuItem":
                if str(obj.get("name") or "").strip():
                    nodes.append((path, obj))
                return
            for k, v in obj.items():
                if k != "offers":
                    visit(v, [*path, k])

    visit(objs, [])
    from packages.helios_parsing.jsonld import _amount

    sources: list[tuple[list[Any], Any]] = []
    for path, obj in nodes:
        offers = obj.get("offers")
        accepted: list[tuple[list[Any], Any]] = []
        for offer_no, o in enumerate(offers if isinstance(offers, list) else [offers]):
            if isinstance(o, dict) and (_amount(o.get("price")) or _amount(o.get("lowPrice"))):
                accepted.append(
                    ([*path, "offers", *([offer_no] if isinstance(offers, list) else [])], o)
                )
        sources.extend(accepted or [(path, offers)])
    rows = []
    matches = defaultdict(list)
    by_id = {b.id: b.text for b in blocks}
    for v, (path, raw) in zip(ld, sources, strict=True):
        i = match(v.row, gold.items)
        if i is not None:
            matches[i].append(v)
        n, e = v.name_evidence, v.price_evidence
        rows.append(
            {
                "page": gold.page_id,
                "path": json.dumps(path),
                "name": v.row.item,
                "raw": json.dumps(raw, ensure_ascii=False),
                "parsed": v.row.amount,
                "decision": v.decision,
                "reason": " ".join(v.reasons),
                "name_span": n.locator if n else "",
                "price_span": e.locator if e else "",
                "visible": by_id[n.block_id] if n else "",
                "printed": by_id[e.block_id] if e else "",
                "gold_index": i,
                "gold_amounts": "|".join(p.amount for p in gold.items[i].prices)
                if i is not None
                else "",
            }
        )
    losses = []
    for i, item in enumerate(gold.items):
        for amount in sorted(
            {value for p in item.prices if (value := parse_amount(p.amount)) is not None}
        ):
            if (i, amount) in ld_pairs:
                continue
            vs = matches[i]
            eligible = [v for v in vs if parse_amount(v.row.amount) == amount]
            if eligible:
                stage = "validation: " + ",".join(
                    sorted({v.reasons[0].split()[0] for v in eligible if v.reasons})
                )
            elif not vs:
                stage = "no matching parsed item"
            elif all(v.row.amount is None for v in vs):
                stage = "matched item without parsed price"
            else:
                stage = "amount absent on matched rows"
            losses.append(
                {
                    "page": gold.page_id,
                    "gold_index": i,
                    "name": item.name,
                    "block": item.block,
                    "amount": str(amount),
                    "stage": stage,
                }
            )
    return rows, losses


def measure(page: Any, cache: Path) -> tuple[Any, ...]:
    # Trusted local replay files written by inventory.py.
    with gzip.open(cache / (page.page_id + ".pkl.gz"), "rb") as f:
        gold, blocks, ld, model, text, tags, objs = pickle.load(f)  # noqa: S301
    html = page.html.read_text(errors="replace")
    emb = embedded(tags)
    fix = repaired(objs)
    results = {}
    evidence = []
    extra = {}
    existing = {identity(v) for v in (*model, *ld) if v.decision == "accept"}
    for label, offers in [("repair", fix), ("embedded", emb)]:
        rows = grounded(html, blocks, offers)
        extra[label] = [v for _, v in rows]
        for o, v in rows:
            if not v.name_evidence or not v.price_evidence:
                raise ValueError("priced candidate lacks evidence")
            evidence.append(
                {
                    "page": page.page_id,
                    "reader": label,
                    "path": json.dumps(o.path, ensure_ascii=False),
                    "raw": o.raw,
                    "name": o.name,
                    "variant": o.variant,
                    "amount": str(o.amount),
                    "name_span": v.name_evidence.locator,
                    "price_span": v.price_evidence.locator,
                    "gold_index": match(v.row, gold.items),
                    "new_row": identity(v) not in existing,
                }
            )
    routes = {
        "model": [model],
        "ld": [ld],
        "text": [text],
        "baseline": [model, ld],
        "repair": [model, ld, extra["repair"]],
        "embedded": [model, ld, extra["embedded"]],
        "combined": [model, ld, *extra.values()],
        "ld_repaired": [ld, extra["repair"]],
        "embedded_only": [extra["embedded"]],
        "text_ld": [text, ld],
        "text_combined": [text, ld, *extra.values()],
    }
    stats = {k: counts(gold, vs) for k, vs in routes.items()}
    base, items, false = stats["baseline"][1:]
    for k, (rates, ps, found, fa) in stats.items():
        results[k] = dict(
            **rates,
            gained=len(ps - base),
            lost=len(base - ps),
            false_added=len(fa - false),
            item_gained=len(found - items),
            item_lost=len(items - found),
        )
    by_id = {b.id: b.text for b in blocks}
    for r in evidence:
        pair = (r["gold_index"], parse_amount(r["amount"]))
        r["outcome"] = (
            "baseline credit"
            if pair in base
            else "gain"
            if pair in stats[r["reader"]][1]
            else "no credit"
        )
        for k in ("name", "price"):
            loc = r[k + "_span"].split(":", 2)[2]
            r[k + "_block_text"] = by_id[loc.split("[")[0]]
    audit_rows, losses = audit(gold, blocks, ld, objs, stats["ld"][1]) if ld else ([], [])
    return (
        {
            "page": page.page_id,
            "format": gold.format,
            "tags": len(tags),
            "ld": int(bool(ld)),
            "jsonld": int(bool(objs)),
            **census(tags),
            "proposals": len(emb),
            "repair_offers": len(fix),
            "gold_items": len(gold.items),
            "gold_prices": sum(len(i.prices) for i in gold.items),
            "routes": results,
        },
        evidence,
        audit_rows,
        losses,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    loader = import_module("devset")
    ref = {
        r["page"]
        for r in map(
            json.loads, (loader.MAIN / "var/text-first/out/bench-v5.jsonl").read_text().splitlines()
        )
        if r["scorable"] and r["has_answers"]
    }
    pages = [p for p in loader.pages() if p.page_id in ref]
    if len(pages) != 330:
        raise ValueError("dev cohort")
    args.out.mkdir(exist_ok=True, parents=True)
    with ProcessPoolExecutor(10) as pool:
        results = list(pool.map(partial(measure, cache=args.cache), pages))
    with (args.out / "pages.jsonl").open("w") as f:
        for row, *_ in results:
            print(json.dumps(row), file=f)
    for j, filename in enumerate(["changed", "jsonld", "losses"], 1):
        rows = [r for page in results for r in page[j]]
        with (args.out / (filename + ".csv")).open("w") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
