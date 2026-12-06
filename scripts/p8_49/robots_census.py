"""P8-49 step 4 census: why each robots_unavailable website is unavailable, under Am 7's options.

Read-only: no database, no site-cache writes. Network: the discovery User-Agent, 1 request/s per
host (a shared pacer), 15 s timeout, bodies capped at MAX_BODY_BYTES.
Per website: robots.txt with every redirect hop recorded (any host, up to 5 hops: RFC 9309
§2.3.1.2), then the homepage's own redirect chain (same rule).

    python var/p8-49/robots_census.py var/p8-49/ru_websites.txt var/p8-49/census.jsonl
"""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

sys.path.insert(0, "/app")

import httpx  # noqa: E402
from protego import Protego  # noqa: E402

from apps.discovery.resolve_urls import _USER_AGENT as UA  # noqa: E402
from apps.discovery.web_client import MAX_BODY_BYTES, MAX_CRAWL_DELAY_S  # noqa: E402

LOCK = threading.Lock()
LAST: dict[str, float] = {}
HOST_LOCKS: dict[str, threading.Lock] = {}


def pace(host: str) -> None:
    with LOCK:
        lock = HOST_LOCKS.setdefault(host, threading.Lock())
    lock.acquire()
    try:
        wait = LAST.get(host, 0.0) + 1.05 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        LAST[host] = time.monotonic()
    finally:
        lock.release()


def classify(error: Exception) -> str:
    text = repr(error).lower()
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if "ssl" in text or "certificate" in text or "tls" in text:
        return "tls"
    if "name or service not known" in text or "no address" in text or "nodename" in text:
        return "dns"
    if "temporary failure in name resolution" in text:
        return "dns_temp"
    if "refused" in text:
        return "refused"
    if "reset" in text or isinstance(error, httpx.RemoteProtocolError):
        return "reset"
    return "network_other"


def chain(client: httpx.Client, url: str, *, max_hops: int = 5) -> dict[str, object]:
    hops: list[dict[str, object]] = []
    current = url
    for _ in range(max_hops + 1):
        host = (urlsplit(current).hostname or "").lower()
        pace(host)
        try:
            with client.stream("GET", current) as response:
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BODY_BYTES:
                        break
                hop = {"url": current[:200], "status": response.status_code, "bytes": len(body)}
                hops.append(hop)
                if 300 <= response.status_code < 400 and "location" in response.headers:
                    current = urljoin(current, response.headers["location"])
                    continue
                return {"hops": hops, "end": "status", "body": body}
        except Exception as error:  # noqa: BLE001 - a census records whatever happened
            hops.append(
                {"url": current[:200], "error": classify(error), "detail": repr(error)[:160]}
            )
            return {"hops": hops, "end": "error"}
    return {"hops": hops, "end": "too_many_redirects"}


def site(website: str) -> dict[str, object]:
    split = urlsplit(website)
    start = (split.hostname or "").lower().removeprefix("www.")
    out: dict[str, object] = {"website": website}
    with httpx.Client(headers={"User-Agent": UA}, timeout=15.0, follow_redirects=False) as client:
        robots = chain(client, f"{split.scheme}://{split.netloc}/robots.txt")
        body = cast("bytes", robots.pop("body", b""))
        robots_hops = cast("list[dict[str, Any]]", robots["hops"])
        final = robots_hops[-1]
        out["robots_hops"] = robots_hops
        out["robots_end"] = robots["end"]
        out["robots_left_host"] = any(
            (urlsplit(str(h["url"])).hostname or "").lower().removeprefix("www.") != start
            for h in robots_hops
        )
        if robots["end"] == "status":
            status = int(final["status"])
            out["robots_status"] = status
            out["robots_too_large"] = len(body) > MAX_BODY_BYTES
            if 200 <= status < 300 and not out["robots_too_large"]:
                rules = Protego.parse(body.decode("utf-8", errors="ignore"))
                out["allows_root"] = rules.can_fetch(f"https://{start}/", UA)
                delay = rules.crawl_delay(UA)
                out["crawl_delay_too_long"] = delay is not None and delay > MAX_CRAWL_DELAY_S
        else:
            out["robots_error"] = final.get("error")
        home = chain(client, website)
        home.pop("body", None)
        home_hops = cast("list[dict[str, Any]]", home["hops"])
        out["home_hops"] = home_hops
        out["home_end"] = home["end"]
        last = home_hops[-1]
        out["home_status"] = last.get("status")
        out["home_error"] = last.get("error")
        out["home_left_host"] = any(
            (urlsplit(str(h["url"])).hostname or "").lower().removeprefix("www.") != start
            for h in home_hops
        )
    return out


websites = [w.strip() for w in Path(sys.argv[1]).read_text().splitlines() if w.strip()]
done_path = Path(sys.argv[2])
try:
    finished = {
        json.loads(x)["website"] for x in done_path.read_text(encoding="utf-8").splitlines()
    }
except FileNotFoundError:
    finished = set()
websites = [w for w in websites if w not in finished]
with done_path.open("a", encoding="utf-8") as handle, ThreadPoolExecutor(32) as pool:
    for done, future in enumerate(as_completed([pool.submit(site, w) for w in websites]), 1):
        row = future.result()
        handle.write(json.dumps(row) + "\n")
        handle.flush()
        if done % 50 == 0:
            print(f"{done}/{len(websites)}", flush=True)
print("done", len(websites))
