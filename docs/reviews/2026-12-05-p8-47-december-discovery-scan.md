# P8-47: December discovery scan on the Pi (2026-12-04/05)

The P8-44/P8-46 plan, run on the Pi master (`helios_work`):
1. Deploy cede7eb.
2. Dry run the November Overture release twice, then apply it.
3. Run the full URL-resolution scan with rendering and menu-hub following.

The scan started sequential. Halfway through it was swapped to host-parallel discovery (ADR-0034, `--workers 4`). It ended at 2026-12-05 09:22 UTC after 10.7 h, against ~51 h projected for a sequential run.

Inputs: [P8-44 pre-scan record](./2026-12-04-p8-44-pre-scan-loss-refinement.md) (the §4 predictions), ADR-0033 Am 1, ADR-0034. Per-group numbers: [2026-12-05-p8-47-december-scan-groups.csv](./2026-12-05-p8-47-december-scan-groups.csv).

## Results

### Headline
- **828 venues (686 websites) gained a resolved menu URL** in this scan (1,293 records).
  - 560 venues (452 websites) are among the 3,164 venues the November release added.
  - 268 venues (234 websites) are in the old catalog.
- **Coverage:** venues with a resolved menu URL went from 1,929 to 2,756 of 12,594 current venues.
- **1 venue lost its menu URL:** Cafe Express, 13839, covered below.
- **Politeness held:** 37,774 site fetches over 3,967 hosts. The smallest gap between two requests to the same host was 1.018 s; none was under 1 s.
- **Challenges:** no challenge was solved. 4 captures and 18 render attempts met a bot challenge and stopped there.
- **Pi rendering cost:** median render 6.9 s, p90 24.4 s.
  - Worker container memory peaked at 1.1 GB sequential and 2.7–3.1 GB with 4 workers. The one exception was a runaway page (18.4 GB), covered under "The crash" below.
  - These are the Pi time and memory numbers ADR-0013 §4 and README gate 1b waited for. This PR ticks that item.

### Outcomes by group vs the P8-44 predictions
"Group" is a venue's last discovery outcome before the scan, and venues are counted once. "Won" means the venue holds a resolved menu URL now and did not before.

| Group before the scan | Venues | Websites | Won: venues / websites | P8-44 prediction (websites) |
|---|---:|---:|---:|---|
| failed/no_menu_found | 2,316 | 2,036 | 131 / 112 | ~128 [69–233]: **inside** |
| skipped/robots_unavailable | 663 | 604 | 17 / 17 | ~3 [1–18]: **top of range**, but 15 of the 17 came through a new website from the November release; 2 through the robots path |
| skipped/non_public_host | 834 | 813 | 16 / 16 | dead domains relabelled `dns_unresolved`, venue moves on via ADR-0032 Am 1: **as predicted** (680 relabelled; all 16 wins via a changed website) |
| failed/http_403 | 828 | 661 | 13 / 13 | ~0: **above**. 12 on the same website, so these sites now answer |
| skipped/redirect_refused | 236 | 215 | 15 / 12 | not predicted (11 via a changed website) |
| failed/http_404 | 237 | 225 | 11 / 11 | not predicted |
| skipped/robots_disallowed | 151 | 147 | 2 / 2 | ~0 (both via a changed website) |
| other failures | 381 | 335 | 16 / 12 | not predicted |
| website never captured | 17 | 15 | 0 / 0 | — |
| no website | 1,838 | 143 | 23 / 22 | — (all via a website found in November) |
| had a menu URL | 1,929 | 1,556 | 24 / 20 (a second menu page) | — |
| **November-new venues** | 3,164 | 2,236 | **560 / 452** | first visit |

**How the 268 old-catalog wins split:**
- 165 came on the venue's unchanged website: the scan's own recall gains, meaning menu-hub following, rendering and re-checks of failures.
- 103 came through a website that the November release or website resolution changed.

**By how the menu was found** (wins, records):

| Signal | Old catalog | November-new |
|---|---:|---:|
| crawled | 254 | 504 |
| well_known | 58 | 280 |
| PDF | 35 | 20 |
| homepage | 32 | 16 |
| platform | 18 | 56 |
| website | 10 | 10 |

### Capture outcomes written during the scan
Bronze `menu-url-discovery` captures fetched since 2026-12-04 22:40:32 UTC:

