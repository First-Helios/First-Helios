# ADR-0032: Inspection leads and secondary discovery sources (APH, TABC, OSM, Foursquare)

**Status:** Accepted 2026-12-03. The owner answered Q1–Q7 as recommended (see
[Owner decision](#owner-decision-2026-12-03)). Amendment 1 is built; APH lead
promotion (decision 3) is not built yet.
**Date:** 2026-12-02

## Context

Discovery has one source: Overture Places ([ADR-0009](./0009-venue-discovery-source-dedupe-and-schedule.md)).
ADR-0009 §1 names OSM as a follow-on unit; nothing else has been decided. On
2026-12-02 the owner provided four more local inputs in `var/Data/` and asked
for a dependable local workflow that finds Austin food venues the catalog lacks
and stages them for Bronze ingestion and evidence-backed promotion.

The tooling that reads, matches and stages is built (`apps/discovery/leads/`,
`python -m apps.discovery.leads`). It writes only files under
`var/discovery-leads/<date>/` and reads the catalog inside a READ ONLY
transaction. This ADR covers what the tooling does **not** do yet: persist four
new Bronze sources and promote matched records into Identity. Both are new
source and ingestion choices, which CLAUDE.md gates on an ADR.

### The cohort, reproduced

Reference date 2026-12-02. Latest inspection per Facility ID dated 2025-12-02 ..
2026-12-02 inclusive. Same-day ties break on the larger InspectionID, then
Facility ID. Two facilities have same-day ties, and their rows are identical.

| Step | Count | Note |
|---|---|---|
| Facilities in window | 4,687 | matches the previous pass |
| Leading number + 5-digit ZIP absent from the current catalog | 1,283 | matches |
| …with coordinates in the ADR-0009 bbox | 1,260 | matches; the other 23 have no coordinates, none are out of bounds |

The catalog baseline is `helios_overture_20261118`, alembic `9b1e5d3c7a20`,
13,137 current non-closed establishments. Catalog keys are `^\d+\s` plus the
trailing ZIP of `identity.place.address`.

**Count reconciliation.** A strict inspection-side parse (number followed by a
space) gives 1,280 / 1,257. The previous pass took `^\d+` with no space, so
`1303-1/2 SHOAL CREEK BLVD`, `13611-1/2 N IH 35` and `1/2/6017 N IH 35` read as
1303, 13611 and 1. That rule reproduces 1,283 / 1,260 exactly and is frozen as
the historical selector in `review.compute_cohort`. The cohort is also written
to `cohort.csv` on the first run; later runs keep those stages and report drift.
Matching uses the corrected number (6017).

The address test is only a selector. 55 of the 1,260 leads are existing catalog
venues: the same number and street under another ZIP or address form, or within
40–75 m by name.

### Inputs as they actually are

| Source | File | Rows used | Key | Meaning used |
|---|---|---|---|---|
| APH inspections | `Food_Establishment_Inspection_Scores_20261202.csv` (data.austintexas.gov `ecmv-9xxi`, last 3 years) | 20,075 rows, 6,443 facilities | `Facility ID` | name prefixes `OOB -` = out of business; `PF/MN/LW/BC/WL/SV/RW -` = jurisdiction; `ABIA/COTA -` = site |
| TABC mixed beverage permits | `Mixed_Beverage_Tax_Permits_20261202.csv` (data.texas.gov `8f4g-cpk9`) | 3,048 in counties 227 Travis / 246 Williamson | `Taxpayer Number`-`Location Number` (documented unique per location) | `Out of Business Date` = stopped doing business; `Responsibility Begin Date` = permit opened; `Location Jurisdiction` Y/N = inside city limits; no coordinates |
| OSM | `texas-261201.osm.pbf` | 5,647 named food/shop elements in the bbox: 3,050 nodes, 2,589 ways, 8 multipolygons | `node/…`, `way/…`, `relation/…` | areas keep their outer rings; a lead inside the area is location evidence |
| Overture | `overture-2026-11-18.0-austin-food.parquet` | 12,295 | GERS id | already in the catalog; used for phones/socials of catalog venues |
| Foursquare OS Places | `fsq-os-places/release/dt=2026-11-17/` | 163,175 in the bbox (of 109,577,627); 25,681 carry `date_closed` | `fsq_place_id` | complete: 100 places files, 10 deltas, 1 categories, every footer readable, no partial files |

### What the review produced (2026-12-02 run)

1,283 rows (1,260 leads plus 23 excluded rows, kept visible). 8,488 non-weak
candidate pairs are in `candidates.csv`.

| Proposed disposition | Rows | Plan action |
|---|---|---|
| `existing_venue` | 55 | assign the APH record (and corroborating records) to the venue |
| `promote_new_venue` (2+ independent sources, not in catalog) | 18 | mint 13; 5 blocked by contradictions |
| `review_*` (single source, partial, rename, shared site, food-secondary, competing, closed, inspection-only) | 392 | hold for the reviewer |
| `exclude_not_public` (schools, childcare, care homes, canteens, Greek houses, civic) | 489 | record only |
| `public_no_menu` (grocery, convenience, fuel, pharmacy) | 268 | record only |
| `exclude_out_of_business` (APH `OOB -`) | 20 | record only |
| `attach_to_parent_facility` (store departments) | 18 | record only |
| `excluded_from_cohort` | 23 | record only |

## Decision

### 1. Four Bronze sources, staged as files first

| Namespace | Kind | External key | `source_url` (endpoint) | Evidence locator |
|---|---|---|---|---|
| `aph-food-inspection` | `facility_inspection` | Facility ID | inspection CSV snapshot | `$['latest']['Restaurant Name','Address','lat','lng']` |
| `tx-mixed-beverage-permit` | `permit_location` | `<taxpayer>-<location>` | permit CSV snapshot | `$['Location Name','Location Address Number','Location Address Text']` |
| `openstreetmap` | `poi_snapshot` | `node/123`, `way/…`, `relation/…` | PBF snapshot | `$['tags']['name']` |
| `foursquare-os-places` | `poi_snapshot` | `fsq_place_id` | `release/dt=YYYY-MM-DD` | `$['name','address']` |

- One observation per record. The payload is source-faithful: the original CSV
  row, all OSM tags, all Foursquare fields. Each APH observation holds every
  inspection of the facility in the file. The `sha256:` content hash uses the
  Overture pipeline's convention, and `observed_at` is the snapshot date.
- `identity_match_url` (canonical URL) stays `None` for all four, for the same
  reason ADR-0009 gives: a brand website is never an Establishment key.
- The leads tool writes `bronze/<namespace>.jsonl`. Every line is round-tripped
  through `BronzeObservation` and its hash is recomputed. A future
  `ingest` command would persist them with
  `persist_source_record_observation`, idempotent on (namespace, key, hash).
- Only records the review touches are staged: every review facility, plus the
  external records chosen as strong matches. On the 2026-12-02 run that is
  1,283 APH, 45 TABC, 157 OSM and 857 Foursquare records.

### 2. Matching rules (built; the review shows the evidence)

- A pair is **strong** when the name similarity is ≥ 0.85, there is no unit
  conflict, and the location agrees: an address match, a lead inside the OSM
  area, or ≤ 75 m. Chain names are stricter: an address match, inside the area,
  or ≤ 40 m.
- An **address match** is the same house number and street in the same ZIP. A
  different ZIP counts only within 1.5 km, because Austin, Round Rock and
  Georgetown reuse street names. TABC records have no coordinates, so they must
  share the ZIP.
- Name containment counts only when it covers ≥ 50% of the words, or when the
  extra words name a place rather than a business: "Chuy's North Lamar" matches
  "Chuy's", but "Congress Ave Grocery" does not match "Congress".
- A shared website or domain is never match evidence. It is reported as
  `website_scope` (`single_location_host` or `shared_host(n)`).
- A name match without location is `same_name_nearby`. A location match without
  a name is `colocated`. Neither merges anything.
- A same-name catalog venue within 250 m blocks a new-venue proposal. The
  reviewer sees it as `review_possible_existing_venue`.
- Facility kind comes from APH name keywords. When the name says nothing, it
  comes from the matched sources' own categories (OSM `shop`/`amenity`,
  Foursquare labels), unless any of them is food service.

### 3. Promotion (not built; this is the gated part)

`promotion_plan.csv` lists one action per facility:

- `assign_to_existing`: `assign_source_record` the APH record and the strong
  external records to the candidate venue. `actor_class="rule"`, with Evidence
  pointing at each observation.
- `mint_establishment`: requires 2+ independent open sources, no
  contradictions, a public food kind, and no same-name catalog venue within
  250 m. Mint Place + Organization + Establishment `provisional` (ADR-0004),
  then assign every listed record.
- A reviewer decision in `decisions.csv` overrides the proposal. A decision
  made against a proposal that has since changed blocks the action until it is
  re-reviewed.
- `hold_for_review` and `record_only` touch Identity not at all. The Bronze
  record is still persisted, so the evidence is kept.
- Promoted venues enter the existing website (ADR-0010) and menu-URL
  (ADR-0015/0024/0025) paths like any venue. A source-supplied URL is only a
  candidate. The review CSV marks it `source_branch_path_unverified` or
  `single_location_host_unverified` until the resolver and place check
  (place-v1) verify it.

### 4. Schedule

Monthly, after the Overture refresh: download the APH and TABC CSVs and the
Geofabrik Texas PBF, and check the Foursquare release with `fsq-status`. Then
run `python -m apps.discovery.leads run --work var/discovery-leads/<date>`
against a copy of the refreshed catalog, carrying `decisions.csv` forward.

## Stop-and-ask (owner)

1. **OSM licence (ODbL, share-alike).** If Helios publishes OSM-derived names,
   coordinates or URLs, the derived database must be shared under ODbL.
   *Recommendation:* use OSM only as match and location evidence. Never use it
   as the source of a published value: prefer the APH name and address, then
   Foursquare. Revisit if the owner accepts ODbL attribution.
2. **Foursquare OS Places (Apache-2.0)** needs attribution in the public site's
   credits. *Recommendation:* accept and add it with the first promoted venue.
3. **DuckDB `spatial` extension** is needed for `ST_ReadOSM`. It is downloaded
   once by DuckDB, used only in the local OSM staging step, and not in the
   Docker image or CI. *Recommendation:* accept as local tooling; no Python
   dependency is added.
4. **Mint coordinates.** The APH lat/lon is the City's geocode of the permit
   address. *Recommendation:* take the address from APH, coordinates from the
   OSM area centroid when the lead is inside it, else Foursquare, else APH, and
   record which one was used.
5. **Promotion bar.** Two independent sources: is that right, or should a
   single source with an address match and name ≥ 0.92 also mint? 78 rows are
   single-source today. *Recommendation:* keep two and review the singles.
6. **Closure signals.** These venues have no GERS id, so ADR-0012 absence
   inference cannot close them. *Recommendation:* a lifecycle amendment that
   treats APH `OOB -`, a TABC `Out of Business Date` and Foursquare
   `date_closed` as closure evidence for venues whose only sources are these.
7. **Food-secondary venues** (hotels, cinemas, golf clubs, airport and COTA
   sites; 123 rows) and **no-menu retail** (268): in scope for the catalog at
   all? *Recommendation:* catalog food-secondary venues only after review; keep
   no-menu retail out of the menu pipeline.

### Owner decision (2026-12-03)

Q1–Q7 accepted as recommended:

1. OSM is match and location evidence only, never the source of a published
   value (name, coordinates or URL).
2. Foursquare OS Places attribution is accepted; it goes into the public site's
   credits with the first promoted venue.
3. DuckDB's `spatial` extension stays local tooling for the OSM staging step,
   not in the Docker image or CI.
4. Minted coordinates: the OSM area centroid when the lead is inside it, else
   Foursquare, else APH, with the choice recorded.
5. The promotion bar stays at two independent sources; single-source rows are
   reviewed.
6. Closure signals (APH `OOB -`, TABC `Out of Business Date`, Foursquare
   `date_closed`) go into a lifecycle amendment, drafted separately and not
   built here.
7. Food-secondary venues are catalogued only after review; no-menu retail stays
   out of the menu pipeline.

## Alternatives considered

| Option | Pros | Cons |
|---|---|---|
| **Stage files, then ingest after review (chosen)** | Review happens before any irreversible Bronze write; files are diffable | One more step |
| Ingest straight into Bronze | Simpler | New namespaces land before licence and promotion rules are agreed; Bronze is immutable |
| Auto-mint every unmatched lead | Fast coverage | ~490 schools, canteens and care homes, ~270 groceries, plus wrong merges at shared sites |
| Website or domain as a match key | Catches renamed chains | The exact chain-collapse hazard ADR-0009 rejects |
| Geocode the 23 leads without coordinates (Nominatim) | Fuller cohort | Out of the historical selector; they stay visible as excluded rows |

## Consequences

- The review is explainable row by row. Each row carries pair evidence,
  competing candidates and contradictions; `candidates.csv` has every feature.
- The reviewer's work survives reruns, and a stale decision is flagged rather
  than silently applied.
- Keyword and category kinds are heuristics. A reviewer will correct some of
  them, for example a hotel restaurant with a public menu.
- Four more Bronze namespaces mean four more refresh paths. Foursquare is large
  (11 GB): staging reads only the bbox, but the download is still the
  operator's job.
- Nothing here changes schema, the resolver, or the API.

## Amendment 1 (2026-12-03, Accepted): secondary websites for catalog venues

**Status:** Accepted 2026-12-03. The owner answered Q1–Q3 as recommended, and
added that a crawl of fewer than 200 websites may run directly on the Pi or the
laptop.

### Context

The Pflugerville link audit ([record](../reviews/2026-12-03-pflugerville-link-audit.md))
found that 212 of 267 current Pflugerville venues never get a menu URL. 44 have
no website, and 168 have an Overture website that discovery could not use: 35
dead domains, sites moved to another domain, social links, bot blocks, and
sites without a findable menu. The base decision above uses Foursquare and OSM
only for APH leads. Matching them to *catalog* venues as well gives 22 of the
212 a different website: 15 from Foursquare, 7 only from OSM. About half look
right, and some are wrong (a gift-card page, a parent company).

### Decision

1. **Match catalog venues too.** Run the §2 strong rule (name ≥ 0.85; an
   address match, inside the OSM area, or ≤ 75 m; chains ≤ 40 m) between current
   catalog Establishments and the staged Foursquare and OSM records. Persist a
   strong match's record in its §1 namespace and assign it to the
   Establishment (`actor_class="rule"`, Evidence on the observation), like
   `assign_to_existing`. A venue with two strong candidates from one source
   gets neither.
2. **Website candidates in order.** For each venue, `resolve_urls` tries
   registry → Overture → Foursquare → OSM. It moves to the next only when the
   current one is absent or failed terminally:
   - `dns_unresolved` (or the old `non_public_host` label for a name with no DNS);
   - `redirect_refused` to another site;
   - `social_link`;
   - HTTP 404 on the homepage;
   - `robots_unavailable`. The whole site is already skipped, and a different
     host has its own robots.txt.

   It does not move on for 403, 429, 5xx, network errors or
   `robots_disallowed` (the site's state or wish, not a wrong link), or for
   `no_menu_found` (the same site, see question 2). In Pflugerville these
   triggers reach 17 of the 22 candidates: 3 with no website, 4 dead domains,
   2 refused redirects, 1 social link and 7 with robots unavailable.
3. **Same checks as any website.** A source website is a candidate only. It
   goes through the same crawl, page verifier (classifier-v2 AND v3) and place
   check (place-v3) as an Overture one. Nothing is published that didn't
   verify. Variants that differ only in `utm_*`/`y_source` parameters, scheme
   or `www.` are the same website and are not tried again.
4. **Provenance.** The `website-resolution` payload's existing `origin` field
   takes `foursquare` or `openstreetmap`, `derived_from` points at that
   observation, and the decision method is `website-foursquare` /
   `website-openstreetmap`. No schema change.
5. **Schedule.** Runs whenever `resolve_urls` runs. Making that monthly is a
   separate ADR-0030 question (audit lever L1).

### Stop-and-ask (owner)

1. **OSM websites (ODbL).** The base Q1 recommendation is that OSM is evidence
   only, never the source of a published value. Using an OSM website as a crawl
   seed publishes only the verified page found on the restaurant's own site,
   never the OSM value. *Recommendation:* allow OSM as a crawl seed, ranked
   after Foursquare, and never store or serve the OSM URL itself in the API.
   The alternative is Foursquare only, which drops 7 of the 22 Pflugerville
   candidates.
2. **Fallback triggers.** Is the list in decision 2 right? Adding
   `no_menu_found` would try the other 5 Pflugerville candidates (mostly a
   branch page for a brand root: Jack in the Box, Domino's, Baskin-Robbins,
   Wingstop; plus El Rincon), at the cost of a second crawl per venue. Phoenix
   Grille's `robots_disallowed` stays excluded. *Recommendation:* add it only when the source URL is a branch path on
   the same host.
3. **Scope.** Build for the whole catalog, with Pflugerville as the first
   measured slice. *Recommendation:* yes. Rules stay universal, and
   Pflugerville is only how the result is reported.

### Owner decision (2026-12-03)

- Q1: OSM websites are crawl seeds only, ranked after Foursquare. The OSM URL
  itself is never stored as a served value or returned by the API.
- Q2: decision 2's triggers, plus `no_menu_found` when the source URL is a
  branch path on the same host as the failed Overture website.
- Q3: built catalog-wide. Pflugerville is the first measured slice.
- Run size: a re-resolution of fewer than 200 websites may run directly on the
  Pi or the laptop. Pi database writes keep the runbook rules (fresh dump,
  loop stopped, code merged to main and deployed).

### Build (P8-42)

- `python -m apps.discovery.leads match-catalog` reads the target database's
  current Establishments (READ ONLY) and the staged `fsq.parquet`/`osm.parquet`,
  checks the staged row counts against `manifest.json`, and writes a CSV of every
  strong pair with a decision: `assign`, `ambiguous_venue` (two open strong
  records from one source), `ambiguous_record` (one record strong for two venues;
  a record resolves to one Subject only) or `closed_record` (Foursquare
  `date_closed` or a closed/doesn't-exist flag, OSM `disused:`/`was:`; a closed
  record's website is no seed). It writes nothing to the database.
- `python -m apps.discovery.leads assign-catalog` persists each `assign` row's
  record in its §1 namespace and assigns it to the Establishment
  (`apps.discovery.leads.ingest.persist_and_assign`: `actor_class="rule"`,
  method `leads-catalog-strong-match`, Evidence on the observation). The same
  function is meant for the APH `assign_to_existing` step. A record already
  resolved, or one in `needs_review`, is left alone. The namespaces are created
  on first persist; no migration.
- Observation endpoints follow ADR-0011's release-prefix convention:
  `s3://fsq-os-places-us-east-1/release/dt=<date>/places/parquet/` and the
  Geofabrik dated extract URL. `observed_at` is the snapshot date (the Foursquare
  `dt=` date, the extract's `YYMMDD`).
- `resolve_urls` tries registry or Overture, then Foursquare, then OSM
  (`url_pipeline._resolve_venue`). A website whose last verdict already moves on
  is not crawled again while cooling down (20 days), a dead domain never is, and
  neither is one when a later website holds the venue's verified menu; otherwise
  it is retried first. An old `non_public_host` capture is past its cooldown, so
  it is re-crawled and a name with no DNS is then recorded as `dns_unresolved`.
  `redirect_refused` cannot tell a cross-site redirect from a malformed one; both
  move on. The website record names the last website tried, so a fall-through
  appends a website Version. `--venues FILE` limits a run to listed venues.
- The registry applies to the Overture website's host only, as before; a
  Foursquare/OSM website gets no registry entry.
- No API change: the API has no website field, and a test checks that no
  response schema or API/Gold read path carries one.

### Measured yield (Pflugerville, 2026-12-03)

22 candidates for 212 stuck venues, ~11 plausible, 17 reached by decision 2's
triggers. This is modest. The audit's
larger levers are a monthly `resolve_urls`, homepage and `/menu` verification,
off-site menu hosts, and rendering. This amendment is the part that uses the
new sources.

## References

- Tooling: `apps/discovery/leads/` (`stage`, `review`, `match`, `text`, `bronze`); tests `test/test_discovery_leads.py`
- Run outputs: `var/discovery-leads/20261202/` (`review.csv`, `candidates.csv`, `cohort.csv`, `decisions.csv`, `promotion_plan.csv`, `bronze/`, `staged/manifest.json`, `summary.json`)
- [ADR-0004](./0004-modular-monolith-identity-and-lifecycle.md), [ADR-0009](./0009-venue-discovery-source-dedupe-and-schedule.md), [ADR-0010](./0010-website-and-menu-url-resolution.md), [ADR-0011](./0011-provenance-endpoints-vs-identity-match-keys.md), [ADR-0012](./0012-venue-lifecycle.md)
- Dataset metadata: data.austintexas.gov `ecmv-9xxi`; data.texas.gov `8f4g-cpk9`
