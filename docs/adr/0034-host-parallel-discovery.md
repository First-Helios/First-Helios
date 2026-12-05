# ADR-0034: Host-parallel discovery: several sites at once, one request per second per host

**Status:** Proposed by the agent (session P8-47, 2026-12-05). **Accepted 2026-12-05 by the owner
(session P8-48), all four questions as recommended;** see [Owner answers](#owner-answers-2026-12-05).
Build: session P8-48.
**Date:** 2026-12-05

## Context

`python -m apps.discovery.resolve_urls` handles one venue at a time. Politeness is per host
(ADR-0010: robots.txt on every host and hop, at most one request per
`max(--min-interval, Crawl-delay)` per host, 1 s by default), but because only one venue is in
flight, the run never has more than one host open. Most of a venue's time is its own host's
pacing gap, network wait and renders. The Pi sits idle meanwhile.

Measured on the December full scan (P8-46/P8-47, Pi, static + `--render` +
`--follow-menu-hubs`, first 820 venues, 2026-12-04/05):

- 503 venues needed work and took all 2.26 h: median 8.7 s, p90 40 s, max 433 s. The 317 that
  needed none took 14 s in total.
- Renders are a quarter of the time: 147 renders, 0.56 h, median 9.8 s.
- The Pi is nearly idle: load average 0.8 on 8 cores; the scan container uses about one core
  (136 % at a render's peak) and at most 950 MB. `llama-server` is idle during discovery.
- The whole scan projects to about 36 h (start 2026-12-04 22:40 UTC, end ≈ 2026-12-06 15:00).

ADR-0030 Amendment 3 makes discovery a step of every monthly run (first on 2027-01-10): about
22 h static plus 8–16 h of renders before batch 001, every month, because every failed website
past the 20-day window comes due again.

The catalog spreads widely: after the November apply, 10,081 venues with a website sit on
**6,054 distinct hosts**. The biggest are chain brand domains (`starbucks.com` 116 venues,
`locations.whataburger.com` 79, `mcdonalds.com` 76, `dominos.com` 65); 2,042 venues are on hosts
with ten or more venues.

What blocks parallel work today:

- **One writer by design.** `resolve_urls` takes `pg_advisory_xact_lock(48454, 13)` (the
  lifecycle-writer lock, `apps/discovery/lifecycle.py::lock_lifecycle`) in every 100-venue batch
  transaction. Several processes would queue on it, and two processes would also pace hosts
  independently (two requests per second to a shared host).
- **`SiteFetcher` is stateful per call** (`_failure_reason`, `_site_failure`,
  `_render_failure`), so it can't be shared between threads.
- **The renderer uses Playwright's sync API**, whose objects belong to the thread that started
  them.

Writes are already conflict-tolerant: Bronze sources, records and endpoints are inserted with
`ON CONFLICT DO NOTHING` (`packages/helios_core/provenance/contracts.py`), Captures are
append-only, and menu-URL records are keyed per venue (`<gers>|<url>`).

## Decision

Add **`--workers N`** to `resolve_urls`. `N = 1` (the default) keeps today's code path
unchanged. `N > 1` runs `_resolve_venue`, unchanged, in N worker threads in one process:

1. **One run, one lock.** A coordinator connection takes the lifecycle-writer lock
   `(48454, 13)` once, at session level (`pg_advisory_lock`), for the whole run, and releases it
   at the end or on any exit. Workers don't call `lock_lifecycle`. The Overture apply,
   corrections and location overrides wait for the run, as they now wait for each batch. The
   build must show that no worker path takes lock 13 (a test fails if one does); the Identity
   commands' shared lock `(48454, 2)` is unchanged.
2. **Host-affinity groups.** Before the run, the coordinator loads the venue list (as
   `iter_venues_to_resolve` does) and joins venues into groups that share a website host
   (`www.` ignored, every candidate website including the Foursquare/OSM fallbacks) or an
   Organization, by union-find. A group is worked by one worker, in subject-id order, so a
   chain's venues and an Organization's pages are handled in the same order as today. Groups are
   taken largest first, so the longest group (`starbucks.com`, ~20 min) starts early.
3. **One shared host pacer.** All workers' fetchers and renderers pace through one thread-safe
   pacer: under a lock it reserves the host's next slot (`next = max(now, next[host]) +
   interval`) and the worker sleeps outside the lock. Crawl-delays and robots.txt verdicts
   (including the ADR-0010 Amendment 4 unavailable state) are shared too, so a host's robots.txt
   is read once per run, as today. **No host ever sees more than one request per interval,**
   whichever worker sends it: ordering platforms reached from several groups (Toast, Square,
   linktr.ee) are covered by the pacer, not by the grouping.
4. **Per worker:** its own `SiteFetcher` (the same `--cache-dir`; cache writes are already
   atomic), its own `BrowserRenderer` started in its thread, and its own database session.
5. **One transaction per venue** in parallel mode, committed when the venue is done. A
   deadlock or unique-violation retry runs the venue again once (its static fetches come from
   the disk cache; renders repeat). A crash loses at most the N venues in flight.
6. **One report.** Each worker counts into its own `UrlDiscoveryReport`; the coordinator sums
   them (all fields are counters) and prints the same `url resolution complete:` line, plus the
   summed render stats. `--limit` counts worked venues across workers.
7. **Stop and resume.** SIGTERM/SIGINT stops handing out venues, lets in-flight venues finish
   or roll back, then exits. Resume is a plain re-run: websites that failed or were skipped
   within `RECRAWL_WINDOW` (20 days) and menu URLs verified within `REVERIFY_WINDOW` (90 days)
   are skipped, as today.

Nothing else changes: the same candidates, page check, place check, render rules, User-Agent,
robots.txt handling, redirect and size limits. The output is the sequential run's, except where
a site answers differently at a different minute.

**Pi setting:** `--workers 4` for the monthly discovery step (ADR-0030 Amendment 3) and for
by-hand scans; the laptop keeps its own default when it runs discovery.

**Expected effect:** about N times faster until the Pi's CPU or the largest group binds. At
N = 4 the December scan would take about 9–10 h instead of about 36 h; the monthly step about
6–10 h instead of 30–38 h. Memory about 4 GB (four browsers at ≤ 1 GB) next to ≥ 24 GB
available.

## Alternatives considered

| Option | Pros | Cons |
|--------|------|------|
| **Threads in one process, shared pacer, one run lock (chosen)** | `_resolve_venue` unchanged; per-host pacing is global; one report, one lock, one cache | Per-venue transactions; needs a lock audit and concurrency tests |
| Several processes, venues split by host (`--shard i/N`) | No threading; small diff | Pacing per process: a platform host shared across shards gets N requests/s; N writers queue on lock 13 unless it changes; N reports to merge |
| Split `_resolve_venue` into plan → fetch → apply (workers fetch, one writer writes) | Keeps one writer session and batch commits | Large refactor of a ~2,000-line module whose reads, fetches and writes interleave (re-verification, website fallbacks, menu transfers); high regression risk |
| Prefetch: parallel workers warm the disk cache, the sequential run replays | Write path unchanged | Renders aren't cached (a quarter of the time stays serial); the prefetcher must predict the run's requests; requests can double when it guesses wrong |
| Lower `--min-interval` | One-line change | Breaks the 1 request/s per host rule; not polite |

The process split is rejected because politeness must hold for hosts shared across shards, and
the refactor is rejected for risk: the chosen design changes the driver, the pacer and the
transaction boundary, not the resolution logic.

## Consequences

- Discovery stops being the long pole of a monthly run; a by-hand scan fits in a working day.
- Load on any one site is unchanged (at most one request per interval per host); load on the
  internet as a whole rises N-fold, spread over different hosts.
- Commit granularity changes from 100 venues to one in parallel mode: more, smaller
  transactions (≈ 12.6k per run, negligible for Postgres).
- Lock 13 is held for the whole run instead of per batch: an Overture apply or a correction
  started during discovery waits hours, not seconds. The monthly loop runs them in sequence
  anyway.
- New failure modes: a deadlock between two venues' inserts (retried), a thread that hangs on
  a render (the renderer's own timeouts apply; the coordinator logs a worker that has held a
  venue for over 15 minutes).
- Tests: the pacer (two threads, one host: slots ≥ interval apart; two hosts: concurrent), the
  grouping (shared host or Organization → one group), the report sum, stop/resume, and a strict
  DB test running two workers against PostgreSQL with venues that share an ordering-platform
  endpoint. CI keeps making no live network calls (mock transport, fake renderer).

## Owner questions

- **Q1. Workers on the Pi:** 4 (recommended: ~4× for ~4 GB and ~4 cores, leaving headroom for
  the API and Postgres), 6, or 2.
- **Q2. Commit unit in parallel mode:** one venue per transaction (recommended: no
  cross-venue rollback, simple retry), or 100-venue batches per worker.
- **Q3. The December scan:** if this is built, merged and deployed while the December scan
  still has more than ~8 h to run, stop it cleanly and resume with `--workers 4` (recommended,
  owner OK at the time), or let it finish sequentially. Resume skips what it already did
  (decision item 7).
- **Q4. Order of work:** build this before the ADR-0030 Amendment 3 build PR (recommended:
  Amendment 3's step then passes `--workers 4` from its first run, 2027-01-10), or after it.

## Owner answers (2026-12-05)

Given in session P8-48, before any code was written:

- **Q1:** 4 workers on the Pi.
- **Q2:** one venue per transaction in parallel mode.
- **Q3:** if the build is merged and deployed with more than ~8 h of the December scan left, stop
  it cleanly and resume with `--workers 4`, with the owner's OK at the time.
- **Q4:** build this before the ADR-0030 Amendment 3 build PR.

## References

- [ADR-0010](./0010-website-and-menu-url-resolution.md) (rate limit, robots.txt, Amendment 4)
- [ADR-0013](./0013-phase5-menu-pipeline.md) §4 (rendering), [ADR-0033](./0033-discovery-recall-levers.md) D2
- [ADR-0030](./0030-pipeline-host-runs.md) Amendment 3 (monthly discovery step, cost on the Pi)
- [ADR-0032](./0032-inspection-leads-and-secondary-discovery-sources.md) Amendment 1 (Foursquare/OSM fallback websites)
- Code: `apps/discovery/resolve_urls.py`, `apps/discovery/url_pipeline.py::resolve_urls`,
  `apps/discovery/web_client.py::SiteFetcher` (`_throttle`, `pace`), `apps/menu_pipeline/render.py`,
  `apps/discovery/lifecycle.py::lock_lifecycle`
- Measurements: the December scan's `venues.jsonl`, `renders.jsonl`, `samples.tsv` (P8-47
  record, to follow)
