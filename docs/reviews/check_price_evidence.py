"""Check a trusted, restored Helios database and its matching menu-page archive.

From the repo root, set DATABASE_URL to the restored copy and run
    python -m docs.reviews.check_price_evidence --base-dir /path/containing/var

Checks menu-page bundle and capture hashes, plus the spans behind current Gold prices.
Also counts price rows whose exact segmented text was read successfully at the same
final URL in the 45 days before the Gold instant. This does not validate the sales channel.
Prints counts and up to 20 examples per issue, with no page text. Exits 1 for incomplete
or corrupt evidence. Image names, BIN codes and large bare PDF numbers are review hints.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import zlib
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text

from apps.menu_pipeline.bundle import Bundle
from packages.helios_core.db.session import get_engine
from packages.helios_core.provenance.validation import capture_excerpt_hash, parse_capture_locator
from packages.helios_parsing.segment import text_hash

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

type Span = tuple[int, str, str]

_PATH = re.compile(r"var/replay/menu-page/[0-9]{4}/[0-9]{2}/([a-f0-9]{64})\.json\.gz")
_IMAGE = re.compile(r"\.(?:jpg|jpeg|gif|png|webp|avif|svg)\b", re.IGNORECASE)
_BIN = re.compile(r"\bBIN\s*[:#]?\s*$", re.IGNORECASE)
_FILES = text("""
    SELECT c.bundle_path, c.content_hash, count(*) FROM bronze.capture c
    JOIN bronze.source s ON s.id = c.source_id
    WHERE s.namespace = 'menu-page' AND (c.bundle_path IS NOT NULL OR c.outcome = 'succeeded')
    GROUP BY c.bundle_path, c.content_hash ORDER BY c.bundle_path, c.content_hash
""")
_SPANS = text("""
    WITH ids AS (
        SELECT DISTINCT unnest(price_evidence_ids) AS id FROM gold.current_menu
        WHERE price_state = 'priced'
    )
    SELECT ids.id, c.bundle_path, e.locator, e.excerpt_hash
    FROM ids LEFT JOIN bronze.evidence e ON e.id = ids.id
    LEFT JOIN bronze.capture c ON c.id = e.capture_id
    ORDER BY ids.id
""")
_RECENT = text("""
    WITH gold AS (SELECT max(effective_instant) AS at FROM gold.current_menu)
    SELECT DISTINCT c.bundle_path
    FROM bronze.capture c JOIN bronze.source s ON s.id = c.source_id CROSS JOIN gold
    WHERE s.namespace = 'menu-page' AND c.bundle_path IS NOT NULL AND c.outcome = 'succeeded'
      AND c.fetched_at BETWEEN gold.at - interval '45 days' AND gold.at
""")
_PRICES = text("""
    SELECT c.bundle_path, count(*) AS priced_rows
    FROM gold.current_menu g
    LEFT JOIN menu.menu_page p ON p.id = g.price_page_id
    LEFT JOIN bronze.source_record_version v ON v.id = p.source_record_version_id
    LEFT JOIN bronze.capture c ON c.id = v.capture_id
    WHERE g.price_state = 'priced'
    GROUP BY c.bundle_path
