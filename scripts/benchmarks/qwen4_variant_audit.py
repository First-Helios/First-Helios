"""Flag accepted prices whose explicit size belongs to a different amount for the matched item."""

import json
from typing import Any

from packages.helios_parsing.evaluation import gold_page
from packages.helios_parsing.validator import norm_tokens, parse_amount
from scripts.benchmarks.qwen4_menu import DATA, OUT


def flags(model: str) -> list[dict[str, Any]]:
    pages = json.loads((OUT / model / "scores.json").read_text())
    result = []
    for pid, scores in pages.items():
        gold = gold_page(json.loads((DATA / "labels-blind" / f"{pid}.json").read_text()))
        for a in scores["full"]["accepted"]:
            if a["gold_index"] is None:
                continue
            item = gold.items[a["gold_index"]]
            row = a["row"]
            if len(item.prices) < 2 or not row["variant"]:
                continue
            variant = norm_tokens(row["variant"])
            # Some repaired rows include the option's printed amount in its label.
            matching = [
                p
                for p in item.prices
                if p.variant
                and variant in (norm_tokens(p.variant), norm_tokens(f"{p.variant} {p.amount}"))
            ]
            if matching and all(
                parse_amount(p.amount) != parse_amount(row["amount"]) for p in matching
            ):
                result.append(
                    {
                        "page": pid,
                        "gold": item.name,
                        "prices": [(p.variant, p.amount) for p in item.prices],
                        "accepted": a,
                    }
                )
    return result


if __name__ == "__main__":
    for model in ("baseline", "candidate"):
        if (OUT / model / "scores.json").exists():
            checked = flags(model)
            (OUT / model / "variant-flags.json").write_text(json.dumps(checked, indent=2))
            print(model, len(checked))