| Outcome | Captures |
|---|---:|
| no_menu_found | 2,744 |
| succeeded | 1,368 (874 endpoints) |
| http_403 | 1,045 |
| dns_unresolved | 1,022 |
| robots_unavailable | 793 |
| redirect_refused | 359 |
| http_404 | 259 |
| robots_disallowed | 201 |
| social_link | 128 |
| platform_root | 79 |
| network_error | 70 |
| not_html | 70 |
| everything else | small |

Menu-URL records written: 1,383 resolved and 1 sent to needs_review. Re-verified records count here as well as new ones; the group table above counts only new ones.

### Cafe Express (13839), the one loss
- Re-verification rendered `cafe-express.com/ourmenu` and the verifier rejected it (`menu_not_verified`). That page had failed `too_large` twice since October.
- The record went to `needs_review`. It was neither withdrawn nor lost.
- The sister venue's `/happyhour` record (13837) is still resolved.

### Popeyes (brotli, ADR-0010 Am 6)
- popeyes.com now decodes: cached pages are 18 KB UTF-8 HTML starting `<!DOCTYPE html>`. Before #240 they failed to decode.
- But every store and menu page is the same 18 KB app shell with no `<title>` or menu text. So all 24 captures are `no_menu_found`, and none of the 28 Popeyes venues has a menu URL.
- Brotli fixed the transport. The menu is loaded by script and the shell didn't trigger a render. That's not a brotli problem.

## Rendering on the Pi (ADR-0013 §4, README gate 1b)

| Segment | Wall time | Venues worked | Renders | Rendered | Median / p90 / max (s) | Container peak | Host min available | llama RSS min |
|---|---:|---:|---:|---:|---|---:|---:|---:|
| 1 sequential | 3.89 h | 917 (236/h) | 285 | 247 | 8.1 / 29.9 / 82.9 | 1.1 GB | 25.0 GB | 4.5 GB |
| 2, 4 workers | 3.39 h | 3,780 (1,115/h) | 1,172 | 952 | 6.9 / 26.7 / 1,464 | 3.1 GB to 05:20, then 18.4 GB (runaway) | 23.5 GB, then 7.5 GB | 3.8 GB |
| 3, 4 workers | 3.23 h | 3,008 (932/h) | 625 | 426 | 6.3 / 18.1 / 181.6 | 2.7 GB (6 GB cap) | 23.9 GB | 3.8 GB |
| **All** | 10.5 h | 7,705 | 2,082 | 1,625 (78.0 %) | 6.9 / 24.4 / 1,464 | | | |

- **Render outcomes:**

  | Outcome | Renders |
  |---|---:|
  | rendered | 1,625 |
  | robots_unavailable | 221 |
  | redirect_refused | 171 |
  | too_large | 23 |
  | bot_challenge | 18 |
  | http_404 | 16 |
  | http_410 | 5 |
  | robots_disallowed | 2 |
  | exception (the runaway) | 1 |

- **Host:** swap stayed ≤ 75 MB and the SoC ≤ 63 °C. With 4 workers the run used about 7 of 8 CPU cores during render-heavy stretches.
  - API latency stayed at 70–110 ms for `/v1/venues` and 8 ms for readyz.
  - `llama-server` was idle. Its resident memory dropped from 4.5 to 3.8 GB only during the runaway, when the kernel reclaimed pages, and stayed there.
- **Comparison with the laptop:** S6f measured a 13.9 s median and 1.79 GB PSS. The Pi renders faster per page here because many renders are short refusals. Container memory (docker stats) is not the same measure as S6f's process-tree PSS.

## The swap to parallel (ADR-0034)
- **Order of events:**
  1. The owner merged #244 (ADR-0034) and #245 (build, d2b1cf0) and approved the swap.
  2. Deployed d2b1cf0 (backup `~/helios-backups/deploy-d2b1cf0`, MASTER = d2b1cf0, readyz ok).
  3. SIGTERMed the sequential runner at 02:33:51 after 1,655 venues.
  4. Resumed with `--workers 4` at 02:34:05.
- **How the resume works:** the 20-day recrawl and 90-day re-verify windows skip work already done, so no venue was fetched twice.
- **Host groups:** "12594 venues in 8582 host groups (largest 122)".
- **Throughput:** about 4.0–4.7× sequential in venues worked per hour. The limit is per-host pacing, not CPU, except while rendering.

