"""Print source windows for paired disagreements and candidate size mismatches."""

import json

from packages.helios_parsing.evaluation import gold_page
from packages.helios_parsing.validator import parse_amount
from scripts.benchmarks.qwen4_menu import DATA, OUT

comparison = json.loads((OUT / "comparison.json").read_text())
models = {m: json.loads((OUT / m / "scores.json").read_text()) for m in ("baseline", "candidate")}
for kind in ("candidate_only", "baseline_only"):
    for pid, i, amt in comparison["full"][kind]:
        gold = gold_page(json.loads((DATA / "labels-blind" / f"{pid}.json").read_text())).items[i]
        rows = {
            m: [a["row"] for a in scores[pid]["full"]["accepted"] if a["gold_index"] == i]
            for m, scores in models.items()
        }
        lines = (DATA / "blocks" / f"{pid}.txt").read_text().splitlines()
        idx = next(
            (j for j, line in enumerate(lines) if line.startswith(str(gold.block) + " |")), None
        )
        source = lines[max(0, idx - 2) : idx + 5] if idx is not None else []
        print(kind, pid, amt, gold.name, [(p.variant, p.amount) for p in gold.prices], rows, source)
for pid in models["candidate"]:
    gold = gold_page(json.loads((DATA / "labels-blind" / f"{pid}.json").read_text()))
    for m, scores in models.items():
        for a in scores[pid]["full"]["accepted"]:
            if a["gold_index"] is None:
                continue
            item = gold.items[a["gold_index"]]
            if len(item.prices) < 2:
                continue
            row = a["row"]
            for p in item.prices:
                if (
                    p.variant
                    and row["variant"]
                    and p.variant.casefold() == row["variant"].casefold()
                    and parse_amount(p.amount) != parse_amount(row["amount"])
                ):
                    print(
                        "size-check",
                        pid,
                        m,
                        item.name,
                        row,
                        [(p.variant, p.amount) for p in item.prices],
                    )
