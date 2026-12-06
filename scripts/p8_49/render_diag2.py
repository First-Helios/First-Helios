"""P8-49 diagnostic: which process grows when the Miranda's Cafe product page renders.

Run in a capped one-off worker container under xvfb-run (never against a running scan):
    python var/p8-49/render_diag2.py --out var/p8-49/diag1 [--hold 600] [--url URL]

Renders through the real BrowserRenderer (same robots/request policy), instrumented:
- a sampler thread writes per-process RSS/PSS (python, chromium browser, renderer, gpu,
  network/utility), the cgroup's memory.current + memory.stat (anon/shmem/file) and
  /dev/shm use every second -> <out>/proc.tsv;
- every request the policy decides -> <out>/requests.jsonl (t, url, kind, verdict);
- after the settle wait, instead of reading page.content() at once, polls CDP
  Performance.getMetrics + Memory.getDOMCounters every 2 s for --hold seconds, timing each
  call (a call that blocks means the renderer's main thread is busy) -> <out>/cdp.jsonl;
  then page.content() as the renderer would.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, "/app")

from apps.discovery.resolve_urls import _USER_AGENT  # noqa: E402
from apps.discovery.web_client import CaptureFailure, HostState  # noqa: E402
from apps.menu_pipeline import render  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Callable

URL = (
    "https://www.mirandascafe.com/product/"
    "3-musketeers-chocolate-singles-size-candy-bar-1-92-ounce-bar/375"
)
parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--hold", type=float, default=600.0)
parser.add_argument("--url", default=URL)
ns = parser.parse_args()
ns.out.mkdir(parents=True, exist_ok=True)
T0 = time.monotonic()
STOP = threading.Event()


def now() -> float:
    return round(time.monotonic() - T0, 2)


def log(name: str, row: dict[str, object]) -> None:
    with (ns.out / name).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"t": now(), **row}) + "\n")


def kind_of(pid: int, cmd: list[str]) -> str | None:
    if pid == os.getpid():
        return "python"
    if len(cmd) == 1 and " " in cmd[0]:  # Chromium rewrites a child's argv into one string
        cmd = cmd[0].split()
    if not cmd:
        return None
    exe = Path(cmd[0]).name
    if "chrom" not in exe and "headless_shell" not in exe:
        return {"Xvfb": "xvfb", "node": "pw-driver"}.get(exe)
    flags = dict(a[2:].split("=", 1) for a in cmd if a.startswith("--") and "=" in a)
    kind = flags.get("type", "browser")
    if kind == "utility":
        return "utility:" + flags.get("utility-sub-type", "?").split(".")[0]
    return kind


def mem(pid: int) -> tuple[int, int]:
    rss = pss = 0
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Rss:"):
                rss = int(line.split()[1])
            elif line.startswith("Pss:"):
                pss = int(line.split()[1])
    except OSError:
        pass
    return rss // 1024, pss // 1024


def cgroup() -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        out["current"] = int(Path("/sys/fs/cgroup/memory.current").read_text()) // 2**20
        for line in Path("/sys/fs/cgroup/memory.stat").read_text().splitlines():
            key, value = line.split()
            if key in {"anon", "shmem", "file", "kernel", "sock", "slab"}:
                out[key] = int(value) // 2**20
    except OSError:
        pass
    st = os.statvfs("/dev/shm")  # noqa: S108 - measured, not written
    out["devshm"] = (st.f_blocks - st.f_bfree) * st.f_frsize // 2**20
    return out


def sampler() -> None:
    with (ns.out / "proc.tsv").open("w", encoding="utf-8", buffering=1) as handle:
        handle.write("t\tcgroup\tprocs\n")
        while not STOP.is_set():
            procs: dict[str, list[int]] = {}
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                try:
                    cmd = (entry / "cmdline").read_bytes().decode().split("\0")
                except OSError:
                    continue
                kind = kind_of(pid, [c for c in cmd if c])
                if kind is None:
                    continue
                rss, pss = mem(pid)
                agg = procs.setdefault(kind, [0, 0, 0])
                agg[0] += 1
                agg[1] += rss
                agg[2] += pss
            handle.write(f"{now()}\t{json.dumps(cgroup())}\t{json.dumps(procs)}\n")
            time.sleep(1.0)


threading.Thread(target=sampler, daemon=True).start()

# -- request log: every decision the real policy makes ---------------------------------
_decide = render.RequestPolicy.decide


def decide(self, url, resource_type, *, main_navigation):  # type: ignore[no-untyped-def]
    verdict = _decide(self, url, resource_type, main_navigation=main_navigation)
    log(
        "requests.jsonl",
        {"url": url[:300], "kind": resource_type, "main": main_navigation, "verdict": verdict},
    )
    return verdict


render.RequestPolicy.decide = decide  # type: ignore[method-assign]

# -- hold after settle: CDP metrics over time, then the renderer's own page.content() ---
_settle = render._settle
PASSES: list[str] = []


def settle(page, session):  # type: ignore[no-untyped-def]
    log("phases.jsonl", {"phase": "settle_start", "url": page.url})
    _settle(page, session)
    log("phases.jsonl", {"phase": "settle_end"})
    if page.url.endswith("/robots.txt"):
        return  # the renderer's own robots.txt read settles too
    PASSES.append(page.url)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Performance.enable")
    # pass 1 aborts sub-requests to hosts whose robots.txt is unread: hold briefly only
    # (and pass 2 may leave hosts pending too: the long hold is for the last pass)
    hold = {1: 10.0, 2: 45.0}.get(len(PASSES), ns.hold)
    deadline = time.monotonic() + hold
    while time.monotonic() < deadline:
        row: dict[str, object] = {}
        for method in ("Performance.getMetrics", "Memory.getDOMCounters"):
            started = time.monotonic()
            try:
                answer = cdp.send(method)
            except session.error as error:
                row[method] = f"error {str(error)[:120]}"
                log("cdp.jsonl", row)
                raise
            row[method + ".s"] = round(time.monotonic() - started, 3)
            if method == "Performance.getMetrics":
                row.update({m["name"]: m["value"] for m in answer["metrics"]})
            else:
                row.update(answer)
        row["url"] = page.url
        log("cdp.jsonl", row)
        page.wait_for_timeout(2000)
    log("phases.jsonl", {"phase": "content_start"})


render._settle = settle


def launcher() -> Callable[[], render.BrowserSession]:
    def launch() -> render.BrowserSession:
        from playwright.sync_api import Error, TimeoutError, sync_playwright  # noqa: A004

        manager = sync_playwright().start()
        browser = manager.chromium.launch(headless=False)

        def close() -> None:
            browser.close()
            manager.stop()

        return render.BrowserSession(browser, TimeoutError, Error, close)

    return launch


hosts = HostState()
try:
    with render.BrowserRenderer(user_agent=_USER_AGENT, launch=launcher(), hosts=hosts) as r:
        outcome = r.render(ns.url, pace=hosts.pace)
        result = (
            outcome.reason_code
            if isinstance(outcome, CaptureFailure)
            else f"rendered {len(outcome.text)} chars"
        )
        log("phases.jsonl", {"phase": "done", "result": result, "stats": r.stats.summary()})
except Exception as error:  # noqa: BLE001 - a diagnostic reports whatever happened
    result = f"exception {type(error).__name__}: {str(error)[:160]}"
    log("phases.jsonl", {"phase": "exception", "result": result})
time.sleep(2)
STOP.set()
print(f"result={result} seconds={now()}")
