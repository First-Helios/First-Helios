# ADR-0020: Drawn areas in the read API (price summary and items inside a boundary)

**Status:** Accepted 2026-10-23 by the owner, OQ1–OQ6 and OQ8 as recommended and OQ7 changed
(the `boundary` filter on `GET /v1/venues` is built now; see [Owner decision](#owner-decision)).
Proposed 2026-10-23 (session P8-8). Built in P8-9 (PR #119).
[Amendment 1](#amendment-1-2026-11-24-a-typical-first-order-for-the-area-item-list) (**accepted**
2026-11-24, Q1–Q4 as recommended; step 1 built, then the course step after ADR-0016 slice 3) adds
a "typical first" order to point 4's item list.
[Amendment 2](#amendment-2-2026-12-25-what-a-searched-dish-costs-here-and-across-austin-proposed)
(**proposed** 2026-12-25, not built) adds a searched dish's price in the area and across Austin.
**Date:** 2026-10-23
**Phase:** 8 (public v1 site, an [ADR-0019](./0019-public-v1-site.md) follow-up)
**Extends:** [ADR-0007](./0007-gold-price-index-projection.md) (price index: placement,
venue weighting, `MIN_VENUES`, Amendments 1–3), [ADR-0008](./0008-read-api-conventions.md)
(GET-only conventions, error envelope, cursors, 404 vs. empty list),
[ADR-0018](./0018-venue-filters-and-item-price-history.md) (venue filters, `item_id`)
**Depends on:** [ADR-0002](./0002-containerization.md) and ADR-0007 §5 (no PostGIS; lat/lon on
`identity.place`), [ADR-0019](./0019-public-v1-site.md) owner decisions Q1–Q3 and Q7

## Context

### What changed on the client (P8-8 Part A)

The map page no longer shows 0.05° grid squares (First-Helios_Frontend PR #5, stacked on #4).
The reader draws a boundary (3–50 corners, written to the hash as
`#/?area=lat,lon;lat,lon;…` at 5 decimals), and the page lists **the venues with a menu**
inside it. To do that it reads `GET /v1/venues?has_menu=true&limit=200` to the end (941 venues,
5 requests) and runs even-odd ray casting in the browser. It shows **no price** for the drawn
area, because the browser can't compute one honestly:

- **Placement isn't on the wire.** The index places each `(scope subject, source record)`
  family at one venue's point, or leaves it out (ADR-0007 Amendment 1 §5): shared chain or
  platform menus are left out (`shared_menu_url`), and so are Organizations with several
  current venues. The rule runs in Python during the refresh (`gold.price_index._place`) and its
  result isn't stored anywhere.
- **Venue medians aren't on the wire either.** The index is venue-weighted: first each venue's
  median, then `percentile_disc` over those medians (Amendment 1 §2). Reproducing it in the
  browser would take 941 menu fetches and the placement rule above.
- **"Venues with a menu" is not the index's venue set.** Downtown (the Part A hexagon) has
  78 `has_menu` venues, but only 42 placed index venues.

### Facts measured read-only on `helios_laptop` (2026-10-23)

Alembic head `d978bedc2523`. Every connection ran with `default_transaction_read_only=on`.
Timings are warm, 20 runs (5 for `_place`), p50/p95, measured on the laptop with no other load.
Scripts are untracked under `var/p8-8/` in the session worktree (`measure_b.py`,
`measure_v.py`, `measure_q.py`, `polycount.py`).

| Fact | Value |
|---|---|
| `gold.current_menu` | 54,318 rows (75 MB), all priced item/variant rows |
| `identity.place` | 9,996 rows, `ix_place_latitude_longitude` btree on `(latitude, longitude)` |
| Placed families / venues (the index's input) | 477 / 472 |
| `has_menu` venues | 941 |
| Extensions available on the server | `pg_trgm`, `cube`, `earthdistance`, `btree_gist` (none installed); **no PostGIS** |

Polygons:

- **downtown**: the 6-corner hexagon drawn with real clicks in Part A, about 3 km across.
- **citywide**: an octagon around every Place.
- **cell**: the 0.05° cell `30.25,-97.75` drawn as a rectangle.

| Option, per request | downtown | citywide | cell |
|---|---|---|---|
| **R** Re-run `_place`, then the refresh's aggregate SQL | 626 ms (`_place` alone 624 / 685 ms p95) | 639 ms | 627 ms |
| **R′** Given stored placements: bbox + ray casting in Python, then the aggregate SQL over `current_menu` | 1.8 / 2.9 ms | 14.4 / 17.4 ms | 2.6 / 3.3 ms |
| **G** Given stored per-venue medians: bbox + ray casting + `percentile_disc` over ≤ 472 rows | 3.1 / 3.5 ms | 6.3 / 6.9 ms | 3.1 / 3.7 ms |
| Placed venues inside (R = R′ = G) | 42 | 471 | 95 |
| Items page (51 rows) of the placed families inside, no name filter | 1.4 / 1.6 ms (1,324 rows) | 16.4 / 18.0 ms (24,799 rows) | — |
| Same, with an unindexed `ILIKE '%taco%'` on item, variant and section names | 2.2 / 2.7 ms (62 rows) | 34.9 / 36.9 ms (809 rows) | — |
| `has_menu` venue page, bbox (index) + ray casting **in SQL** (a `jsonb` edge list joined per row) | 397 / 403 ms | 5,912 / 6,381 ms | 797 / 814 ms |
| `has_menu` venue page, bbox in SQL, then ray casting **in Python** | 8.6 / 8.9 ms | 40.9 / 44.0 ms | — |
| `has_menu` venue page today, no area | 18.0 / 22.4 ms | | |

**Correctness checks.** These are what the proposal relies on.

1. **R, R′ and G agree exactly** on every polygon: `venue_count`, `organization_venue_count`,
   `priced_count`, p25, median, p75, min and max.
2. **The cell drawn as a rectangle reproduces its Gold row** (95 venues, p25/median/p75
   649/1040/1400, 3,641 priced rows). Even-odd ray casting on an axis-aligned rectangle is
   exactly the half-open range `[south, north) × [west, east)` that `grid_cell` floors into.
3. **A whole-world rectangle reproduces the `all` row** (472 venues, 700/1100/1425, 24,879 priced
   rows). The citywide octagon gives 471 because one placed venue (4407, at
   30.109673,-97.399422) lies outside it.
4. **The SQL ray casting matches the browser's.** Run over the API's own `has_menu` set, it
   returns the same venues the Part A page lists: 78 and 77 (the same id set), 673, 573 and 0.

What the table shows:

- **Placement is the cost**, not aggregation. Once placement is stored, any polygon costs
  2–18 ms.
- **Ray casting belongs in Python**, after an index-backed bbox. The SQL `jsonb` version
  scans badly (5.9 s citywide).
- **At 9,996 places the planner often prefers a sequential scan for a bbox this wide.** The
  `EXPLAIN` of the downtown query uses `ix_place_latitude_longitude`; the citywide one does
  not. ADR-0018's tests already force the index with `enable_seqscan = off`.

## Decision (proposed)

### 1. A drawn area reaches the API as a GET parameter: `boundary=lat,lon;lat,lon;…`

The same text the client already writes into its hash. GET keeps ADR-0008's read-only, cacheable,
shareable shape: a link to a drawn area's figures is a URL.

- **Form:** 3–50 corners, `;`-separated. Each corner is `lat,lon` in plain decimal (no
  exponent, at most 6 decimals, the precision of `Numeric(9, 6)`), with `lat` in [-90, 90] and
  `lon` in [-180, 180]. A final corner equal to the first is dropped (closed-ring input
  is accepted). The order and orientation of the corners don't matter.
- **Size:** at most 1,200 characters (50 × `-90.123456,-180.123456;`). Well inside URL limits.
- **Extent:** the bounding box may span at most 2° of latitude and 2° of longitude (OQ2).
  Austin's Places span 0.83° × 0.80°, and the client's "Use the visible map area" at zoom 10 on
  a wide screen is about 1.5° wide.
- **Semantics:** a venue's Place point is inside when even-odd ray casting says so, with
  longitude as x and **exact decimal arithmetic**. A boundary that crosses itself is
  accepted; a point inside it counts where it is wrapped an odd number of times. A zero-area
  boundary is valid and matches nothing.
- **Errors:** anything else is `422 validation_error` (ADR-0008 §4), with a `detail` naming the
  rule it broke. An area that matches nothing is `200` with empty or zero results, never 404.
- **Evaluation:** an index-backed bbox prefilter (`latitude BETWEEN :s AND :n AND longitude
  BETWEEN :w AND :e`), then exact ray casting in Python over the candidates. One pure
  function in `packages/helios_core` (beside `grid_cell`) does the ray casting for every
  caller and for the tests. No PostGIS, no extension.

### 2. Placements are stored by the refresh: one new Gold table (a migration; OQ3)

`gold.price_index_placement`: one row per **kept** placement (ADR-0007 Amendment 1 §5), written
by `refresh_price_index` in the same transaction and at the same `effective_instant` as
`gold.price_index`. Sketch for review; the exact DDL comes with the build:

| Column | Type | Notes |
|---|---|---|
| `subject_id`, `subject_kind`, `source_record_id` | as in `gold.current_menu` | the family; unique together |
| `venue_id` | bigint | the Establishment the family is placed at |
| `latitude`, `longitude` | `Numeric(9, 6)` | that Establishment's Place point at `E` |
| `via_organization` | boolean | placed through its Organization |
| `effective_instant`, `refreshed_at` | timestamptz | as on `gold.price_index` |

- Indexes: a unique index on the family, and a btree on `(latitude, longitude)` for the bbox.
- It is an additive Gold table: no FK into it, no existing table changed, and it is rebuilt in
  full each refresh, so no row is ever migrated.
- 477 rows today.
- The aggregate SQL in `price_index._INSERT_SQL` is split, so cells and drawn areas run the same
  venue-median → percentile query. The query reads `gold.current_menu` joined to the stored
  placements; it doesn't re-run the placement.

Why a placement table and not per-venue medians (**G**): G is 2–3× faster here, but it stores
only statistics. The items list (point 4) needs the families themselves, so G would need the
placement table too, or a second copy of the placement rule. R′ is already 2–18 ms, and it
keeps one source of truth for "which rows are behind this area".

### 3. `GET /v1/price-index/area?boundary=…&category_kind=…&currency=…`

The index's own statistic for the placed venues inside the boundary.

- **Body:**
  - `boundary`, the normalized corners as `[[lat, lon], …]`;
  - `as_of`, the placements' `effective_instant`; null when `items` is empty;
  - `items`, one per category and currency, exactly the `PriceIndexGroupResponse` fields
    (`venue_count`, `min_venues`, `low_sample`, `organization_venue_count`, `priced_count`,
    `unpriced_count`, p25/median/p75/min/max in integer minor units, `oldest_observed_at`,
    `newest_observed_at`, `age_seconds`).
- **No pagination.** The response is bounded, as on `/v1/price-index`: one item today, about nine
  once courses arrive (ADR-0016).
- **The same rules as every Gold row:**
  - venue-weighted `percentile_disc`;
  - item and variant targets only;
  - shared menus and multi-venue Organizations are left out by the stored placement;
  - `MIN_VENUES = 5` (`low_sample` below it; every honesty field still served).
- **The client keeps ADR-0019 Q3:** a `low_sample` area shows its venue count and no median.
- A boundary with no placed venue is `200`, with `items: []` and `as_of: null`. A boundary whose
  venues have only non-priced rows gets an item with `venue_count` 0 and null statistics, as in
  the refresh.
- **Index-backed:** a bbox range on the placement table's `(latitude, longitude)` btree.
  `gold.current_menu` is reached through the existing `uq_gold_current_menu` leading
  `(subject_id, subject_kind, source_record_id)`. There is a no-seq-scan test for each table
  (`enable_seqscan = off`, as in ADR-0018).
- **Tests:**
  - a rectangle equal to any 0.05° or 0.01° cell returns that cell's row field for field;
  - a rectangle around every placement returns the `all` row.

### 4. `GET /v1/price-index/area/items?boundary=…&currency=…&q=…&limit=…&cursor=…`

The priced rows **behind that summary**: the item and variant rows of the placed families
inside the boundary, so the list and the median always describe the same data (OQ5).

- **Each item:**
  - `venue_id` and venue `name`;
  - `item_id` (ADR-0018 §B4; it links to the price trail);
  - `section_name`, `item_name`, and the variant `name` when the row is a variant;
  - `amount_minor` and `currency_code`;
  - `channel` and `service_period`;
  - `observed_at`, `age_seconds` and `source_kind`.
- **Order:** `amount_minor` ascending (cheapest first), then the business grain
  (`subject_id, subject_kind, source_record_id, root_key, target_path, channel, service_period,
  valid_from, valid_to, currency_code`), which is unique (`uq_gold_current_menu`).
- **Cursor:** unpadded base64url compact JSON of the last row's `[amount_minor, …grain]`.
  - Only the canonical encoding decodes, as with the cells cursor (ADR-0007 Amendment 3 §6);
    anything else is `400 invalid_cursor`.
  - It is a business key, not `current_menu.id` (which each refresh replaces, ADR-0018 fact 4),
    so it survives a refresh.
  - It doesn't carry the filters.
  - `limit` defaults to 50, cap 200 (ADR-0008 §3).
- **Cost:** the candidate set is bounded by the placements inside the boundary (24,799 rows
  citywide today), so a page is an in-memory sort: 1.4–18 ms measured. No new index.
- **`q` (OQ6):** an optional case-insensitive substring match on the item and variant names
  (`ILIKE '%' || q || '%'`, with `%`, `_` and `\` escaped), 2–100 characters, no index and no
  extension. It is bounded the same way: 2.2 ms downtown, 34.9 / 36.9 ms citywide. Section
  names are **not** matched: in the measurement, matching them pulled in "Kids Mac & Cheese"
  for `burger` (it sits in a "Burger" section).

### 5. Not proposed

- *(Withdrawn by owner decision 7: the filter is built now.)* **A `boundary` filter on
  `GET /v1/venues` (OQ7).** The client already filters the 941
  `has_menu` venues itself (5 requests per page load). If the list grows tenfold, the same
  validator and bbox-then-Python evaluation would add it in about 40 ms citywide.
- **Name search on venues** (ADR-0019 Q7 stays "later"). **`pg_trgm`** (an extension).
  **A cap on the polygon's area** beyond the 2° bbox.
- **Caching or HTTP cache headers.** They are a hosting-time question (ADR-0019 Q4).

## Alternatives considered

| Option | Pros | Cons |
|---|---|---|
| **Transport: GET `boundary=` polygon** (proposed) | GET-only like every endpoint; a URL is shareable and cacheable; same text as the client hash; 1,200-char cap | Long URLs in logs; a custom text form rather than a standard one |
| Transport: GET bounding box only | Trivial to validate; one index range, no ray casting | Not what the reader drew: a diagonal street or a river bend becomes a rectangle with up to twice the venues; the client would show one area and price another |
| Transport: POST GeoJSON | A standard shape; no URL length limit | Breaks ADR-0008's GET-only reads; not cacheable or linkable; a JSON body triggers a CORS preflight once public; GeoJSON is `[lon, lat]` while every Helios field is lat-first; needs a request-body schema |
| **Placements: Gold placement table** (proposed) | Stores the 0.6 s step once per refresh; 2–18 ms per area; one source for summary and items; additive | A Gold migration (stop-and-ask); one more table each refresh rewrites |
| Placements: per-venue medians table | Fastest summary (3–7 ms) | Items still need the families, so it means two tables or a second placement rule; stores derived statistics that the next category kind multiplies |
| Placements: request time (`_place` per request) | No migration | 0.6–0.7 s per request, growing with families; repeats per-family provenance reads on every hit |
| Placements: memoized in the API process, keyed by `effective_instant` | No migration; 2–18 ms after the first request | Process state in the API (each worker pays 0.6 s once per refresh; invalidation by polling `effective_instant`); placement logic would run inside a request (ADR-0008 §9) |
| Ray casting in SQL | One round trip | Measured 397 ms downtown and 5.9 s citywide with a `jsonb` edge list; without PostGIS, SQL has no polygon type to index |
| PostGIS `ST_Contains` | Real geometry, GiST index | ADR-0007 §5 (owner): no PostGIS; not available on the `helios_laptop` server |

## Consequences

- One Gold migration (a new table only), two new GET paths, new schemas (`PriceIndexAreaResponse`,
  `AreaItemList`, `AreaItemResponse`), a regenerated OpenAPI snapshot, and two new
  `js/endpoints.js` entries in the client (the contract check covers them).
- The refresh writes about 477 more rows. Cells and drawn areas share one aggregate query, so
  they can't drift. Rebuilding the cell rows from the placement table is possible later; it is
  not part of this proposal.
- A drawn area shows two counts that differ on purpose: venues with a menu (the client's list)
  and placed index venues (the summary). The client must label both. Downtown: 78 and 42.
- The items list is honest but long without `q`: 1,324 rows downtown, 24,799 citywide.
- Exact-decimal ray casting on the server and float ray casting in the browser can disagree only
  for a Place point lying on a non-axis-aligned edge to within float error. Such a venue shows
  up in one list and not the other. On an axis-aligned edge both follow the half-open rule.

## Tests and done-when (for the build, after acceptance)

- **Boundary parser:** every accept and reject rule in point 1, the closing-corner drop, the
  2° bbox, `422` bodies with `trace_id`.
- **Ray casting:** the half-open property on rectangles (south and west edges in, north and
  east out), even-odd on a self-crossing boundary, a zero-area boundary.
- **Placement table:** written in the same transaction as `gold.price_index`, at the same
  `effective_instant`; row count equals `PriceIndexReport.placed`; a migration round-trip test.
- **Summary:** every 0.05° and 0.01° cell drawn as a rectangle equals its Gold row, and a
  rectangle around every placement equals the `all` row (run on fixtures in CI and once
  read-only on `helios_laptop`). `low_sample` below 5. `200 items: []` for an empty boundary.
  No sequential scan.
- **Items:** keyset order is total; the cursor survives a refresh (same business key, next
  snapshot); `q` escapes `%`, `_` and `\`; `400` on a non-canonical cursor; the page count
  matches `priced_count` of the summary when `q` is absent.
- `make ci`, the strict DB tests, `alembic check` and the Docker build, as always.

## Owner questions

Each has a recommendation. Nothing in this ADR is built until these are answered.

- **OQ1. Transport.** GET with `boundary=lat,lon;…` (recommended)? Or a bounding box only, or
  POST with GeoJSON (see Alternatives)?
- **OQ2. Limits.** 3–50 corners, at most 6 decimals, at most 1,200 characters, a bbox of at most
  2° × 2°, self-crossing boundaries accepted under even-odd (recommended)? Or reject
  self-crossing boundaries (an O(n²) check, at most 1,225 edge pairs), or a tighter extent?
- **OQ3. Where per-venue figures come from.** The Gold migration: a new
  `gold.price_index_placement` table written by the refresh (recommended; 2–18 ms per area,
  sketch in point 2, exact DDL reviewed with the build). Or a per-venue medians table (3–7 ms,
  items still need placements), request-time placement (~0.63 s per request, no migration),
  or an in-process memo (no migration, process state in the API)?
- **OQ4. Summary endpoint.** `GET /v1/price-index/area` as in point 3: unpaginated, the same
  honesty fields, `MIN_VENUES = 5`, the same placement and shared-menu exclusion, and
  `as_of` from the placements (recommended)? Also confirm the client shows "N venues with a
  menu; M in the index" with the median only when `low_sample` is false.
- **OQ5. Which rows the items list holds.** The rows behind the summary (placed families only,
  so chain menus shared across locations are left out, as in the median; recommended)? Or every
  priced row of every `has_menu` venue inside (it matches the venue list, but it would include
  shared chain menus the median leaves out)?
- **OQ6. Item name filter (reopens ADR-0019 Q7, for items only).** (a) No filter in v1: a
  cheapest-first list paginated to the end. (b) **Recommended:** `q`, an unindexed
  case-insensitive substring on item and variant names, bounded by the boundary's placed rows
  (measured 2.2 ms downtown, 34.9 / 36.9 ms citywide; no extension, no migration).
  (c) `pg_trgm` with a GIN index: an extension and a migration, not justified at 54k rows.
  Venue name search stays deferred as Q7 decided.
- **OQ7. `boundary` on `GET /v1/venues`.** Defer it (recommended): the client filters 941
  `has_menu` venues itself. Or add it now with the same validator?
- **OQ8. Order of work.** After acceptance: one build PR for the migration, refresh, endpoints
  and tests, then a refresh on `helios_laptop` (an owner-approved write, after a `pg_dump`),
  then the client PR (the summary under the count, the items list with `q`). Agreed?

## Owner decision

**Answered by the owner on 2026-10-23**, in session P8-8:

1. **OQ1 transport:** GET with `boundary=lat,lon;…`, as in point 1.
2. **OQ2 limits:** as proposed: 3–50 corners, at most 6 decimals, at most 1,200 characters, a
   bbox of at most 2° × 2°, self-crossing boundaries accepted under even-odd.
3. **OQ3 placements:** the Gold migration, a new `gold.price_index_placement` table written by
   the refresh (point 2). This approves the direction. The exact DDL and migration SQL are
   reviewed in the build PR, as with ADR-0007 Amendment 3.
4. **OQ4 summary:** `GET /v1/price-index/area` as in point 3. The client shows "N venues with a
   menu; M in the index", with the median only when `low_sample` is false.
5. **OQ5 item rows:** the rows behind the summary (placed families only, so shared chain menus
   are left out).
6. **OQ6 name filter:** `q`, an unindexed case-insensitive substring on item and variant names
   (not section names). No extension. Venue name search stays deferred (ADR-0019 Q7).
7. **OQ7 changed: add `boundary` to `GET /v1/venues` now.** It uses the same parser and the same
   exact ray casting as the price-index endpoints. The bbox prefilter runs on
   `ix_place_latitude_longitude`, and ray casting runs in Python. It is ANDed with the
   existing filters. `boundary` together with `area` or `area_kind` is `422`: one geographic
   filter at a time. Paging stays keyset on the Establishment `subject_id`. A page fills from
   bbox candidates in id order after the cursor, until `limit + 1` venues pass the ray cast or
   the candidates run out. The list stays geographic (every current venue whose point is
   inside), as ADR-0018 §A3 defines `area`. Point 5's first bullet is withdrawn.
8. **OQ8 order:** one First-Helios build PR (migration, refresh, the three endpoint changes,
   tests). Then a `pg_dump` of `helios_laptop`, `alembic upgrade head` and a Gold refresh there
   (approved owner writes). Then the frontend PR.

## Amendment 1 (2026-11-24): a "typical first" order for the area item list

**Status: Accepted 2026-11-24 by the owner, Q1–Q4 as recommended** (see
[Owner decision](#owner-decision-amendment-1)). Proposed 2026-11-24 (venue-menu presentation
follow-up). Step 1 (items 2.2–2.4) is built; see [Built](#built-amendment-1-step-1). The course
step (item 2.1) is built after it; see [Built: the course step](#built-amendment-1-the-course-step).
- It was a stop-and-ask change, because it changes point 4's API order.
- Its course step (item 2.1) depends on
  [ADR-0016](./0016-course-labels-for-the-price-index.md) Amendment 3 slice 3, the same
  dependency as [ADR-0022](./0022-several-menu-pages-per-venue.md) Amendment 2 (accepted).

### The gap

The owner, looking at every item in a drawn area on the map: the list opens on "Paper plate
$0.10, Plastic utensils $0.10, Fortune Cookies (1) $0.15, Corn Tortilla $0.20 … this should
also be ordered better."

Point 4 orders the list cheapest first. Without `q`, the cheapest end of any area is add-ons,
condiments and packaging.

**Sample.** A central Austin box (30.24–30.31 N, 97.71–97.77 W), with every page fetched from
the live API on 2026-11-24:
- 165 venues, 10,655 rows;
- area median $12.00.

**Orders compared.** The first 50 rows of each:

| Order | Add-on-like | Non-food group | Distinct venues |
|---|---|---|---|
| A. cheapest first (today) | 50 | 23 | 16 |
| B. food groups first, then cheapest | 50 | 0 | 16 |
| C0. nearest the median | 2 | 8 | 13 |
| C2. nearest the median, venues rotated | 2 | 13 | **50** |
| **C1. food groups, nearest the median, venues rotated** | 5 | **0** | **50** |
| D. food groups first, then dearest | 1 | 0 | 17 (wine bottles and caviar at $295–$500) |

How the columns were counted:
- *Add-on-like* is a rough name rule (add/extra/side/sauce/tortilla/ranch/packet/…) or under
  $3. It over-counts: C1's 5 include "Buffalo Chips" and a "With American cheese" variant.
- *Groups* come from `course-lexicon-v1` on section names, as in ADR-0022 Amendment 2.

**Reading the table.**
- B shows that the course groups alone don't fix the list. The cheapest food-section rows are
  still tortillas, ranch and "add jalapeños" lines.
- Near the median, the rows are dishes.
- C1's first rows are Ribeye Kushiyaki (Little Nishi), Buffalo Chips (Blue Dog Pizza), a
  laitue salad (Le Calamar), Camarones (Nomade) and Barbacoa Dumplings (Lucky Robot): $12.00
  each, all from different venues.
- Without rotation, the first eight rows are all The ABGB at $12.00.

**With `q`, cheapest first stays right.** Searching compares one dish across venues.

### Decision (proposed)

1. **A `sort` parameter on `GET /v1/price-index/area/items`.**
   - `price`: the default. It is point 4's order, unchanged for existing clients.
   - `typical`: item 2.
2. **The `typical` order.** It is total, so the keyset works.
   1. *Course group* (once slice 3 serves `course`), as ADR-0022 Amendment 2 defines it:
      - food: every course except `drink`, `alcohol`, `side` and `other`, and null;
      - then `drink`;
      - then `alcohol`;
      - then `side` and `other`.

      Rows from drink-led venues keep `drink` and `alcohol` in the food group.
   2. *Distance* `|amount_minor − pivot|`, nearer first. Ties go to the cheaper row.
   3. *Venue round.* Among rows equal on 2.1–2.2, a venue's k-th row comes in round k, so one
      venue's $12.00 rows don't fill a page. In SQL this is `row_number()` partitioned by venue
      and the earlier keys, ordered by the business grain.
   4. Then `venue_id`, then point 4's business grain.
3. **The pivot.**
   - It is the boundary's `all` median for the same `currency`: the venue-weighted headline
     figure `/v1/price-index/area` returns. The same code computes it once per request.
   - Category filters don't move it: `/area` has none.
   - The list response gains `pivot_minor`: null for `price`, so the site can say "nearest the
     area median ($12.00)".
   - The `typical` cursor is `[pivot, group, distance, amount, round, venue_id, …grain]`. A
     later page reuses the cursor's pivot, so a walk stays consistent across a refresh that
     moves the median.
   - A cursor from the other `sort` is `400 invalid_cursor`.
4. **The site.**
   - It sends `typical` when there is no `q`, and `price` when there is one.
   - A small control switches between "Typical first" and "Cheapest first". The choice lives in
     the hash as `&sort=`, like `q`.
5. **Two steps.**
   - Build 2.2–2.4 now (C2). It needs nothing from slice 3.
   - Add 2.1 when `course` reaches Gold (C1).
   - Measured difference on the sample: 13 drinks among the first 50 rows with C2, and 0 with
     C1.
6. **Cost.**
   - The window runs over every placed row inside the boundary: 10,655 here, and roughly the
     whole of Gold for a 2° boundary.
   - The build measures the 2° case on `helios_laptop` and reports it, as point 4's tests do
     for `q`.
   - It adds no index and no migration.

### Tests (for the build)

- Point 4's tests run for both `sort` values:
  - the keyset order is total;
  - the cursor survives a refresh;
  - the page count matches `priced_count` when there is no `q`.
- A `typical` walk keeps its pivot across a refresh that moves the median.
- A cursor from the other `sort` is rejected.
- Venue rotation holds: no venue repeats within one round.
- The OpenAPI snapshot is updated. The frontend `endpoints.js` lists `sort`, and the contract
  check passes.

### Owner questions (recommendations first)

- **Q1. Pivot.** The area's headline median *(recommended: it is the figure the page already
  shows)*. Or the plain median of the listed rows: it follows the cuisine filters, but differs
  from the headline.
- **Q2. When.** Build item 5's first step now, and add the course step after slice 3
  *(recommended)*. Or ship both together.
- **Q3. The site's default.** "Typical first" without `q`, cheapest first with `q`
  *(recommended)*. Or "typical first" always.
- **Q4. Venue rotation** *(recommended)*, or plain distance order.

### Owner decision (Amendment 1)

**Answered by the owner on 2026-11-24:** "all answers as recommended".

1. **Q1 pivot:** the area's headline median, the boundary's `all` row for the same currency
   (item 3). Cuisine filters on the list don't move it.
2. **Q2 when:** two steps. Build items 2.2–2.4 now (median distance and venue rotation, no
   slice-3 dependency), then add the course step 2.1 once ADR-0016 slice 3 serves `course` in
   Gold.
3. **Q3 site default:** "Typical first" when there is no `q`, cheapest first when there is
   one. A Typical/Cheapest control writes the choice to the hash as `&sort=`.
4. **Q4 venue rotation:** yes, as in item 2.3.

### Built (Amendment 1 step 1)

Items 2.2–2.4 and 3 are built, without the course step 2.1.

- **API:** `sort=price|typical` on `GET /v1/price-index/area/items`, default `price` (point 4,
  unchanged). `AreaItemList.pivot_minor` is always present: null for `price`, and also null when
  nothing inside is priced.
- **The pivot:** `area_pivot`, which reads the `all` row of `price_index_area` for the same
  currency (with no currency, the first currency's; Gold holds USD only).
- **The order:**
  - `|amount_minor − pivot|`, computed as `numeric` so neither a stored amount nor a cursor's
    pivot can overflow `bigint`;
  - then `amount_minor`;
  - then the venue round: `row_number()` over `(venue_id, amount_minor)`, ordered by the
    business grain. Equal price means equal distance, so this partition is exactly "equal on
    the earlier keys";
  - then `venue_id`, then the grain.

  The window runs over every filtered row (boundary, `currency`, `q`, venue categories), and the
  keyset is applied outside it.
- **The cursor:** `[pivot, distance, amount, round, venue_id, …grain]`, 15 values.
  - The course group is **not** in the cursor yet. The course step adds it, so a cursor issued
    before that change stops decoding (`400 invalid_cursor`, and the client starts again).
  - Only the canonical encoding decodes. `distance` must equal `|amount − pivot|`, and the round
    is at least 1.
  - A price cursor (11 values) is refused for `typical`, and the reverse.
  - A later page uses the cursor's pivot and doesn't read the median again.
- **Tests** (`test/test_api_price_index_area.py`):
  - the typical walk at limits 1, 2 and 200;
  - rotation within a round;
  - `q` narrows the rows but doesn't move the pivot;
  - the pivot is kept across a refresh that moves the median;
  - the empty boundary;
  - an unknown `sort` is `422`;
  - the cursor codec and the cross-sort `400`;
  - no sequential scan on either typical page: the first page runs 4 statements (the `/area`
    pair, then the items pair), and a cursor page runs 2.

**Measured read-only on `helios_laptop`** (2026-11-25, Alembic `73b0e3dba421`, 99,408
`gold.current_menu` rows, 1,014 placements; `default_transaction_read_only=on`). Times are
through the API in process, warm, 20 runs, p50 / p95:

| Boundary | `price` first page | `typical` first page | `typical` cursor page | `typical`, `q=taco` |
|---|---|---|---|---|
| 2° × 2° around every placement (693 venues, 58,317 priced rows) | 69 / 71 ms | **570 / 646 ms** | 254 / 274 ms | 408 / 437 ms |
| Central box from the amendment's sample (165 venues, 10,655 rows) | 25 / 27 ms | 109 / 114 ms | 54 / 59 ms | 82 / 87 ms |

- **Where the 2° first page's time goes:**
  - the pivot is 321 ms. It is the same `/area` aggregate the site already requests for the
    summary;
  - the windowed items query is 233 ms, against 63 ms for the price page. Its sort over
    58,317 rows by the text grain spills to disk (16 MB external merge at the default
    `work_mem`).
- **A narrower window was tried and not adopted.** It sorted the grain and the row id only,
  then joined back the page. It saved about 10% (200 against 222 ms), not enough for a second
  query shape.
- **The order on real data:**
  - in both boundaries, the first 50 rows come from 50 different venues, all at the median
    ($10.95 for 2°, $12.00 central);
  - central opens on Sliders (The ABGB), Ribeye Kushiyaki (Little Nishi), Buffalo Chips (Blue
    Dog Pizza), Naonis Prosecco (Dovetail Pizza);
  - drinks still appear (Prosecco, Champagne), which is the gap the course step closes.

### Built (Amendment 1, the course step)

Item 2.1, on top of step 1 and ADR-0016 slice 3 (`gold.current_menu.course`).

- **The group:** a SQL `CASE` on each row, in `price_index_read._COURSE_GROUP`:
  - 3 for `side` and `other`;
  - otherwise 0 at a drink-led venue;
  - otherwise 1 for `drink` and 2 for `alcohol`;
  - otherwise 0 (food, null included).

  Drink-led means a `place_type` in `categories.DRINK_LED_PLACE_TYPES`: cafe, coffee_shop, bar,
  brewery, pub and juice_bar, the list in ADR-0022 Amendment 2 item 2. The venues come from one
  uncorrelated subquery on `gold.venue_category` (`ix_gold_venue_category_filter`), inside the
  same statement, so the statement counts above are unchanged.
- **The order:** the group comes first, before the distance. The venue round is partitioned by
  `(venue_id, group, amount_minor)`, so it still holds exactly the rows equal on every earlier
  key.
- **The cursor:** `[pivot, group, distance, amount, round, venue_id, …grain]`, 16 values. The
  group must be 0–3. A step-1 cursor (15 values) is `400 invalid_cursor`.
- **Only display groups move.** The pivot is still the headline `all` median, and `course`
  rows in the index don't change it.
- **Tests:**
  - the walk at limits 1, 3 and 200: food (a drink-led café's drinks included), then drink,
    alcohol, side and other;
  - rotation within a group;
  - bad and old cursors;
  - the no-sequential-scan plans for both typical pages.

## Amendment 2 (2026-12-25): what a searched dish costs, here and across Austin (proposed)

**Status:** Proposed. Nothing is built until the owner answers the questions below. It adds one
endpoint. No migration, index or dependency.

### The gap

Search "taco" and the page still headlines the area's median for **every** menu item. The list
below runs cheapest first. Nothing says what a taco usually costs here, or whether that is more
than elsewhere in Austin, which is the question a visitor brings.

### Measurements

Read-only on the Pi's public database, 2026-12-25, JIT off. Each figure is a median over
restaurants of each restaurant's own median matching price, in USD. "Downtown" is the site's
shortcut box; brackets hold the number of restaurants.

**The item list's matching is wrong for a statistic.** It finds the text anywhere in a name, so
`latte` also finds "p**latte**r":

| `latte` | Anywhere in the name | Whole words |
|---|---|---|
| Austin, median | $7.50 (231) | **$6.00 (123)** |
| Austin, middle half | $5.90 to $19.99 | **$5.25 to $6.50** |
| Downtown, median | $6.13 (22) | **$6.00 (17)** |

With the "anywhere" rule The Domain's latte came out at $34.25.

**With whole words:**

| Search | Downtown | Austin | Austin, middle half |
|---|---|---|---|
| `latte` | $6.00 (17) | $6.00 (123) | $5.25 to $6.50 |
| `taco` | $13.00 (17) | $11.50 (243) | $6.00 to $15.00 |
| `burger` | $15.25 (28) | $14.95 (209) | $11.99 to $17.00 |
| `pizza` | $17.00 (8) | $13.00 (120) | $9.22 to $18.00 |
| `margarita` | $13.25 (23) | $13.00 (148) | $9.00 to $15.00 |
| `iced tea` | $4.00 (18) | $3.50 (190) | $3.00 to $4.46 |
| `ramen` | too few (3) | $14.00 (33) | $11.50 to $16.00 |
| `pad thai` | too few (1) | $15.75 (33) | $14.00 to $17.00 |

- **The words still cover different things.** `taco` includes one taco at $3.79, a plate at $17
  and a tray of 24 at $150; `coffee` includes a coffee cheesecake; `margarita` a margarita pizza.
  Specific searches are tighter.
- **Leaving out sections labelled side or other** moves most medians by under $1 (`fries` goes
  from $7.00 to $8.40). About a third of priced rows have no course label, so it would not be a
  clean rule.
- **Cost:** 0.59 to 0.68 s for area and city together in one query, whatever the search. Nearly
  all of it reads `gold.current_menu`.

### Decision (proposed)

1. **`GET /v1/price-index/area/search?boundary=…&q=…&currency=USD`.** `q` is 2 to 100 characters
   with at least one letter or digit. It answers with two groups, `area` and `city`, each holding
   `venue_count`, `min_venues`, `low_sample`, `p25_minor`, `median_minor`, `p75_minor` and the
   oldest and newest observation dates.
2. **The index's own rules.** Only the venues the index places; each printed price once
   (ADR-0007 Amendment 4); each venue's median, then percentiles over venues. The city group
   includes the area. Below `MIN_VENUES` (5) a group is `low_sample` and the site shows its count,
   never its median (ADR-0019 Q3).
3. **Whole-word matching, for this statistic only.** The searched words must appear as whole words
   in the item or variant name, ignoring case and allowing a plural `s` or `es`. The dish list
   keeps its "anywhere" rule, so it can show rows the figure leaves out; the page says so. The text
   is escaped and bound, never used as a pattern.
4. **Figures, no verdict.** With a search, the headline becomes, for example:

   > **Taco: $13.00** is the median in this area (17 restaurants)
   > Across Austin: $11.50 (243 restaurants) · middle half $6.00 to $15.00

   No "good price" label, colour or percentage, and no mark on single dishes. The spread is mostly
   what is on the plate, which the data does not say. A line under it reads "Sizes and plates
   differ." The all-items median moves under "About this figure".
5. **Filters.** The figure ignores the cuisine filters, as the area headline does, and says so
   when one is on.
6. **Cost control.** It takes one of the two drawn-area slots (ADR-0031 Amendment 1 A2). The site
   asks once per search and area, separately from the list, so the list never waits for it.
7. **Acceptance.** Strict database tests: `latte` does not match "platter"; one printed price
   counts once; a boundary around everything gives equal groups; a group of four venues is
   `low_sample`. On the Pi, p95 under 1 s over the table's searches.

### Alternatives considered

- **A verdict or a badge on each dish:** the obvious feature, but a $15 taco plate would read as
  "expensive" beside a $4 taco.
- **Computing it in the browser** from the loaded rows: against the site's rule, and wrong while
  the list is still loading.
- **Precomputing medians for common dishes:** faster, but a list of dishes to maintain and nothing
  for other searches. Worth revisiting if the Pi target is missed.
- **Changing the dish list to whole words too:** cleaner, but it changes point 4's accepted
  results and would lose "cheese**burger**" for `burger`. Left as it is.

### Owner questions (recommendations first)

- **Q1.** Show both medians and Austin's middle half with no verdict *(recommended)*, or also a
  label such as "higher than usual"?
- **Q2.** Whole-word matching for the figure while the list keeps matching anywhere
  *(recommended)*, or one rule for both?
- **Q3.** Replace the area headline while a search is on *(recommended)*, or show the comparison
  as an extra line below it?

## References

- First-Helios_Frontend PR #5 (P8-8 Part A, the drawn boundary; stacked on #4, the step 5–6
  re-land) and PR #4.
- `packages/helios_core/gold/price_index.py` (`_place`, `_INSERT_SQL`, `grid_cell`),
  `apps/api/routes/venues.py` (`_has_menu`, `_in_area`), `apps/api/routes/price_index.py`.
- ADR-0007 Amendments 1–3, ADR-0008 §3–§4 and §9, ADR-0018 §A and §B4, ADR-0019 §3 and owner
  decisions.
- Session measurements: `var/p8-8/measure_b.json`, `measure_v.json`, `measure_q.json`,
  `polycount-375.jsonl` (untracked, in the P8-8 worktree).
