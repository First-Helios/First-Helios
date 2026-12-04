"""Time the corrected fallback's selected chunks with the same fresh-call client."""

import concurrent.futures
import json
import sys
import time

from apps.menu_pipeline.llama_client import LlamaClient, http_client
from scripts.benchmarks.qwen4_menu import OUT, pages

model = sys.argv[1]
jobs = pages("heldout")
scores = json.loads((OUT / model / "scores.json").read_text())
spec = {
    "baseline": (19083, "Qwen3-4B-Instruct-2507-Q4_0.gguf"),
    "candidate": (19084, "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"),
}
port, filename = spec[model]
target = OUT / model / "selected-timing"
target.mkdir(exist_ok=False)
with http_client() as http, concurrent.futures.ThreadPoolExecutor(2) as pool:
    client = LlamaClient(http, base_url=f"http://127.0.0.1:{port}")
    client.check_model(filename)
    for pid, chunk_list in jobs:
        selected = scores[pid]["selected"]
        start = time.monotonic()
        results = list(pool.map(client.extract_chunk, [chunk_list[i] for i in selected]))
        elapsed = time.monotonic() - start
        (target / f"{pid}.json").write_text(
            json.dumps(
                {"selected": selected, "wall_s": elapsed, "chunks": [r.record() for r in results]}
            )
        )
        print(pid, len(selected), elapsed, flush=True)