""")


def read_references(conn: Connection, files: dict[str, list[Span]]) -> tuple[list[int], int]:
    missing = []
    for number, path, locator, digest in conn.execute(_SPANS):
        if path not in files or not locator or not digest:
            missing.append(number)
        else:
            files[path].append((number, locator, digest))
    no_ids = conn.scalar(
        text("""
            SELECT count(*) FROM gold.current_menu
            WHERE price_state = 'priced' AND coalesce(cardinality(price_evidence_ids), 0) = 0
        """)
    )
    return missing, int(no_ids or 0)


def read_bundle(root: Path, path: str) -> Bundle:
    match = _PATH.fullmatch(path)
    if not match:
        raise ValueError("unexpected path")
    target = (root / path).resolve(strict=True)
    if not target.is_relative_to(root):
        raise ValueError("outside archive")
    data = gzip.decompress(target.read_bytes())
    if hashlib.sha256(data).hexdigest() != match[1]:
        raise ValueError("digest mismatch")
    return Bundle.from_json(data)


def capture_hash(bundle: Bundle) -> str:
    # PDFs have both a body and a derived DOM. The capture hashes the original PDF bytes.
    if bundle.body is not None:
        content = bundle.body
    elif bundle.rendered_dom is not None:
        content = bundle.rendered_dom.encode("utf-8", errors="ignore")
    else:
        raise ValueError("no capture content")
    return "sha256:" + hashlib.sha256(content).hexdigest()


def review_hint(bundle: Bundle, block: str, start: int, end: int) -> str | None:
    excerpt = block[start:end]
    if not re.search(r"\d", excerpt):
        return None
    if _IMAGE.search(block):
        return "image_candidates"
    if excerpt.isdecimal() and _BIN.search(block[:start]):
        return "bin_candidates"
    pdf = "pdf" in bundle.content_type.lower() or (bundle.body or b"").startswith(b"%PDF-")
    if pdf and re.fullmatch(r"[1-9][0-9]{2}", excerpt):
        return "pdf_candidates"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", type=Path, default=Path())
    root = parser.parse_args().base_dir.resolve(strict=True)
    hashes: dict[str, Counter[str | None]] = defaultdict(Counter)
    missing_files = 0
    with get_engine().connect() as conn:
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        for path, expected_hash, total in conn.execute(_FILES):
            if path is None:
                missing_files += total
            else:
                hashes[path][expected_hash] += total
        files: dict[str, list[Span]] = {path: [] for path in hashes}
        missing, no_ids = read_references(conn, files)
        recent = set(conn.scalars(_RECENT))
        prices: dict[str | None, int] = dict(conn.execute(_PRICES).tuples().all())

    counts = Counter(
        files=len(files),
        successful_captures_without_file=missing_files,
        files_with_current_prices=sum(bool(spans) for spans in files.values()),
        priced_rows=sum(prices.values()),
        missing_references=len(missing),
        priced_rows_without_ids=no_ids,
        priced_rows_without_file=sum(n for path, n in prices.items() if path not in files),
    )
    fingerprints = {}
    recent_text = set()
    examples: dict[str, list[int | str]] = defaultdict(list)
    examples["missing_references"].extend(missing[:20])
    for path, spans in files.items():
        try:
            bundle = read_bundle(root, path)
            blocks = {block.id: block.text for block in bundle.blocks}
            if len(blocks) != len(bundle.blocks):
                raise ValueError("ambiguous block identifier")
            verified = hashes[path][capture_hash(bundle)]
            counts["verified_capture_hashes"] += verified
            if verified != hashes[path].total():
                counts["bad_capture_hashes"] += hashes[path].total() - verified
                if len(examples["bad_capture_hashes"]) < 20:
                    examples["bad_capture_hashes"].append(path)
            if path in prices or path in recent:
                key = (bundle.segmenter, bundle.url, text_hash(list(bundle.blocks)))
                fingerprints[path] = key
                if path in recent:
                    recent_text.add(key)
        except (OSError, EOFError, ValueError, zlib.error, TypeError, AttributeError, KeyError):
            counts["bad_files"] += 1
            counts["unchecked_spans"] += len(spans)
            if len(examples["bad_files"]) < 20:
                examples["bad_files"].append(path if _PATH.fullmatch(path) else "invalid path")
            continue
        for number, locator, digest in spans:
            try:
                version, block_id, start, end = parse_capture_locator(locator)
                block = blocks[block_id]
                if version != bundle.segmenter or capture_excerpt_hash(block, locator) != digest:
                    raise ValueError("span mismatch")
            except (KeyError, TypeError, AttributeError, ValueError):
                counts["bad_spans"] += 1
                if len(examples["bad_spans"]) < 20:
                    examples["bad_spans"].append(number)
                continue
            counts["verified_spans"] += 1
            if hint := review_hint(bundle, block, start, end):
                counts[hint] += 1
                if len(examples[hint]) < 20:
                    examples[hint].append(number)

    counts["priced_rows_with_recent_text"] = sum(
        n
        for path, n in prices.items()
        if path in fingerprints and fingerprints[path] in recent_text
    )
    print(json.dumps({"counts": counts, "examples": examples}, indent=2, sort_keys=True))
    errors = (
        "missing_references",
        "successful_captures_without_file",
        "bad_capture_hashes",
        "priced_rows_without_ids",
        "priced_rows_without_file",
        "bad_files",
        "bad_spans",
    )
    return int(any(counts[name] for name in errors))


if __name__ == "__main__":
    raise SystemExit(main())
