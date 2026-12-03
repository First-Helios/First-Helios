"""Describe saved application/json payloads independently of candidate acceptance."""

from __future__ import annotations

from collections import Counter
from typing import Any

from scripts.p8_41.reader import decode, walk


def census(tags: list[str]) -> dict[str, Any]:
    forms: Counter[str] = Counter()
    plans = 0
    parsed = 0
    variants = 0
    for s in tags:
        root = decode(s)
        parsed += int(root is not None)
        for path, d in walk(root):
            if not isinstance(d, dict) or not isinstance(d.get("name") or d.get("title"), str):
                continue
            if "featureList" in d and "billing" in d:
                plans += 1
            if not any("item" in str(k).lower() for k in path):
                continue
            if "priceVariants" in d:
                variants += 1
            if any(str(k).lower() in {"modifiers", "variants", "menu_modifiers"} for k in path):
                continue
            if "priceInfo" in d or "priceVariants" in d:
                forms["price object or variants"] += 1
            elif "unit_price" in d:
                forms["unit price"] += 1
            elif "price" in d and "priceTagline" in d:
                forms["integer and formatted price"] += 1
            elif any(k in d for k in ("tier_1_price", "happy_hour_price")):
                forms["conditional tier"] += 1
    source = next((k for k, v in forms.most_common() if v >= 2), None)
    return {
        "state_shape": source
        or ("plan catalog" if plans else "configuration or metadata" if tags else "no tag"),
        "menu_records": sum(forms.values()),
        "variant_parents": variants,
        "decoded_tags": parsed,
    }
