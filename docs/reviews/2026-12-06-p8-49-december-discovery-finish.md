# P8-49: finishing December discovery: the runaway render, robots.txt we can't use

**Session:** P8-49, 2026-12-05/06. Everything ran on the Orange Pi (master `helios_work`). The
laptop only edited code and ran `make ci`.
**Follows:** [P8-47 December scan](./2026-12-05-p8-47-december-discovery-scan.md) (#247) and ADR-0034
(parallel discovery, #245).

## 1. Summary

| Step | Outcome |
|---|---|
| Deploy | #246 merged, main CI green. Pi deployed to `a1fc88f` (crashed-tab fix). |
| What crashed | Venue 9561's candidate was a Square Online **product page** whose own script loops without end once its product API is allowed. Only Chromium's renderer grows; `page.content()` blocks until the tab dies (§2). |
| Why it was a candidate | The sitemap lists every product page, and the slug's "bar" is a candidate term. Fixed in #248: a product page is never a candidate (ADR-0015 Am 5). 62 saved records are product pages; withdrawal is built in #253 (owner: "yes, withdraw them"). |
| 30 GB end pass | **Not run** (owner, 2026-12-06): more room only delays the kill (§3). A per-pass request cap is proposed instead: ADR-0013 Am 39, #252. |
| ADR-0010 Amendment 7 | Accepted ("crawl immediately"), #249. Built in #250. |
| Latent bug | #246's `render_crashed`/`render_error` weren't valid Capture reasons; a platform page's crash would have stopped a parallel run. Fixed in #251 (§5). |
| Robots run | Deployed `82a1b00`; 774 venues in 34 min, 0 crashes. **2 menu URLs**: 1 plausible (Miranda's online menu), 1 false positive (a vodka brand's cocktail list) (§6). |
| Product pages withdrawn | 38 saved records withdrawn on the master (dry run: 38, nothing else), Menu streams for 34, Gold refreshed (§6). |
| Found on the way | The November Overture release (first taxonomy-era release on the master) carries almost no alternate categories: Gold `venue_category` 21,467 → 15,647 rows (§8). |

## 2. The runaway render: root cause

**Page:** venue 9561 Miranda's Cafe,
`https://www.mirandascafe.com/product/3-musketeers-chocolate-singles-size-candy-bar-1-92-ounce-bar/375`
(a Square Online site, "Weebly/editmysite" assets).
**P8-47:** rendered 1,464 s in segment 2, container grew to 18.4 GB, then `Page.content: Target crashed`.

**Method** (Pi only, one-off worker containers, no scan running): `var/p8-49/render_diag2.py`
(copied to [`scripts/p8_49/render_diag2.py`](../../scripts/p8_49/render_diag2.py)) renders the page through the real `BrowserRenderer` (same robots.txt and request policy). It logs:

- per-process RSS/PSS every second: Python, the Playwright driver, Chromium's browser, renderer,
  GPU and network processes;
- the cgroup's `memory.current` / `memory.stat` and `/dev/shm`;
- every request the policy decides;
- CDP `Performance.getMetrics` + `Memory.getDOMCounters` every 2 s after each pass settles, with
  each call timed.

Container capped at 6 GB. Runs `diag2`–`diag4`. The first two held on the wrong pass. `diag4`
holds 10 s after pass 1, 45 s after pass 2, and then until the end on pass 3.

**What grows: Chromium's renderer process, and nothing else.**

| t (s) | container | renderer RSS | Python | GPU | network |
|---:|---:|---:|---:|---:|---:|
| 25 (pass 2 settled) | 452 MB | 444 MB | 102 MB | 103 MB | 116 MB |
| 92 (pass 3 settled) | 1,202 MB | 923 MB | 106 MB | 96 MB | 128 MB |
| 104 | 2,122 MB | 1,826 MB | 106 MB | 96 MB | 138 MB |
| 116 | 3,109 MB | 2,486 MB | 103 MB | 96 MB | 145 MB |
| 128 | 4,451 MB | 3,406 MB | 100 MB | 96 MB | 146 MB |
| 140 | 5,946 MB | 4,863 MB | 106 MB | 96 MB | 145 MB |
| 146 | 563 MB | (killed) | 106 MB | 93 MB | 141 MB |

- About 100 MB/s, all anonymous memory; `/dev/shm` stayed at 0 and shmem at 7 MB.
- The cgroup OOM killer took the renderer at the cap. Chromium gives renderers `oom_score_adj` 300,
  so within a cgroup the renderer is killed first.
- Our Python process (which holds the captured documents) stayed at ~100 MB.
- This explains why a V8 heap cap (`--max-old-space-size=512`) did not bound it in P8-47.

**Why: the page's own script loops without end once its product API is allowed.** The renderer
renders up to three passes. A sub-request to a host whose robots.txt is unread is aborted; those
robots.txt files are read and the page is rendered again.

| Pass | Requests | What the page did |
|---|---:|---|
| 1 | 10 | Every script on `cdn3.editmysite.com` aborted (robots.txt pending). Static page: 170 nodes, no script. |
| 2 | 127 | Scripts ran (Vue app); the product API on `cdn5.editmysite.com` was still pending. Page idle: 1,179–3,368 nodes, JS heap ~25 MB, container flat ~420 MB. |
| 3 | 4,942 in ~70 s | Product API allowed: the product component re-mounts ~11 times a second, each time fetching `…/products/375` (alternating the store-location and plain endpoints) and `…/products/375/skus` and re-loading 4 SVG icons. |

- In pass 3 the network never went idle, so the settle wait timed out at 15 s.
- After that, every CDP call blocked: no metrics row after t = 91.6 s. The renderer's main
  thread never yields, so `page.content()` (which has no timeout) waited until the tab died. In
  the scan with no cap that took 1,464 s and 18.4 GB.
- The loop's requests: ~3,300 to the restaurant's own host (~47/s, the SVG icons) and ~1,600 to
  Square's store API (~23/s). Our renderer paces navigations and robots.txt reads, but not a page's
  own sub-requests (ADR-0013 §4).
- What makes the component loop (a blocked image, the disallowed Snowplow analytics call on
  `ec.editmysite.com`, or Square's own code) was not pinned down. The fix doesn't need it.

**Not the cause:** our Python worker (flat), the GPU process (flat ~96 MB), the network service
(~145 MB), `/dev/shm`, the DOM node count before the loop (≤3,368), our settle wait (it never
scrolls; it only waits for network idle, 15 s at most), and redirects (one navigation per pass).

**Load this diagnosis sent.** Each diagnostic render that reached pass 3 sent the loop's requests
until the tab was killed: about 5,000 per run to Miranda's host and Square's store API. That cost
was accepted to find the cause. The page is no longer a candidate (#248), and Amendment 39 (#252)
would end such a pass at 1,000 requests.

**Why a product page was a candidate:**

- The site's `sitemap.xml` lists every product page.
- The slug's `bar` is a candidate term (`_DRINK_CATERING_TERMS`, for bar menus), so `/product/…/375`
  was a sitemap candidate.
- Its static fetch looked JavaScript-only, so it was rendered.
- On the master, 62 of 4,421 resolved menu-URL records (38 URLs) are single product pages.

**Fix:**

- #248 (ADR-0015 Amendment 5): a product page is never a candidate.
- #253: re-verification and `place_sweep` withdraw saved product pages as `product_page`.
  Applied on the Pi after merge, with the owner's go-ahead.

## 3. "Runaway pages go last" with 30 GB: not run

The brief asked for an end-of-run pass of crashed venues with 30 GB of room, a watchdog and
`oom_score_adj`. That pass was staged (container cap set after start, Chromium at
`oom_score_adj` 1000, a host watchdog at MemAvailable < 3 GB, and a hard stop at 12-10 12:00 UTC).
§2 showed it can't help:

- The page loops without end. With a 6 GB cap the renderer died at 146 s; with no cap it ran to
  18.4 GB. 30 GB would only add about 4 minutes and about 17,000 more loop requests to a small
  restaurant's site before the same kill.
- So no automatic deferral is proposed for ADR-0034. Deferral helps only if room helps.

**Owner decision (2026-12-06):** skip the 30 GB pass. Propose a per-pass request cap instead:
[ADR-0013 Amendment 39](../adr/0013-phase5-menu-pipeline.md), #252. It caps a pass at 1,000
requests (mean ~49 per render; Miranda's 4,942 in ~70 s), crashes the tab via CDP and fails the
render as `render_runaway`. Not built until accepted.

**The 20-day trap.** A venue that failed in December sits inside `RECRAWL_WINDOW` (20 days): both
cooldown checks (`_known_wrong_link` and the menu-URL step) skip it until 12-25. A re-run in
December therefore needs `--ignore-cooldown` with `--venues` (ADR-0010 Amendment 7 item 6, built
in #250).

**Still an owner question:** a permanent `mem_limit` for the worker in
`infra/docker-compose.yml` (an infra change; not made). Runs use a one-off
`docker update --memory 6g --memory-swap 6g`.

## 4. ADR-0010 Amendment 7: robots.txt we can't use

The owner's instruction (2026-12-05) was "`robots_unavailable` should mean proceed anyway".
[Amendment 7](../adr/0010-website-and-menu-url-resolution.md) (#249) was accepted 2026-12-06, with
Q1 answered **crawl immediately**:

- a robots.txt redirect is followed to any host (≤ 5 hops, public, paced);
- only a readable `2xx` has rules, and anything else allows all;
- Amendment 4's 30-day wait is retired, though its record stays as provenance;
- the renderer uses the same rule, but a bot-challenged robots.txt is still a skip.

**Census** (790 websites whose latest discovery Capture is a December `robots_unavailable`; one
robots.txt read with every hop, one homepage read; `var/p8-49/robots_census.py`):

- 392 redirect to another host whose robots.txt allows or is absent;
- 23 redirect, then are unreachable/`5xx` (20) or disallow `/` (3);
- 273 are unreachable on their own host (TLS 154, timeout 67, reset 31, refused 16, other 5);
- 43 answer `5xx`; 43 are readable again; 16 have more than five redirects.

**The homepage decides more than robots.txt does:**

- 384 homepages redirect to another host (moved websites: Amendment 5, not built);
- 383 fail;
- 23 answer `200` on their own host.

**Websites crawled, by rule** (robots.txt allows **and** the homepage answers on its own host):

| Rule | Crawled |
|---|---:|
| Before (Amendment 4) | 12 (held back only by the 20-day window) |
| Agent recommendation (30-day wait kept) | 17 |
| **Accepted** | **22** |

**Against P8-44's estimate:**

- P8-44 expected about **3** websites through the 30-day rule and about **16** through followed
  redirects.
- The census finds **3** robots.txt redirects that now lead to a crawl, and 2 redirect loops.
- The 16 were mostly moved websites: the homepage redirects, not just robots.txt. That is
  Amendment 5's guarded homepage follow, which Amendment 7 does not build.
- The accepted rule adds 5 more over the recommendation (`5xx` 1, TLS 1, timeout 1, off-host
  DNS 2).

Built in #250:

- static fetcher and renderer;
- a robots.txt cached as `redirect_refused` under the old rule is re-read;
- `resolve_urls --ignore-cooldown` (only with `--venues`), sequential and parallel.

## 5. A latent bug found on the way: crash reasons Bronze rejected

#246 fails a crashed or vanished tab as `failed/render_crashed` or `failed/render_error`, but
`validation.FAILURE_REASONS` didn't list either reason.

- On a **platform page**, the render's failure becomes the site's failure.
- `record_attempt` → `validate_outcome` then raises `ValueError`.
- In an ADR-0034 parallel run, the first worker error stops the run.

No run hit it (`a1fc88f` was deployed after the December scan), but the robots run would have.
Fixed in #251, with a test that fails without the fix.

## 6. The robots run and the product-page withdrawal

**Deploy.** #247–#255 merged; main `82a1b00` CI green. Deployed to the Pi 2026-12-06 21:07–21:09
UTC (build 1 min 14 s, tree matches, `MASTER` updated, `/readyz` ok); the worker image checked
for `--ignore-cooldown`, `render_crashed` and `product_page` before the run.

**Run** (`var/p8-49/robots_run.sh`): 21:09–21:43 UTC, 34 min, `--workers 4 --render
--follow-menu-hubs --ignore-cooldown --venues var/p8-49/robots_venues.txt`, one-off 6 GB cap,
no end pass. 774 venues in 569 host groups; 765 worked, 9 without a website. Peak container
memory 1.06 GiB; **no render crashed** (51 renders, 29 rendered, median 1.9 s, max 52.9 s).

| Discovery Captures (from 21:09) | Websites |
|---|---:|
| `skipped/redirect_refused`: the homepage moved to another host (Amendment 5, not built) | 323 |
| `skipped/robots_unavailable`: robots.txt **and** homepage unreachable (Am 7 item 3) | 165 |
| `failed/network_error` | 151 |
| `failed/no_menu_found` | 17 |
| `failed/http_4xx/5xx`, `dns_unresolved`, other | 41 |
| `skipped/robots_disallowed` | 1 |
| **`succeeded`: a menu URL** | **2** |

The renderer's 19 `robots_unavailable` are browser robots.txt reads still behind a bot challenge
(Am 7 item 4: never solved).

**The two menu URLs.**

- **Venue 9561 Miranda's Cafe:** `/?item=4Q7LBCUAKC43PNM7JSJMFSI5`, which resolves to
  `/shop/online-menu/4Q7LBCUAKC43PNM7JSJMFSI5`, Square Online's online-menu category page. The
  static page is the app shell ("MIRANDA'S CAFE ONLINE ORDERING"); the render passed the page
  check in 52 s without looping (#248 kept the product page out). Plausibly a real menu;
  confirmed only when the fetch stage extracts it.
- **`https://deepeddyvodka.com/drinks`:** a vodka brand's cocktail list (Espresso Martini, Ruby
  Paloma, …) with **no prices**. A page-check false positive on drink names. Extraction should
  find no prices, so it should add no Gold rows; it is left to the normal pipeline (no manual
  entry).

**Against the estimates.** The census bounded this run at 22 websites crawled (§4). P8-44
estimated ~3 via the 30-day rule and ~16 via redirects. The yield is **1 plausible menu URL**: the
robots.txt rule was rarely what stood between these websites and a menu. 323 of them moved
(Amendment 5's guarded follow is the lever that remains), and ~360 don't answer at all.

**Product-page withdrawal** (owner go-ahead 2026-12-06; `var/p8-49/product_sweep.sh`, under
`db.lock`):

| Step | Result |
|---|---|
| `place_sweep --dry-run` | 3,297 pages, 2,943 checked: `product_page` **38**, every other reason 0 |
| `place_sweep` (21:48) | **38 withdrawn** (`menu-url-reverify` to `needs_review`) |
| `rescore` (21:50–21:54) | 2,829 scored; Menu streams withdrawn for **34** records (`menu_url_withdrawn`) |
| `apps.gold.refresh` (21:54–23:08, 74 min) | `current_menu` 99,204 rows (was ~99,550); price index 1,065 rows |

38, not 62: the sweep only checks saved URLs whose stored menu page is the same URL. The other
~24 of the 62 records have no stored page (no Gold rows); re-verification withdraws them as
`product_page` when they come due (#253).

## 7. What the owner must do

Done 2026-12-06: #247–#255 merged; ADR-0013 Amendment 39 accepted by merging #252 (Q1–Q3 as
recommended; not built); the product-page apply approved and run.

1. Decide on the category loss (§8): a follow-up to check the November release's
   `taxonomy.alternates` and the renamed tags, before or after the 12-10 monthly run.
2. Build ADR-0013 Amendment 39 (the request cap) and ADR-0010 Amendment 5 (moved websites).
3. Decide on a permanent worker `mem_limit` (infra; open).

## 8. Found on the way: the November release dropped most venue categories

The Gold refresh in §6 is the first since P8-47 applied the November Overture release
(`2026-11-18.0`), the first taxonomy-era release on the master (ADR-0009 Amendment 2). Before it,
every venue's categories came from the August release (`categories` era). Gold
`venue_category` fell from **21,467** rows (all six refreshes 11-19 to 11-23) to **15,647**. The
withdrawal can't cause it: categories don't depend on menus.

| Overture versions on the master | Versions | With alternate categories | Alternate tags |
|---|---:|---:|---:|
| 2026-08-19 release (`categories.alternate`) | 10,014 | 5,777 | 10,893 |
| 2026-11-18 release (`taxonomy.alternates`) | 12,985 | **76** | **129** |

- `taxonomy.alternates` is null for 12,909 of 12,985 November venues. Whether Overture's
  alternates really are that sparse, or the field moved and the reader
  (`apps/discovery/overture.py`) misses it, needs the release parquet; not checked here.
- Primary categories are fine (mapped primaries 9,245 → 10,424, more venues), except renames the
  exact-tag mapping (`overture-venue-v2`) doesn't know: `food_truck` → `food_truck_stand` (432
  venues), and `southern_restaurant` (30) and `noodles_restaurant` (21) gone.
- The public site's category filters read this Gold. The 12-10 monthly run's refresh would have
  shown the same.


## Files

- [`scripts/p8_49/render_diag2.py`](../../scripts/p8_49/render_diag2.py) and [`scripts/p8_49/robots_census.py`](../../scripts/p8_49/robots_census.py)
  are the Pi scripts (`var/p8-49/`). Their typing and file reads were tidied for the repo's ruff and strict mypy, with no
  change in behaviour. Their output (`diag2`–`diag4`, `census.jsonl`) stays on the Pi under `var/p8-49/`.
