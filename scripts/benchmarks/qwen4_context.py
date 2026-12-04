"""Check every rendered prompt, including a possible sparse retry, against the slot limit."""

# ruff: noqa: S101 - benchmark integrity assertions are part of the replay checks.

import json
import sys

import httpx

from packages.helios_parsing.output import parse_output
from packages.helios_parsing.prompt import SYSTEM_PROMPT, sparse_retry, token_cap
from scripts.benchmarks.qwen4_menu import OUT, pages

model = sys.argv[1]
port = {"baseline": 19083, "candidate": 19084}[model]
checks = []
with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60) as client:
    ctx = client.get("/props").json()["default_generation_settings"]["n_ctx"]
    for pid, chunks in pages("smoke") + pages("heldout"):
        for idx, chunk in enumerate(chunks):
            prompt = sparse_retry(chunk, parse_output('{"sections":[]}')) or chunk
            body = {
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                "chat_template_kwargs": {"enable_thinking": False},
            }
            reply = client.post("/apply-template", json=body)
            reply.raise_for_status()
            tokenized = client.post(
                "/tokenize",
                json={
                    "content": reply.json()["prompt"],
                    "add_special": True,
                    "parse_special": True,
                },
            )
            tokenized.raise_for_status()
            n = len(tokenized.json()["tokens"])
            checks.append(
                {
                    "page": pid,
                    "chunk": idx,
                    "input": n,
                    "cap": token_cap(chunk),
                    "margin": ctx - n - token_cap(chunk),
                }
            )
(OUT / model / "context.json").write_text(json.dumps(checks))
print(len(checks), min(c["margin"] for c in checks))
assert all(c["margin"] >= 0 for c in checks)
