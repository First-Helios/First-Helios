"""Run from the benchmark worktree with PYTHONPATH=. and the original checkout's venv."""

# ruff: noqa: S101 - benchmark integrity assertions are part of the replay checks.

import concurrent.futures
import hashlib
import json
import os
import sys
import time
from importlib import import_module
from pathlib import Path
from typing import Any

from apps.menu_pipeline.llama_client import LlamaClient, http_client
from packages.helios_parsing.chunking import chunks
from packages.helios_parsing.evaluation import gold_page
from packages.helios_parsing.prompt import GRAMMAR, SYSTEM_PROMPT, token_cap
from packages.helios_parsing.segment import segment, text_hash

MAIN = Path(os.environ.get("HELIOS_ORIGINAL", "../First-Helios")).resolve()
DATA = MAIN / "var/text-first/p8-38/heldout/set"
OUT = Path(os.environ.get("HELIOS_BENCH_OUT", "var/qwen-bench"))
# Each benchmark server listens on loopback; the Pi run reaches its port through an SSH tunnel.
HOST = os.environ.get("HELIOS_BENCH_HOST", "127.0.0.1")
MODELS = {
    "baseline": (19083, "Qwen3-4B-Instruct-2507-Q4_0.gguf"),
    "candidate": (19084, "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"),
    "iq2xxs": (19085, "Qwen4-35B-A3B-UD-IQ2_XXS-00001-of-00002.gguf"),
}
sys.path.append(str(MAIN / "var/text-first"))
# The frozen dev loader lives in the gitignored var/ tree, as in scripts/p8_39.
devset = import_module("devset")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pages(mode: str) -> list[tuple[str, list[str]]]:
    draw = json.loads((DATA / "draw.json").read_bytes())
    assert (
        digest((DATA / "draw.json").read_bytes()) == (DATA / "draw.sha256").read_text().split()[0]
    )
    assert (
        digest((DATA / "draw.json").read_bytes())
        == "2db302da25eb01ba7b9da505cb65fe1ec4418e76692c87d86c5463a73b3e8751"
    )
    assert digest((DATA.parent / "pool.json").read_bytes()) == draw["pool_sha256"]
    manifest = (DATA / "labels-blind.sha256").read_bytes()
    assert (
        digest(manifest) == "82d13ef01796180670c1374f85f4099ecd7353820afa0c00aa3ebdea3ae8618b"
        and len(manifest.splitlines()) == 50
    )
    for line in manifest.decode().splitlines():
        sha, name = line.split()
        assert digest((DATA / "labels-blind" / name).read_bytes()) == sha
    if mode == "smoke":
        selected: dict[int, tuple[str, list[str]]] = {}
        for p in devset.pages():
            ch = chunks(segment(p.html.read_text()))
            if len(ch) in (1, 2) and len(ch) not in selected and any("$" in c for c in ch):
                selected[len(ch)] = (p.page_id, ch)
            if len(selected) == 2:
                break
        return list(selected.values())
    result = []
    prices = 0
    for d in draw["pages"]:
        pid = d["page_id"]
        blocks = segment((DATA / "pages" / f"{pid}.html").read_text())
        assert text_hash(blocks) == d["text_hash"]
        assert (
            "".join(f"{b.id} | {b.text}\n" for b in blocks)
            == (DATA / "blocks" / f"{pid}.txt").read_text()
        )
        gold = gold_page(json.loads((DATA / "labels-blind" / f"{pid}.json").read_text()))
        if gold.scorable:
            result.append((pid, chunks(blocks)))
            prices += sum(len(i.prices) for i in gold.items)
    print(
        f"{len(result)} pages, {prices} prices, {sum(len(c) for _, c in result)} chunks", flush=True
    )
    return result


def run(model: str, mode: str) -> None:
    port, filename = MODELS[model]
    base = f"http://{HOST}:{port}"
    jobs = pages(mode)
    folder = OUT / model / mode
    folder.mkdir(parents=True, exist_ok=True)
    with http_client() as http, concurrent.futures.ThreadPoolExecutor(2) as pool:
        client = LlamaClient(http, base_url=base)
        client.check_model(filename)
        props = http.get(base + "/props").json()
        (folder / "props.json").write_text(json.dumps(props))

        def extract(chunk: str) -> dict[str, Any]:
            info: dict[str, Any] = {"sha256": digest(chunk.encode()), "cap": token_cap(chunk)}
            try:
                r = client.extract_chunk(chunk)
                info.update(
                    r.record(),
                    recovered=r.output.recovered,
                    resent=r.resent,
                    priced_rows=r.output.priced_rows,
                )
            except Exception as e:
                info["error"] = repr(e)
            return info

        for pid, ch in jobs:
            path = folder / f"{pid}.json"
            if path.exists():
                raise FileExistsError(path)
            started = time.monotonic()
            answers = list(pool.map(extract, ch))
            row: dict[str, Any] = {
                "page": pid,
                "chunks": answers,
                "wall_s": time.monotonic() - started,
                "prompt_sha": digest(SYSTEM_PROMPT.encode()),
                "grammar_sha": digest(GRAMMAR.encode()),
            }
            path.write_text(json.dumps(row))
            print(
                pid,
                round(row["wall_s"], 2),
                [(r.get("finish"), r.get("priced_rows"), r.get("error")) for r in answers],
                flush=True,
            )


if __name__ == "__main__":
    if sys.argv[1] == "verify":
        pages("heldout")
    else:
        run(*sys.argv[1:])
