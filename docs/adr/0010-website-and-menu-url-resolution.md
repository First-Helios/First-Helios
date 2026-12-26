# ADR-0010: Website & menu-URL resolution (Phase 4 PR 6)

**Status:** Accepted
**Date:** 2026-09-21
**Accepted:** 2026-09-21 by project owner Fortune
**Amended:** 2026-09-23 — §3 etiquette, see [Amendment 1](#amendment-1-2026-09-23-crawler-etiquette) (review session S2; owner decisions D2)
**Amended:** 2026-09-23 — record grain and re-run rules, see [Amendment 2](#amendment-2-2026-09-23-record-grain-and-re-run-rules) (review session S3; owner decisions D3)
**Amended:** 2026-09-23 — menu-page verification and platform sites, see [Amendment 3](#amendment-3-2026-09-23-menu-page-verification-and-platform-sites) (review session S4; owner decisions D3.4-D3.5)
**Amended:** 2026-09-27 — provenance pointer, see [Amendment — ADR-0011](#amendment--adr-0011-accepted-2026-09-27)
**Amended:** 2026-09-29 — menu-URL re-verification, see [Amendment — ADR-0015](#amendment--adr-0015-accepted-2026-09-29)
**Amended:** 2026-12-04 — robots.txt unreachable for 30 days counts as unavailable, see [Amendment 4](#amendment-4-2026-12-04-accepted-an-unreachable-robotstxt-counts-as-unavailable-after-30-days) (session P8-44; owner decision reverses Amendment 1 D2.2)
**Amended:** 2026-12-04 — a website that moved to another host, see [Amendment 5](#amendment-5-2026-12-04-accepted-built-2026-12-06-a-website-that-moved-to-another-host) (session P8-44; built in P8-50)
**Amended:** 2026-12-04 — brotli-encoded responses are decoded, see [Amendment 6](#amendment-6-2026-12-04-accepted-brotli-encoded-responses-are-decoded) (session P8-45; owner approved the `brotli` dependency)
**Amended:** 2026-12-06 — a robots.txt we can't use no longer stops the crawl, see [Amendment 7](#amendment-7-2026-12-06-accepted-a-robotstxt-we-cant-use-no-longer-stops-the-crawl) (session P8-49; owner: crawl a 5xx/unreachable robots.txt at once)
**Phase:** 4 (Venue Discovery, Identity & Geocoding)

## Context

[ADR-0009](./0009-venue-discovery-source-dedupe-and-schedule.md) shipped the
coverage subsystem: Overture Places → Bronze → conservative mint into
`identity.establishment`, seeded metro-wide (9,996 current venues, precision
gate met — see [retro](https://github.com/First-Helios/First-Helios/blob/45003519932cc2040f855e3141876829811f04a1/docs/retro/2026-09-21-phase-4.md)). It deliberately left
two Phase 4 deliverables as a follow-on unit (RFC-0001 PR 6): **website
resolution** and **menu-URL discovery**. This ADR settles that unit.

Two facts from the seed reshape the plan the ROADMAP wrote:

- **Website coverage is already 82.1%** (8,217 / 10,014) from Overture's
  published `websites` field — far above ROADMAP's ~30–40% planning number and
  the <30% stop-report floor. The marginal value of an Overpass/OSM website
  *fallback* — the original PR 6 headline, and the reason PR 6 was expected to
  add a new source + the `overpy` dependency — is now small.
- **There is no URL attribute anywhere in the identity schema.** The only URL
  concept is `bronze.SourceEndpoint.canonical_uri`, which is the resolver's
  **exact-match key**. That is the exact chain-collapse hazard ADR-0009 §"A
  concrete hazard" flags: a brand website (`torchystacos.com`) cannot be a
  `canonical_uri` — the resolver requires a canonical URL to identify *exactly
  one* Subject, and 50 Torchy's Organizations share one site. So website and
  menu-URL must persist as **non-identity attributes**, never as a match key.

### What the current code does and does not do

- Overture observations already carry `websites` in `source_payload` with
  `canonical_url = None` (ADR-0009 §1). Website data is therefore *already in
  Bronze* — this unit resolves and exposes it, it does not re-fetch it.
- `identity.commands.assign_source_record` links an additional Bronze source
  record to an existing current Subject, Evidence-backed — the mechanism for
  attaching a second-source attribute (a website, a menu-URL) to a Subject
  minted from Overture.
- Runtime deps after ADR-0009: `alembic, duckdb, fastapi, httpx, psycopg,
  pydantic-settings, sqlalchemy, structlog, uvicorn`. `httpx` is already a
  **runtime** dependency (promoted for Nominatim).
- There is **no `config/sources.yaml`** yet, and **no HTML/sitemap/robots
  handling** anywhere in the tree.

### Owner decisions (2026-09-21)

1. **Defer Overpass.** Given 82.1% coverage, PR 6 is **menu-URL discovery +
   the `config/sources.yaml` manual registry**. The Overpass/OSM website
   fallback (and its `overpy` dependency) is **not built in this unit**; it
   becomes a small later unit only if measured coverage ever needs it.
2. **Bronze payload + Evidence, no schema change.** Resolved website and
   menu-URL persist as Bronze source records + Evidence assigned to the
   Subject. **No identity/menu/gold migration.**
3. **Menu-URL grain is per-site**, keyed to the resolved website: discovery
   crawls whatever website resolved for a Subject, so a chain sharing one brand
   site yields one menu-URL and an independent yields its own. Grain follows
   the website, not a fixed Org-vs-Establishment rule. *(Superseded by
   [Amendment 2](#amendment-2-2026-09-23-record-grain-and-re-run-rules): records
   are per venue, not one per chain.)*
4. **A new dependency is authorized** when it is the optimal fit (owner,
   2026-09-21). Applied here: **PyYAML** for `config/sources.yaml`, so the
   registry keeps the name every doc already uses (ROADMAP §3.2, ADR-0009 §1,
   RFC-0001) and V1's `config/meal_deal_sources.yaml` shape, rather than
   deviating to a stdlib format. No other new dependency: menu-URL discovery
   uses the already-runtime `httpx` plus stdlib `urllib.robotparser`,
   `xml.etree`, and `html.parser`; registry validation is hand-rolled (a
   `jsonschema` dependency buys little for a four-field registry).

## Decision

Build website/menu-URL resolution as an **additive, Bronze-first, idempotent**
unit that reuses the ADR-0009 provenance/identity contracts, adds **no runtime
dependency** and **no schema change**, and keeps every URL out of the
Establishment match key.

### 1. Scope (owner decision 1)

- **In:** promote the Overture-published website to a resolved Org-level
  website attribute; a `config/sources.yaml` manual registry for known-good and
  override sites; menu-URL discovery over the resolved website.
- **Out (deferred):** Overpass/OSM website fallback and the `overpy`
  dependency. Recorded as a follow-on unit, gated on a future coverage need.

### 2. Persistence — Bronze-only, no schema change (owner decision 2)

- A resolved **website** is a Bronze observation
  (`source_namespace = "website-resolution"`, `source_kind = "website"`,
  `external_key = <GERS id>` — per-venue, so a shared brand site never
  collapses to one record), `assign`ed to the **Organization** Subject,
  Evidence-backed, `actor_class="rule"`. The URL and its origin
  (`overture` | `registry`) live in `source_payload`. **`canonical_url` stays
  `None` in this unit** — a website is an attribute here, never a match key
  (§4 hazard). The registry's `location_unique` flag is recorded in the payload
  for a possible future URL-promotion unit; it is not acted on now.
- A resolved **menu-URL** is a Bronze observation
  (`source_kind = "menu_url"`), `assign`ed to the same Subject the website
  resolved for (per-venue records, Amendment 2), Evidence pointing at the
  discovery capture (the fetched page / sitemap that yielded it).
- **Read path:** website is already queryable from `source_payload` today
  (the retro measured 82.1% exactly this way); menu-URL becomes queryable the
  same way. A typed **Gold `venue_url` projection** (subject_id, url_kind,
  url, observed_at) is the forward-looking clean read surface for the API and
  the Phase 5 scraper — noted here, consistent with ADR-0009 §5 (viewing
  filters live in Gold, not on identity tables), **built when first consumed**,
  not in this unit.

### 3. Menu-URL discovery mechanics

Per resolved website, deterministically, honoring etiquette as a hard
requirement (ROADMAP Phase 5 "scraping etiquette"):

- **robots.txt first** — ~~stdlib `urllib.robotparser`~~ `protego` since
  Amendment 1 (the stdlib parser applies the first matching rule and ignores
  wildcards); a disallowed path is never fetched.
- **Candidate paths:** `/menu`, `/menus`, `/food`, `/our-menu` — HEAD/GET with
  a real User-Agent, one host at a time.
- **Sitemap scan:** `sitemap.xml` (stdlib `xml.etree`), URLs matching a menu
  lexicon.
- **On-site anchors:** parse the homepage for `<a>` whose text/href hits a menu
  lexicon (stdlib `html.parser.HTMLParser` — **no HTML-parser dependency**).
- **Rate limit:** one token bucket per host, ~1 req/s; disk-cached replay
  bundles under `var/` keyed by normalized URL. **No live network in CI** —
  integration tests replay fetches/sitemaps/robots from disk fixtures.
- **Persist so re-scrapes skip discovery:** a Subject with a current
  `menu_url` Bronze record is not re-crawled; discovery is idempotent and
  re-runnable. *(Refined by
  [Amendment 2](#amendment-2-2026-09-23-record-grain-and-re-run-rules): the
  registry and a changed website both supersede a saved menu-URL.)*

### 4. `config/sources.yaml` manual registry

- A human-editable YAML registry (PyYAML): per host, a known-good website
  and/or menu-URL, plus a `location_unique: bool` flag recorded for a future
  URL-promotion unit (not acted on now). Ported in spirit from V1's
  `config/meal_deal_sources.yaml` (ROADMAP §3.2 process 8).
- **Structurally validated in code, with a CI test** that a malformed registry
  raises — required fields, types, and HTTP(S) URL well-formedness — so a bad
  registry breaks the build, not runtime. (Hand-rolled rather than a
  `jsonschema` dependency; the schema is four fields.)

### 5. Schedule and where it runs

- A re-runnable, idempotent CLI in `apps/discovery/` (composition root,
  ADR-0004), run on the **Orange Pi** alongside the API (ADR-0009 §3), ~monthly.
  Determinism comes from Bronze idempotency, not run-once side effects.

### 6. Hazard reaffirmed

Website equality is an **Organization-level signal, never an Establishment
identity key** (ADR-0009 §"A concrete hazard"). No code path in this unit sets
a shared brand website as a `canonical_url` or otherwise routes two
Establishments into one on URL equality. The registry `location_unique` flag is
the only path to a URL match key, and it is opt-in per row.

## Alternatives considered

| Axis | Option | Pros | Cons |
|------|--------|------|------|
| Overpass | **Defer (chosen)** | 82.1% already; no new source/dep; smallest diff | No fallback for the ~18% without an Overture site |
| | Include now | Fills some website gaps | New source + `overpy` dep for small marginal gain |
| Persistence | **Bronze payload + Evidence (chosen)** | Zero migration; additive like ADR-0009; provenance-native | Reads go through Bronze/Gold, not a direct column |
| | New identity columns | Direct typed reads | models + alembic = hard stop-and-ask; expensive-to-reverse |
| | New `identity.venue_url` table | Queryable + provenance, existing tables untouched | Still a migration/new model = stop-and-ask |
| Menu-URL grain | **Per-site (chosen; per-venue records, Amendment 2)** | Matches reality; chain→one, independent→own | Chain locations share one menu-URL (correct, but coarse per-location) |
| | Per-Establishment | Explicit per-location menus | Duplicates a shared brand menu across N locations |
| Discovery client | **httpx + stdlib (chosen)** | No new dep; robots/sitemap/anchor all stdlib | Hand-rolled crawl vs. a framework |
| | Scrapy/Crawlee now | Batteries included | Framework choice is Phase 5 (now ADR-0013) — premature here |
| Registry format | **YAML / PyYAML (chosen)** | Matches every doc + V1 parity; best human-edit format | One small runtime dep (owner-authorized) |
| | TOML / stdlib tomllib | Zero dep | Deviates from the documented `.yaml` name |
| Registry validation | **Hand-rolled + CI test (chosen)** | No dep; precise errors for four fields | Not a formal schema doc |
| | jsonschema | Formal, declarative | A dependency for a four-field registry |

## Consequences

- **No schema migration**, and the only new dependency is **PyYAML**
  (owner-authorized, optimal fit for the registry) — the migration hard gate is
  fully cleared and the dependency gate is a single, small, well-typed library.
  This unit stays as cheap to review as ADR-0009's additive discovery.
- **Menu-URL coverage becomes measurable** (currently 0). Like website
  coverage, the actual figure is the Phase 4 deliverable to report.
- **Website reads still go through Bronze** until the Gold `venue_url`
  projection lands; acceptable — the retro already read website coverage this
  way. The scraper (Phase 5) will want the Gold projection; that dependency is
  when it gets built.
- **The ~18% of venues without an Overture website** get no website from this
  unit except via the manual registry — an accepted gap, revisitable with
  Overpass later.
- **Outbound crawling of third-party restaurant sites** enters the blast
  radius. Etiquette (robots.txt, UA, per-host rate limit, replay cache) is a
  hard requirement, not a nicety; a scraper that gets the project IP-banned
  costs more than the data.
- Keeping every URL out of the Establishment match key **preserves the
  no-collapse guarantee** ADR-0009 established.

## Stop-and-ask / open items for review

- **`config/sources.yaml` shape** — confirm the fields (host, website,
  menu_url, `location_unique`) and that JSON-Schema validation belongs in CI.
- **Gold `venue_url` projection** — confirm it is deferred to first-consumer
  (Phase 5/7), not built in this unit.
- **`infra/` touch** — a monthly scheduler on the Pi is an ops detail of this
  unit (ADR-0009 §3); any `infra/` change still gets a careful read (CLAUDE.md).

## Amendment 1 (2026-09-23): crawler etiquette

The 2026-09-22 codebase review (R05, R13, R14, R74, R79) found that §3's
etiquette was not delivered: stdlib `RobotFileParser` applies the *first*
matching rule and ignores `*`/`$` (so `Allow: /` + `Disallow: /menu` fetched
`/menu`), an unreachable robots.txt meant "crawl everything", and httpx
followed redirects to any host — past robots, the throttle, and onto private
addresses. Owner decisions D2 (remediation checklist) replace §3's etiquette
bullets with:

- **robots.txt is parsed with [`protego`](https://github.com/scrapy/protego)**
  (Scrapy's parser; BSD-3-Clause, pure Python, no transitive dependencies,
  typed) — RFC 9309 longest match, Allow wins ties, `*`/`$`, per-UA groups,
  `Crawl-delay`, `Sitemap:`. Owner chose a known library over a hand-written
  matcher (D2.1). This supersedes the "httpx + stdlib" row below for robots
  only; everything else stays stdlib.
- **robots.txt outcome** (RFC 9309 §2.3.1): 2xx → its rules; 4xx → allow all;
  5xx, network error, or a refused redirect → skip the whole site this run
  (D2.2). A `Crawl-delay` is honoured; one above 60 s skips the site.
- **Redirects** are followed by hand, max 5 hops, http/https only, same site
  (host, `www.` ignored), host must resolve to public addresses only; every hop
  is robots-checked and throttled (D2.3). Homepage links resolve against the
  post-redirect URL and `<base href>`.
- **Size cap:** bodies are streamed and abandoned past 3 MB (D2.4).
- **Cache:** atomic writes; every entry carries `fetched_at` and expires after
  7 days — robots.txt and failures per D2.5; a Pi run takes a day or two, so
  good pages are "kept for the run" (D2.5) and the next monthly run re-fetches.
- **Out of scope, recorded for later:** a classifier for pages of interest
  (Phase 5; ranks/verifies candidates, never overrides robots), and whether to
  ever override a robots `Disallow` (needs its own ADR, with blocked-site data
  from a Pi run first). See the checklist's D2 notes.

## Amendment 2 (2026-09-23): record grain and re-run rules

The 2026-09-22 codebase review (R04, R07, R15, R16, R32, R57, R73) found that
re-runs were neither safe nor idempotent, and that the "one per chain" wording
above does not match the code. Owner decisions D3 (remediation checklist) settle:

- **Grain is per venue** (D3.6). Website and menu-URL records are keyed by the
  venue's GERS id and assigned to the venue's Organization. Discovery mints one
  Organization per Overture POI today, so chain locations each get their own
  records (usually with the same URL). One-per-chain needs the Organization
  merge work first (venue-lifecycle sessions S12/S13). An Establishment
  deduped from several Overture records is processed once, from its most
  recently observed record (by `observed_at`; ties to the oldest record, so the
  key stays stable).
- **`needs_review` is never overruled** (D3.1). If a website or menu-URL record
  is in `needs_review`, the run counts it and skips it: no write, no assign,
  and no crawl of a disputed website. A venue whose Organization is no longer
  current is counted (`org_not_current`) and skipped instead of failing the run.
- **The registry always wins** (D3.2). A registry `menu_url` that differs from
  the saved one is appended as a new version of the same record; it stays
  assigned. **A changed website re-runs menu discovery**; a new menu-URL is
  appended only when discovery succeeds, otherwise the saved one stays current.
  Superseded values are not deleted: every earlier version stays in Bronze
  (immutable `source_record_version` rows), which is the history of replaced
  URLs.
- **Unchanged values are not re-persisted** (R16). A record whose latest saved
  payload equals the new one writes nothing, so a monthly re-run adds no Bronze
  rows for unchanged venues.
- **Commit every 100** (D3.3). Both discovery CLIs commit every 100 venues/POIs.
  `resolve_urls --limit N` counts only venues that need work (a write or a
  crawl), so chunked runs advance. A venue where no menu was found has nothing
  saved and is re-crawled each run until failed fetches are recorded in Bronze
  (D4.2, session S6).

## Amendment 3 (2026-09-23): menu-page verification and platform sites

The 2026-09-22 codebase review (R08, R33, R34, R75, R76) found that §3's
discovery mechanics accepted "any 200 HTML page" as a verified menu, joined
well-known paths onto shared platform hosts, matched a menu lexicon too
loosely, mishandled sitemap indexes and `.xml.gz`, and "fixed" garbage
website strings into bogus URLs. Owner decisions D3.4-D3.5 (remediation
checklist) settle:

- **A candidate is verified, not just fetched** (D3.4, R08). A candidate that
  is `#`, empty, non-http, or resolves to the homepage itself (directly, or
  via a redirect, or via body content identical to the homepage's) is never a
  menu URL. A candidate that does fetch is accepted only when its own URL
  path, `<title>`, or first heading carries a whole-token menu word and its
  body differs from the homepage's — no HTML-parser dependency, still stdlib
  `html.parser` (`apps/discovery/menu_url.py`). These are cheap, deterministic
  pre-filters; a content classifier that ranks or verifies candidates (never
  overriding robots) is out of scope here and gets its own ADR in Phase 5,
  same as Amendment 1 already recorded.
- **Catch-all / soft-404 hosts are detected, not trusted** (D3.4, R08). The
  first time a well-known path answers 200 on a site, `SiteFetcher` probes one
  random, almost-certainly-nonexistent path there (never otherwise, so most
  sites cost no extra request). If that 200s as HTML, the site
  answers 200 for anything, so a well-known path's own URL (`/menu` always
  contains "menu" by construction) is not evidence of a real menu there — only
  its `<title>`/heading count for those candidates on that site.
- **The menu lexicon is whole-token, with a blocklist** (D3.4, R34). Matching
  was already whole-token (`/menu-of-services` matches "menu" as a token, not
  a substring), so the false positives came from having no veto: a blocklist
  (`services`, `safety`, `careers`, `policy`, `donations`, `bank`, `admin`,
  `wp`, …) now rejects a link or page even when a menu term also matches, so
  `/menu-of-services`, `/wp-admin/nav-menus.php`, `/food-safety-policy`, and
  "Food Bank Donations" are rejected while `/menu`, `/dinner-menu`, and
  "Dinner Menu" still match.
- **Sitemap matches no longer crowd out homepage anchors** (R34). Sitemap and
  anchor candidates are interleaved rather than concatenated before the
  `MAX_CANDIDATES` cap, so a site with many sitemap-matched entries (e.g. a
  blog's tagged posts) cannot fill every candidate slot before a homepage
  anchor is ever tried.
- **Sitemap indexes, robots `Sitemap:` lines, and `.xml.gz` are handled**
  (R75). A sitemap *index*'s `<loc>` children name sitemap documents, never
  page candidates, and are expanded up to `MAX_SITEMAP_CHILDREN` (5); a site's
  robots.txt `Sitemap:` lines (read via `protego`'s parsed rules, same-site
  only) are tried before the `/sitemap.xml` convention; a `.xml.gz` URL whose
  body carries the gzip magic bytes is gunzipped with its own
  decompressed-size cap (independent of the compressed fetch cap) so a small,
  hostile payload can't expand into a memory bomb (one served with
  `Content-Encoding: gzip` is already decoded by httpx and passes through).
- **Shared platform hosts are a fallback, one menu URL per venue** (D3.5,
  R33). A small, explicit host list (Toast, Square, Clover, Facebook,
  Instagram, DoorDash, Uber Eats, Grubhub, Linktree, and alike) is never
  probed at its own well-known root paths — a shared platform's `/menu`
  belongs to the platform, not the venue, and a platform's root
  (`https://www.facebook.com/`) is never a venue's page. When the venue's
  *own* website is a non-root page on one of these hosts, that page is itself
  the menu-URL candidate
  (signal `"platform"`), verified only by fetching it — still through the
  full robots/redirect/public-IP policy, since `SiteFetcher`'s same-site
  check is relative to the URL being fetched, not the venue's original site.
  When the venue's website is its own site, a same-site menu candidate still
  wins; only if none verifies does a homepage link to a venue page on an
  *ordering* platform (e.g. `toasttab.com/<venue>`, a DoorDash store page) get
  accepted, same signal. Social links (Facebook, Instagram, Linktree) are on
  nearly every restaurant homepage and are not a menu, so they never serve as
  that fallback; nor does a platform root such as a "Powered by Toast" footer. Only one menu URL is stored per venue today (D3.5); reconciling a
  site's menu against a platform's when both exist needs a record-contract
  change and is deferred to S5/S6 (D4), same as Amendment 2's grain
  discussion — the owner noted this data should still be collected even where
  it duplicates the site's own menu, since some venues have no menu anywhere
  but a platform.
- **`_coerce_website` no longer "fixes" garbage into a bogus host** (R76). Its
  `https://` retry (for an Overture string missing a scheme) is trusted only
  when the retry parses into a host with a dot: `'http:/site.com'` (a typo'd
  single slash) parsed on the old retry as scheme `https`, host `http` — a
  URL shape, not a website — and was silently turned into
  `https://http/site.com`. That retry is now rejected instead.

## Implementation notes (2026-09-28)

- Decision summary "adds no runtime dependency": the unit adds PyYAML (owner decision 4) and, since
  Amendment 1, `protego` (`pyproject.toml`).
- §3 "HEAD/GET": the client sends GET only (`apps/discovery/web_client.py`, `_client.stream("GET", ...)`).
- Stop-and-ask asks whether JSON-Schema validation belongs in CI; owner decision 4 settled it:
  validation is hand-rolled in `apps/discovery/registry.py`, no `jsonschema`.

## References

- [ROADMAP.md](../../ROADMAP.md) Phase 4; [RFC-0001](../rfc/0001-menu-pricing-first.md) §D3, PR 6
- [ADR-0009](./0009-venue-discovery-source-dedupe-and-schedule.md) (source/dedupe/schedule; the hazard this preserves)
- [ADR-0004](./0004-modular-monolith-identity-and-lifecycle.md) (Gold vs identity placement, composition root)
- [Phase 4 retro](https://github.com/First-Helios/First-Helios/blob/45003519932cc2040f855e3141876829811f04a1/docs/retro/2026-09-21-phase-4.md) (82.1% website coverage, menu-URL = 0)
- V1 port hints (`V1-Graveyard`): `collectors/meal_deals/osm_url_resolver.py`
  (URL canonicalization), `config/meal_deal_sources.yaml` (registry shape)


## Amendment — ADR-0011 (accepted 2026-09-27)

Website provenance points to the upstream release or registry. Verified menu provenance retains response hashes, final URLs and fetch times. Failed/skipped sites are recorded with a 20-day retry window. Ordering-platform records use independent per-GERS/domain keys; since S6b, homepage links to ordering platforms are verified and saved even when an own-site menu verifies (first link per platform host, at most `MAX_PLATFORM_CANDIDATES`). See [ADR-0011](./0011-provenance-endpoints-vs-identity-match-keys.md) for the accepted contract and rebuild requirement.

## Amendment — ADR-0015 (accepted 2026-09-29)

Amendment 3's own-site menu-page verifier is replaced by the ADR-0013 page classifier (`classifier-v1` at acceptance, `classifier-v2` since S6f). Saved menu URLs record their verifier and are re-verified when it changes or after 90 days; one that fails is re-discovered or withdrawn to `needs_review`. Platform pages pass the same page check, and a chain homepage's platform links are kept only for the location whose address the page shows. See [ADR-0015](./0015-menu-url-reverification.md) for the accepted decision.

## Amendment — ADR-0022 (accepted 2026-10-27)

D3.5's one own-site menu URL per venue is replaced: a venue keeps up to three verified own-site menu pages. The first stays `<gers>` while it verifies, and the others are keyed `<gers>|<path>`. Meal-period link names are candidates, `MAX_CANDIDATES` is 12, near-copy pages are dropped, and a deep-link website page is itself checked. See [ADR-0022](./0022-several-menu-pages-per-venue.md).

## Amendment 4 (2026-12-04, accepted): an unreachable robots.txt counts as unavailable after 30 days

**Status:** Accepted 2026-12-04 by the owner (session P8-44). It reverses Amendment 1's owner
decision D2.2 for robots.txt that answers `5xx` or can't be reached. Built in the same PR.
Record: [P8-44 pre-scan loss refinement](../reviews/2026-12-04-p8-44-pre-scan-loss-refinement.md) §2.

**Owner decision (2026-12-04).** "`robots_unavailable` grants permission until a new scan says
otherwise", framed as [RFC 9309 §2.3.1.4](https://www.rfc-editor.org/rfc/rfc9309#section-2.3.1.4):
a crawler must assume complete disallow while robots.txt is unreachable because of server or
network errors, and *may* treat it as unavailable (allow all) once it has been unreachable for a
reasonably long period, for example 30 days.

**The rule.**

1. **robots.txt is read on every run, as today.** A `2xx` applies its rules, a `4xx` allows all
   (unchanged). Any successful read applies its rules at once, whatever the record below says.
2. **A `5xx` or a network error** (timeout, refused or reset connection, TLS failure, a resolver
   failure other than "no such name") is *unreachable*. If the host's robots.txt has been
   unreachable for **at least 30 days** by the Bronze record (item 4), the site is crawled as if
   robots.txt allowed everything. Under 30 days, or with no record, the site is skipped
   (`skipped/robots_unavailable`) as before.
3. **Nothing else changes.** The same User-Agent, the 1 request/s per host pacing, the size cap
   and the same-site redirect rule apply. If the homepage doesn't answer either (a network error
   or a `5xx`), the attempt's verdict stays `skipped/robots_unavailable`, so a venue still moves
   on to its Foursquare or OSM website (ADR-0032 Amendment 1). A homepage that answers is crawled
   and verified like any other site.
4. **The record (Bronze, no schema change).** A host's robots.txt is dated by the first Capture of
   the trailing run of discovery Captures (`menu-url-discovery`) on that host whose reason is
   `robots_unavailable`. Any other verdict on the host ends the run, because robots.txt was
   read then (or the site was gone). A menu URL found under the rule gets a payload note
   `robots_unavailable_since` (its record's start). A successful discovery ends the Capture run,
   but robots.txt was never read, so the note keeps the host dated. The menu-page fetch stage and
   re-verification read the same record, so a page found under the rule can be fetched and
   re-checked under it. A later pass that reads robots.txt writes the URL's next Version without
   the note.

**Measured** (record §2: 199 of the 639 `robots_unavailable` websites, 732 venues, seeded).
robots.txt redirects to another host 49 % (95 % CI 42–56 %), TLS failure 17 %, readable again
now 15 %, timeout 7 %, `5xx` 4 %, connection reset or refused 4 %, DNS 4 %. Every site has been
unreachable since the October discovery runs (36–64 days, median 63). The rule applies to 68 of
the 199. For 59 of them the homepage doesn't answer either, 8 answer a Cloudflare `52x`, and
1 answers `200` and verifies a menu (Baked by Amy's): about **3 websites catalog-wide (95 % CI 1–18)**. None of
the 68 has a JavaScript-only homepage.

**Not covered by the 30-day framing (flagged; owner question, answered in Amendment 5).**

- **robots.txt that redirects to another host** (`redirect_refused`): 49 % of the sample. It is
  not unreachable: the server answers, with a redirect the fetcher refuses (Amendment 1 D2.3).
  92 of those 98 homepages redirect off-site too (78 to the same host), so following only the
  robots.txt redirect would gain nothing. The website has moved: see Amendment 5.
- An oversized robots.txt (`too_large`), a `Crawl-delay` above 60 s and a status outside
  2xx/4xx/5xx keep today's skip.

**Agent decisions inside the rule** (recorded so they can be reversed):

- The rule is static-fetch only. The renderer reads robots.txt through the browser (ADR-0013
  Amendment 2) and still refuses a host it can't read. In the record's sample, none of the sites
  the rule opens has a JavaScript-only homepage, so nothing is lost today.
- The menu-page fetch reads the note, but no stage records a successful robots.txt read on its
  own. A note can outlive a robots.txt that became readable and then unreachable again, until the
  URL's next re-verification (90 days) rewrites it.
- `record_candidates` and `coverage_replay` (measurement tools) keep the old rule.

## Amendment 5 (2026-12-04, accepted, built 2026-12-06): a website that moved to another host

**Status:** Accepted 2026-12-04 by the owner (session P8-44, "guarded follow", the agent's
recommendation). **Built 2026-12-06** (session P8-50, see [Build notes](#build-notes-amendment-5-p8-50)). It extends Amendment 1 D2.3 (same-site redirects only) for one
case. Record: [P8-44](../reviews/2026-12-04-p8-44-pre-scan-loss-refinement.md) §2.

**The case.** A website whose homepage (and usually robots.txt) redirects to another host has
moved. Today it ends at `skipped/robots_unavailable` or `skipped/redirect_refused`. Of the 98
sampled websites whose robots.txt left the host, 91 homepages left it too.

**Measured** (the 92 moved websites, 107 venues; the new host crawled as the website under its
own robots.txt, the discovery User-Agent, `classifier-v2+v3`):

| New host | Sites | A page passes the page check | …and names the venue |
|---|---|---|---|
| Expired-domain parking or hijacked spam | ~32 | 0 | 0 |
| The same chain's brand site (Sonic ×17, Burger King ×3, Maggiano's, Freddy's, Starbucks, …) | ~28 | 19 | 1 (Maggiano's) |
| The same restaurant on a new domain | ~15 | 5 | 4 (Pinthouse, Swedish Hill, The Flower Shop ATX, El Monumento → Encantada) |
| Hotels, venues (Hilton, Hyatt, Marriott, Bowlero, UFC) | ~10 | 1 | 0 |
| Other (403s, sign-in pages, link shorteners) | ~7 | 0 | 0 |

With the guard: 5 of 92, about 16 websites catalog-wide (95 % CI 7–36). No find showed the
venue's street address on the menu page.

**Decision.**

1. When a website's homepage redirects to another host, the final host is crawled as the
   website for this attempt. It is a different site with its own robots.txt, read and obeyed on
   every hop, with the same User-Agent, pacing and size cap. A moved homepage's redirect chain
   is still capped at five hops and public addresses only.
2. **Guard.** A page found there is kept only if it passes the page check, **shows the venue's
   name or street address** (on the page or the new homepage), and passes `place-v3`. Without the
   guard it is dropped, so a parked or hijacked domain can never supply a menu.
3. Provenance: the menu-URL record keeps the Overture website and the new host
   (`moved_from`/`found_via`). The new host is never stored as the venue's served website.
4. Its build goes in the ADR-0033 order of work (after D3, which shares the same-registrable-domain
   question for Sonic-style store-locator moves).

### Build notes (Amendment 5, P8-50)

- **Order (owner, 2026-12-06).** Item 4 placed the build after ADR-0033 D3; the owner let it go
  first. Its code path is a homepage that redirects off its host, D3's is an off-site menu link;
  the shared same-site question is ADR-0033 Q4, which the build follows.
- **Where.** `SiteFetcher.discover_menu_attempt` (`apps/discovery/web_client.py`): when the
  homepage's same-site fetch ends `redirect_refused`, the chain is followed again to any public
  host (`_moved_homepage`), at most five hops, each under its own host's robots.txt, paced, size
  capped. The final URL is crawled as the website; the website's own cache entry keeps its
  same-site verdict. The guard, provenance and re-checks are in `apps/discovery/url_pipeline.py`
  (`moved_guard`).
- **Guard.** The page check runs first (only verified pages come back), then the guard, then
  `place-v3`. The name match is ADR-0033 Amendment 1 item 2's (`name_on_page` in
  `apps/discovery/menu_url.py`, built here to the owner's Q8 rule so D3.2 reuses it): every
  distinctive token of the Overture primary name in the page's normalised token set, generic words
  dropped (`GENERIC_NAME_WORDS`, moved to `packages/helios_core/identity/normalize.py`, plus
  "atx"). The address match is `address_on_page`, the same as the chain guard.

**Agent decisions inside the amendment** (recorded so they can be reversed):

- **A sibling subdomain is not a move away (ADR-0033 Q4).** A homepage that redirects to another
  subdomain of its domain (`k.com` → `order.k.com`, `same_domain`) is crawled the same way, but
  its pages are own-site pages: page check and `place-v3`, no name or address guard
  (`moved_guard = same_site`). D3.1 will make such redirects same-site anyway, so the two builds
  agree.
- **The address decides first.** A page that shows both is recorded as `address`.
- **Nothing kept keeps the old verdict.** A moved website with no kept page (nothing verified, the
  guard dropped every page, or `place-v3` rejected them) is recorded `skipped/redirect_refused` as
  before, so ADR-0032 Amendment 1 still tries the venue's next website.
- **Provenance.** The menu-URL payload keeps `website` (the Overture website, never the new host)
  and adds `moved_from` (the same), `moved_to` (the new homepage URL) and `moved_guard`
  (`same_site`, `address` or `name`); `found_via` is the new host's linking page as for any crawl.
- **Re-checks.** A saved moved page is re-verified against `moved_to`, not the Overture website.
  An own-site key's re-check reads the new homepage, so the guard runs again; failing it withdraws
  the page as `failed/moved_unconfirmed` (a new failure reason). A platform key's re-check reads no
  homepage and keeps the platform rules.
- **The record.** Each page found on a new host is written to stderr as one `moved_page {...}`
  JSON line (kept or dropped, guard, place verdict); the report counts `moved_pages_kept_same_site`,
  `moved_pages_kept_address`, `moved_pages_kept_name` and `moved_pages_dropped`.

## Amendment 6 (2026-12-04, accepted): brotli-encoded responses are decoded

**Status:** Accepted 2026-12-04 by the owner (session P8-45, "add brotli"). Built in the same PR.
Record: [P8-44](../reviews/2026-12-04-p8-44-pre-scan-loss-refinement.md) §3, "The brotli
finding".

**Context.** Popeyes store pages (29 `no_menu_found` venues) answer with `Content-Encoding: br`
although the fetcher did not offer `br`. `httpx` decodes `br` only when the `brotli` package is
installed, so the page check saw a 4,382-character binary blob and the site counted as a site
failure. Only Popeyes did this in the P8-44 sample, and the yield after decoding was not
measured (the rendered store page was empty).

**Decision.**

1. **`brotli` is a runtime dependency** (`pyproject.toml`, `uv.lock`). It is a library with
   wheels for x86_64 and aarch64 and has no service, so the Docker and deploy story is unchanged.
2. **Every `httpx` client then decodes `br` and offers it** in `Accept-Encoding` (`gzip, deflate,
   br`), as browsers do. No fetch code changes. The 1 request/s pacing, the User-Agent, robots.txt
   and the size cap are unchanged. `MAX_BODY_BYTES` still caps the *decoded* body, because
   `_read_capped` counts the chunks `iter_bytes` yields after decoding.
3. **Content hashes don't move.** `content_hash` is taken over the decoded body, so a page hashes
   the same whether it arrives as `br`, `gzip` or plain.
4. **A body that claims `br` but doesn't decode** raises `httpx.DecodingError`, an
   `httpx.HTTPError`. The fetch records it as `network_error`, like any transport failure.

**Doc fixes in the same PR** (P8-44 record, "Doc drift"): Amendment 4 now says 8 Cloudflare `52x`
homepages plus Baked by Amy's `200` (was 9 `52x`) and 92 off-site homepages (was 91).
Amendment 5's CI is 7–36 (was 7–35).

## Amendment 7 (2026-12-06, accepted): a robots.txt we can't use no longer stops the crawl

**Status:** Proposed by the agent (session P8-49) on the owner's instruction of 2026-12-05:
"`robots_unavailable` should mean proceed anyway", then re-run those sites. **Accepted 2026-12-06
by the owner**, Q1 answered "crawl immediately" (the literal option, against the agent's
recommendation to keep Amendment 4's 30-day wait). It retires Amendment 4's 30-day gate and
replaces the parts of Amendment 1 D2.2–D2.3 that apply to robots.txt (not to pages). Record:
[P8-49](../reviews/2026-12-06-p8-49-december-discovery-finish.md) §4.

**What `robots_unavailable` covers today.** The static fetcher (`SiteFetcher._load_robots`) skips a
site when its robots.txt:

- redirects to another host: Amendment 1 D2.3 refuses the hop, and that counts as unavailable;
- is larger than `MAX_BODY_BYTES` (3 MB), or answers a status outside 2xx/4xx/5xx;
- answers `5xx` or can't be reached (timeout, TLS, refused or reset connection), unless the host has
  been unreachable for 30 days by the Bronze record (Amendment 4).

The renderer reads robots.txt through the browser (ADR-0013 Amendment 2). It already follows up to
five redirects to any host, but skips on `5xx`, `429`, unreachable, a bot challenge, more than five
redirects or an unusual status, and it never applies Amendment 4's 30-day record.

**Scale (P8-47 scan).** 793 discovery Captures ended `skipped/robots_unavailable`; 476 of the 663
venues in that group were still there after the scan. 221 renders ended `robots_unavailable`
(the browser's robots.txt read of the page's own host).

**Census (P8-49, 2026-12-06).** 790 websites whose latest discovery Capture is a December-scan
`robots_unavailable`. For each, robots.txt was read once with every redirect hop recorded (any host,
up to five), and the homepage once. Discovery User-Agent, 1 request/s per host, read-only
(`var/p8-49/robots_census.py` on the Pi).

| robots.txt now | Websites | …homepage answers `200` on its own host |
|---|---:|---:|
| Redirects to another host; the robots.txt there allows (`2xx`) or is absent (`4xx`) | 392 | 3 |
| Redirects to another host, then unreachable / `5xx` (20), or disallows `/` (3) | 23 | 2 |
| Unreachable on its own host (TLS 154, timeout 67, reset 31, refused 16, other 5) | 273 | 2 |
| `5xx` on its own host | 43 | 1 |
| Readable now on its own host (`2xx` 20, 1 of them disallowing `/`; `4xx` 23) | 43 | 13 |
| More than five redirects | 16 | 2 |

The homepage decides more than robots.txt does: 384 homepages redirect to another host (the website
moved: Amendment 5, not built), 383 fail (TLS 157, timeout 74, `5xx` 42, `4xx` 39, other 71), and 23
answer `200` on their own host. Websites that are crawled (robots.txt allows **and** the homepage answers on its own
host), by rule:

| Rule | Crawled | Of which new vs today |
|---|---:|---:|
| Today (Amendment 4: 30-day wait; off-host redirect = skip) | 12 | — |
| Agent recommendation (30-day wait kept) | 17 | +3 robots.txt redirects, +2 redirect loops |
| **Accepted** (also crawl `5xx`/unreachable at once) | 22 | +5 more (`5xx` 1, TLS 1, timeout 1, off-host DNS 2) |

The 12 that today's rule already crawls (robots.txt readable again, or unreachable for 30+ days)
are held back only by the 20-day re-crawl window: item 6 covers them. P8-44 estimated about 3
websites through the 30-day rule and about 16 through followed redirects; the 16 were Amendment 5's
moved websites (guarded follow of the homepage), which this amendment does not build.

**Decision (accepted 2026-12-06).** A robots.txt we can read applies its rules; one we can't read
no longer stops the crawl.

1. **Redirects.** A robots.txt redirect is followed to any host, up to five hops
   ([RFC 9309 §2.3.1.2](https://www.rfc-editor.org/rfc/rfc9309#section-2.3.1.2)). Each hop must
   resolve to public addresses, waits on its own host's pacing and sends the discovery User-Agent.
   The robots.txt it reaches applies to the original site: `2xx` → its rules (a `Disallow` still
   disallows), anything else → item 2. Pages still follow Amendment 1 D2.3 (same site only): a
   website whose homepage moved is Amendment 5 (accepted, not built), so following robots.txt's
   redirect alone does not crawl a moved site.
2. **Anything but a readable `2xx` = allow all.** `4xx` (as today, `429` included), `5xx`, a network
   error (timeout, TLS failure, refused or reset connection, resolver failure), more than five
   redirects, a `3xx` with no `Location`, a status outside 2xx–5xx, and a robots.txt larger than
   `MAX_BODY_BYTES` all mean the site is crawled as if robots.txt allowed everything
   ([§2.3.1.3](https://www.rfc-editor.org/rfc/rfc9309#section-2.3.1.3) for unavailable; for
   unreachable this is the owner's decision, stricter readings of §2.3.1.4 wait). It is read again
   on every run, and any readable `2xx` applies its rules at once.
3. **Amendment 4's 30-day gate is retired.** Its Bronze record stays as provenance: a `5xx` or
   network-error robots.txt still dates the host (the trailing run of `robots_unavailable`
   Captures, else this attempt), a menu URL found then still gets the `robots_unavailable_since`
   note, and a site whose homepage doesn't answer either still ends `skipped/robots_unavailable`, so
   a venue moves on to its next website (ADR-0032 Amendment 1). Other "allow" cases (item 2) carry no
   note, as a `4xx` never did.
4. **The renderer applies the same rule** to the browser's robots.txt read: only a readable `2xx`
   has rules, everything else allows. A **bot challenge on robots.txt stays a skip**
   (`robots_unavailable`): a challenge is a refusal, not an absence, and we never solve one.
5. **Unchanged:** the User-Agent, 1 request/s per host, a robots.txt `Disallow`, `Crawl-delay` above
   60 s (`crawl_delay_too_long`), the page size cap, and same-site redirects for pages.
6. **One-time re-crawl.** Websites skipped as `robots_unavailable` under the old rule sit inside the
   20-day re-crawl window (`RECRAWL_WINDOW`), so a normal run would skip them until 12-25. A CLI flag
   `--ignore-cooldown`, valid only with `--venues FILE`, crawls the listed venues' websites whatever
   the age of their last failure, in both cooldown checks (`_known_wrong_link` and the menu-URL
   step). Agent decision: the flag, not an automatic exemption by date (which would leave a date
   constant in the code).
7. **The run after merge and deploy:** the venues whose latest discovery verdict is
   `robots_unavailable`, plus venue 9561 (left out of P8-47), with
   `--workers 4 --render --follow-menu-hubs --ignore-cooldown --venues FILE`: 774 venues on 676
   websites (master, 2026-12-06), about 1–2 h. The worker container keeps a one-off 6 GB cap; a
   render that crashes fails `render_crashed` (owner, P8-49: no 30 GB end pass, propose a
   sub-request cap instead).

**Agent decisions inside the rule** (recorded so they can be reversed):

- An oversized robots.txt allows all (the owner's P8-49 brief: "an oversized file … = unavailable =
  allow"), rather than parsing the first part (RFC 9309 §2.5 permits either).
- `429` from the browser read moves to "allow", like the static fetcher's `4xx` reading.
- Amendment 4's record keeps one start date per host (`site_host`); a robots.txt reached through a
  redirect is dated on the original host.

### Owner answer (Amendment 7)

- **Q1** ("Does a robots.txt that answers 5xx or can't be reached still wait 30 days, or do we crawl
  it immediately?"): **crawl immediately** (owner, 2026-12-06).

## Amendment 8 (2026-12-17, accepted): a failed robots.txt read defers, and a refusal stops the host

**Status:** Requested by the owner on 2026-12-17 for the Cloudflare Verified Bot submission
(ADR-0035), and built in the same change. It replaces Amendment 7's allow-on-failure policy for
the static fetcher and the renderer, and it retires ADR-0013 Amendment 1's rule that a platform page
answering `403` is rendered. The first draft (R10 in the
[2026-12-12 review](../reviews/2026-12-12-repository-review.md)) covered only robots.txt.

**robots.txt** (`SiteFetcher._load_robots`, `render.robots_rules`):

- A readable `2xx` supplies the rules, including `Disallow` and `Crawl-delay`.
- `404` and `410` mean the file is missing, and the site may be crawled. A bot challenge outranks
  the status.
- Anything else defers the origin as `robots_unavailable`. That covers `401`, `403`, `429`, `5xx`,
  timeouts, TLS and other network failures, a challenge, an HTML page served as robots.txt, more
  than five redirects and a file over 3 MB. Nothing on the origin is fetched. Discovery can move on
  to the venue's next website candidate (ADR-0032 Amendment 1), which has its own robots.txt.
- A later run can resume after a readable or missing file. Earlier failures are kept as provenance
  (`robots_unavailable_since`). They never make the site crawlable.
- **Cache.** robots.txt entries carry `robots_policy` (`ROBOTS_CACHE_POLICY`). An entry written
  before this amendment is read again, because an old entry for a challenged `404` dropped the
  header that now defers it (review R10). That replaces Amendment 7's re-read of cached
  `redirect_refused` entries.

This follows [RFC 9309 §2.3.1.4](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.3.1.4)
for an unreachable file, and is stricter than §2.3.1.3 for `401`, `403` and `429`.

**Refusals stop the host** (`HostState.note_answer` and `HostState.stopped`, shared by every
fetcher and renderer of a run, including serial runs):

- After a `403` or a `429`, or a bot challenge (a `cf-mitigated: challenge` header, or a `403`,
  `429` or `503` page that names a challenge or CAPTCHA), the host is sent nothing more for the
  rest of the run: no page, no robots.txt and no browser sub-request. The host's bare and `www.`
  names count as one host (`site_host`).
- A page the host was not asked for fails with the status that stopped the host (`http_403`,
  `http_429`, `http_503`), or as `skipped/bot_challenge` when the challenge came with a status
  that is no error (a `200` marked `cf-mitigated: challenge`). It is not cached. A robots.txt that refused is deferred
  (`robots_unavailable`) for every page under it.
- **Retry-After.** On a `403`, `429` or `503`, a `Retry-After` header (seconds or an HTTP date)
  keeps the host stopped until that time. A `503` without `Retry-After` and without a challenge
  does not stop the host. The deadline is saved under the fetch cache (`<cache-dir>/retry-after/`)
  so a later run honours it too.
- **No retry in a browser.** A page the static fetch was refused is never rendered: not in
  discovery (`SiteFetcher._should_render`) and not in the menu pipeline (`MenuPageWriter`). A page
  is rendered only when it was read and needs JavaScript (ADR-0013 §4). A render that is answered
  `403`, `429` or a challenge stops the host the same way, and stays `skipped/bot_challenge`.
- **Not covered.** A `403` or `429` answering a browser sub-request does not stop that host. The
  page's own scripts made the request, and it is counted and left alone.

**Ordering-platform pages** (documentation only, no code change). Discovery reaches a venue's page
on an ordering platform in two ways, and the crawler page now describes both:

1. **The venue's website is the platform page** (Amendment 3, D3.5a): the page itself is the only
   candidate. It is verified by fetching it, and the platform's root and other paths are never
   probed (`platform_root`, `social_link`).
2. **The venue's own homepage links the platform page** (D3.5b, ADR-0011 §7): one page per
   platform host, with ADR-0015's address rule for a chain homepage.

Both routes follow the platform host's robots.txt and pacing and the rules above.

**Docs.** `docs/bot.md` and the published copy (frontend `pages/bot.html`) describe the robots.txt
outcomes, the refusal rules, Retry-After, both platform routes and ADR-0035's verified status.

## Amendment 9 (2026-12-26, accepted): a robots.txt that answers `400` is a missing file

**Status:** Accepted by the owner on 2026-12-26, and built in the same change. It changes one line
of Amendment 8: `400` joins `404` and `410` (`ROBOTS_MISSING_STATUSES`, shared by the static
fetcher and the renderer). Everything else in Amendment 8 stands.

**The gap.** `cdn5.editmysite.com`, the host Square's site builder loads a menu's items from,
answers `/robots.txt` with an empty `400`. Under Amendment 8 that deferred the host, so the
renderer blocked the page's own request for its items and the page came back as a header and an
empty cart. The page check then read it as `not_menu`, and the venue's menu was withdrawn.

**Measured** (Pi, run `20261225T031750Z` and a re-fetch on 2026-12-26):

- 11 menu pages that need the renderer had their menu in October and November and lost it in both
  December fetches.
- One of them (`breadbroth.com/menu`) was traced request by request: the `/products` call to
  `cdn5.editmysite.com` was blocked by our own policy. The other ten were not traced.

**Rule.** `400`, `404` and `410` mean there is no robots file, and the host may be crawled.
[RFC 9309 §2.3.1.3](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.3.1.3) allows this for
every `4xx`. We still defer on `401`, `403` and `429`, because they can mean "not you", and on any
other `4xx`, `5xx`, network failure, challenge, HTML answer or oversized file. A challenge still
outranks the status, so a `400` that carries one defers the host.

**Cache.** `ROBOTS_CACHE_POLICY` does not change. A cached `400` keeps its status, so the
new rule applies to it without a new request.

**Data.** Withdrawn pages come back by themselves once a new fetch is accepted (`restore`).

**Docs.** `docs/bot.md` and the published copy (frontend `pages/bot.html`) name `400`.