## The crash (segment 2) and its fix
- **What happened:** at 05:32 UTC venue 9561 (Miranda's Cafe) offered `mirandascafe.com/product/…/375` as a candidate, and the renderer loaded it.
  - The page's tab grew without end: the container went from ~2 GB to 18.4 GB in 24 min.
  - Chromium killed the tab, and `page.content()` raised `Target crashed`.
  - The exception escaped the renderer. The first worker error stops a parallel run (ADR-0034), and the sequential code had the same gap. The runner exited 1 at 05:57:26.
  - Other venues had committed; nothing was lost.
- **Segment 3** resumed at 06:08:48:
  - same flags;
  - `--venues` = every current venue except 9561;
  - a one-off `docker update --memory 6g --memory-swap 6g` on the scan container (not a repo or `infra/` change).
- **Fix:** draft PR #246. A crashed tab returns a failed render (`render_crashed`) and the browser goes on.
- **Diagnostic:** in a one-off container capped at 3 GB, the same page with Chromium `--js-flags=--max-old-space-size=512` still grew to the cap in 75 s and crashed. The growth is outside the V8 heap, so only a container memory limit bounds it.

## The November apply and both dry runs
- **Dry run 1** (P8-46, on a copy) found:
  - `US-TX`-style region codes;
  - noisy rebrand/relocate supersession (renames and refined points superseding venues; 218 relocations).
  - #243 fixed both.
- **Deploy:** cede7eb deployed 21:38–21:40 UTC on 12-04 (backup `~/helios-backups/deploy-cede7eb`, readyz ok, no migration).
- **Dry run 2** (copy `helios_p846_dryrun`, 21:40–22:01 UTC, 1,270 s):

  | Change | Count |
  |---|---:|
  | fetched | 12,985 |
  | minted | 3,141 |
  | closed, not minted | 146 |
  | deduped | 36 |
  | closed | 543 |
  | rebranded | 5 |
  | relocated | 19 |
  | updated | 1,838 (dry run 1: 8,640) |
  | address changes | 1,047 (dry run 1: 7,919+) |
  | `US-` regions | 0 |

  - Current venues went from 9,996 to 12,594.
  - 23 supersede pairs.
  - 31 venues that had Gold rows left the current set: 29 closed, plus Kababque and Stubblefield's, which were superseded.
- **Apply** (owner OK ~22:05 UTC): first a `pg_dump` of `helios_work` to `~/helios-backups/deploy-cede7eb/helios_work-pre-nov.dump` (154 MB, with sha256). Then the apply ran 22:08–22:29 UTC (1,272 s).
  - The report was identical to dry run 2.
  - Current venue ids were identical to the dry-run copy.
  - The copy was dropped.

## Doc drift fixed in this PR
- The README ADR index listed ADR-0032 as "Proposed". It was accepted 2026-12-03.
- README gate 1b: ticked the render time and memory item, with a link to this record.

Not repo drift, recorded for the next session: the ad-hoc `var/p8-46/deploy.sh` in the main checkout was overwritten during P8-47. `var/p8-46/deploy-cede7eb.sh` is the template; only its `NEW=` line changes.

## For the owner before the 12-10 run
1. **#246, the crashed-tab fix.** Merge and deploy before the 12-10 18:00 UTC monthly run. That run's fetch stage uses the same renderer, so one runaway page would stop it the same way.
2. **Memory cap on the `worker` service.** Should `infra/docker-compose.yml` set `mem_limit: 6g` and `memswap_limit: 6g`? The question is in #246. Without a cap, a runaway takes up to 18 GB of the host before Chromium kills the tab.
3. **Venue 9561** was left out of this scan. The next run will visit it again: with #246 that costs one failed render, and with a cap, at most 6 GB.
4. **`robots_unavailable` (owner note 12-05: "should mean proceed anyway").**
   - 793 captures this scan, 476 of the 663 venues still in the group.
   - ADR-0010 Am 7 is needed first, plus a one-time exemption from the 20-day window, then a run limited to those websites.
   - The open question is whether a robots.txt answering 5xx or unreachable still waits 30 days (RFC 9309, Am 4) or proceeds at once.
