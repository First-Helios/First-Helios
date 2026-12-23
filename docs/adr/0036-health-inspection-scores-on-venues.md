# ADR-0036: Health inspection scores on venues (Austin Public Health)

**Status:** Accepted 2026-12-12 under the owner's delegation (owner may overturn
before merge). The owner asked for one high-value site improvement and proposed
inspection scores; open questions below were answered by the agent as
recommended and are marked so.
[Amendment 1](#amendment-1-2026-12-23-accepted-a-hosts-score-is-not-its-tenants)
(a host's score is not its tenant's) is accepted 2026-12-23 and built in its own PR.
**Date:** 2026-12-12
**Extends:** ADR-0032 (APH namespace §1, strong match rule §2, Amendment 1's
catalog matching), ADR-0006 (Gold projections), ADR-0008 (read API),
ADR-0019 (public site).

## Context

The site shows each venue's menu and prices. Visitors choosing a restaurant
also care whether it is clean, and Austin publishes that: the Austin Public
Health (APH) "Food Establishment Inspection Scores" dataset (data.austintexas.gov
`ecmv-9xxi`). Its metadata says:

- **Licence:** Public Domain. **Attribution:** "City of Austin, Texas -
  data.austintexas.gov". Department: Austin Public Health, Environmental Health
  Services. Updated every two weeks.
- **Coverage:** inspections from the last 3 years, done under the Texas Food
  Establishment Rules and City of Austin codes. APH inspects the City of Austin
  and its contracted areas: the name prefixes `PF`, `MN`, `LW`, `BC`, `WL`, `SV`,
  `RW` mark Pflugerville, Manor, Lakeway, Bee Cave and other jurisdictions
  (ADR-0032). Round Rock, Georgetown, Cedar Park and Leander are inspected by
  Williamson County, not APH.
- **Score:** 0 to 100 per inspection. Points are deducted from 100 for the
  violations found on that day. The file's own `InspectionScoreCategory` groups
  scores as `90+`, `70-89` and `Under 70`.

The 2026-12-02 file is already in `var/Data/` (20,075 inspections, 6,443
facilities, 2023-12-02 .. 2026-11-10). 19,975 are `Routine Inspection`, 100 are
`Follow-Up Inspection`; 43 rows have no score. ADR-0032 accepted the
`aph-food-inspection` Bronze namespace and the strong match rule, but APH
records reach Identity only through the lead promotion step, which is unbuilt
and covers only the 1,260 facilities *absent* from the catalog. Nothing links
an APH record to an existing catalog venue, and no table or API field carries
a score.

### Measured match (offline, 2026-12-12)

ADR-0032 §2's strong rule and Amendment 1's decisions, run by the new
`match_catalog` path below between the 13,137 current Establishments staged in
`var/discovery-leads/20261202/staged/catalog.parquet` (the
`helios_overture_20261118` catalog) and the 6,443 APH facilities (each by its
latest row):

| Decision | Pairs |
|---|---|
| `assign` (one open strong APH record for the venue, strong for no other venue) | 2,289 |
| `ambiguous_record` (one facility strong for 2+ venues) | 197 |
| `closed_record` (APH marks the facility out of business, `OOB`) | 145 |
| `ambiguous_venue` (2+ open strong facilities for one venue) | 97 |

2,289 venues would show a score: 2,170 by address, 93 within 75 m, 26 chains
within 40 m. By town: Austin 1,918 of 7,666 (25%), Pflugerville 130/326,
Lakeway 40/107, Bee Cave 37/97, Manor 23/124; Round Rock, Georgetown, Leander,
Buda, Hutto, Taylor 0, as expected. Random samples of 40 `assign` pairs, and
35 of the 111 with a name score below 0.92, all read as the same business
("Kochu Korean Eatery" / "Kochu", 8820 Burnet Rd #502 / Ste 502; "Taqueria De
Diez" / "Taqueria 10/10", same number and street). Most unmatched Austin
venues have no similarly named APH facility at all: their only nearby
facility has another name (`colocated`). The 0.6–0.85 `possible` pairs are not
used. The live databases have moved on since 2026-11-18, so the owner's run
will give other counts.

Two details made the numbers above. APH writes the town after the street with
no comma ("5207 Brodie Ln Ste 300 Sunset Valley, TX"); the record is the
candidate side of `score_pair`, which counts the candidate's street words found
in the venue's street, so the town is cut first (any town that appears in a
catalog address). And APH marks closures inconsistently: `OOB - `, but also
`OOB-`, `OOB ` and a trailing `- OOB` (26 facilities); all count as closed.

## Decision

1. **Assign APH records to catalog venues.** New commands
   `python -m apps.discovery.leads match-inspections` and `assign-inspections`
   do for APH facilities what Amendment 1's `match-catalog`/`assign-catalog` do
   for Foursquare and OSM, with the same strong rule, the same four decisions
   and the same `persist_and_assign` write (`actor_class="rule"`, method
   `leads-catalog-strong-match`, Evidence on the observation). A facility
   marked `OOB` (any of the forms above) is `closed_record`. The APH street
   line loses its town first (above). `match-inspections` reads the catalog
   READ ONLY and writes a CSV; only `assign-inspections` writes, and only
   `assign` rows. A reviewer may delete rows from the CSV before assigning.
   - The observation is ADR-0032 §1's: namespace `aph-food-inspection`, kind
     `facility_inspection`, key Facility ID, payload `{facility_id, latest,
     inspections}` with every CSV row of the facility (oldest first), locator
     `$['latest']['Restaurant Name','Address','lat','lng']`. The leads staging
     builds the payload with the same function, so the hash agrees.
   - `observed_at` is the export date in the file name
     (`Food_Establishment_Inspection_Scores_YYYYMMDD.csv`); `source_url` is the
     dataset page `https://data.austintexas.gov/d/ecmv-9xxi`. A later export
     with new inspections appends a Version to the same record.
2. **Gold `gold.venue_inspection`.** One row per scored inspection of the APH
   facility a current venue links to: `venue_id`, `inspection_id` (APH
   InspectionID), `facility_id`, `inspected_on` (date), `score` (0–100),
   `inspection_kind` (`routine` | `follow_up` | `other`),
   `source_record_version_id`, `observed_at` (the export date), `refreshed_at`.
   Primary key `(venue_id, inspection_id)`; FKs to `identity.establishment` and
   `bronze.source_record_version`, `RESTRICT`. It is a full rebuild in
   `python -m apps.gold.refresh`, next to the venue categories (ADR-0028), over
   `current_venue_record_links` and each record's latest version. Rows without
   a whole-number score in 0–100 or a valid date are left out. If a venue links
   to two APH records (a later lead promotion could do that), the one whose
   latest scored inspection is newest wins, then the lower record id.
3. **API.** `VenueResponse` (list and detail) gains `inspection`, null when the
   venue has no row: `score`, `inspected_on`, `kind` of the latest scored
   inspection (by date, then InspectionID); `history`, every scored inspection
   newest first, the latest included; `as_of` (the export date); and fixed
   `source` / `source_url` naming the dataset. Additive and optional, so not a
   breaking change (ADR-0008).
4. **Site (frontend).** The venue page shows "Health inspection: 92 out of 100"
   with the date and kind, the earlier scores in a collapsed list, and one line
   of attribution: Austin Public Health, City of Austin open data
   (data.austintexas.gov, public domain), data as of the export date, matched by
   name and address. The About page explains the score, the bands the dataset
   uses, the 3-year window, APH's jurisdiction and the matching.
5. **Schedule.** With ADR-0032 §4's monthly run: download the CSV, then
   `match-inspections`, `assign-inspections`, `python -m apps.gold.refresh`.

### Open questions, answered under the owner's delegation

All "Accepted under the owner's delegation (owner may overturn before merge)".

1. **Where is it shown?** *Recommended and taken:* the venue page and About
   only. The list API carries the field (one batch query per page), but list
   cards stay as they are.
2. **Colour bands?** *Recommended and taken:* no red/yellow/green. The number,
   date and kind in plain text; the About page quotes the dataset's own bands.
   A colour reads as a verdict the site does not make.
3. **Venues with no matched record?** *Recommended and taken:* a muted "No
   Austin Public Health inspection record is matched to this venue" line that
   links to the About section, which says this is not a negative result (the
   venue may be outside APH's area, or the names differ). Never a blank score,
   never a zero.
4. **History?** *Recommended and taken:* every scored inspection in the file's
   3-year window, collapsed under the latest.
5. **Old inspections?** *Recommended and taken:* always shown, always dated. No
   hiding by age; the date is the signal.
6. **Venues with two strong facilities, facilities strong for two venues?**
   *Recommended and taken:* none assigned, as Amendment 1 decided for
   Foursquare and OSM. A wrong venue's score is worse than no score.
7. **Loosen the name bar (0.6–0.85 `possible` pairs) to reach more venues?**
   *Recommended and taken:* no. Coverage can grow later through ADR-0032's
   reviewed lead path.
8. **Sort or filter venues by score?** *Recommended and taken:* no, not in
   this unit.
9. **Williamson County (WCCHD) inspections** (`var/Data/WCCHD_Public_Inspections.csv`:
   demerits and a percentage, different rules)? *Recommended and taken:* out of
   scope. It needs its own licence check and its own meaning of a score.

## Alternatives considered

| Option | Pros | Cons |
|---|---|---|
| **Bronze record + Gold table + API field (chosen)** | Follows ADR-0028's pattern; provenance per score; the API reads Gold only | One migration and one ORM model |
| API reads the latest Bronze payload per request | No migration | The API would parse source JSON on every request; ADR-0004 keeps payloads out of query serving |
| Browser fetches the City's Socrata API directly | No backend change | A third-party request (ADR-0019 Q1: none but map tiles), matching in the browser, no provenance |
| One Gold row per venue (latest only) | Smaller table | The history is the context a single score lacks; the source already holds it |
| Lower the name bar for more coverage | Maybe +300 venues | Wrong scores on wrong venues; the owner rule is quality first |

## Consequences

- About 2,300 venues (on the 2026-11-18 catalog) get a dated score with its
  source. Most catalog venues still have none, and the page says so neutrally.
- A score is only as fresh as the last export the owner runs; `as_of` says how
  old the data is.
- One more Gold table rebuilt on every Gold refresh (≈7,000 rows, cheap).
- `ambiguous_*` and `closed_record` rows are visible in the CSV for a reviewer;
  nothing assigns them.
- This touches a migration and an ORM model (expensive-to-reverse paths in
  CLAUDE.md); it is built in a draft PR and nothing is applied to a live
  database.

## References

- Dataset: https://data.austintexas.gov/d/ecmv-9xxi (metadata: Public Domain,
  attribution "City of Austin, Texas - data.austintexas.gov")
- [ADR-0032](./0032-inspection-leads-and-secondary-discovery-sources.md) §1, §2,
  Amendment 1; [ADR-0028](./0028-venue-category-browsing.md) (the Gold/API
  pattern followed here)
- Code: `apps/discovery/leads/catalog.py` (`run_match_inspections`,
  `assign_inspections`), `packages/helios_core/gold/inspections.py`,
  `apps/api/routes/venues.py`

## Amendment 1 (2026-12-23, Accepted): a host's score is not its tenant's

**Status:** Accepted 2026-12-23. The owner accepted both rules, for inspections only. Built in its own PR.

### Context

Nothing is assigned yet. A read-only match of the 2026-12-02 file against the
current `helios_work` (12,594 venues) gives 2,277 `assign` pairs. Five are wrong:

| Venue | Facility | Why it scored 0.85 or more |
|---|---|---|
| 8064 Cafe at the Four Seasons Hotel Austin | Four Seasons Hotel Austin | the facility is the host |
| 8748 Pool Bar at East Austin Hotel | East Austin Hotel | the facility is the host |
| 25647 Pflugerville in HEB Parking Lot | PF - HEB Pflugerville 3 Corp 804 - Grocery | the facility is the host |
| 20541 Indian Delights Austin (Cloud Kitchen) | Cloud Kitchen | the facility is the host |
| 2445 El Pollo Regio | El Pollo Rico #13 | spelling: 0.87 on characters, though the word that tells them apart differs |

`name_similarity` gives 0.86 or 0.92 when one name's words are all in the other's.
It does not ask *which* words are left over, so a venue "X at Y" matches the
facility Y. The fifth pair has another cause: the character ratio.

### Decision

A pair that ADR-0032 §2 calls strong is **not strong for inspections** when either
rule below holds. Such a pair takes no part in the four decisions.

1. **Host only.** The other name shares no word with the tenant part of the name.
   - In either name, the tenant part is the text before a separate "at", "in",
     "inside" or "@".
   - In a venue name, it is also the text outside brackets. A facility name's
     brackets often hold the tenant ("Omni Barton Creek Resort & Spa (Nopales)"),
     so this half applies to venue names only.
   - Articles and catalog town names do not count as shared words ("Pflugerville"
     in 25647).
2. **Another word.** Each name has a word the other lacks, and those words are not
   spellings of each other (character ratio under 0.7).
   - Generic words, numbers and words under three letters are left out. The rule
     needs a word on each side that does not name a kind of business.
   - "Regio"/"Rico" is 0.67. The closest correct pair kept is "BobaBee"/"Boba Tea"
     at 0.71, so the bar is tight and rests on this one wrong example.

There are no per-venue exceptions. **Scope: `match-inspections` only.**
`score_pair`, `match-catalog` and the leads review do not change.

### Measured (prototype, read-only)

| `assign` pairs | Before | Lost | Gained | After |
|---|---:|---:|---:|---:|
| 2026-12-02 file, `helios_work` | 2,277 | 5 | 4 | 2,276 |
| 2026-12-15 City update, 2026-11-18 catalog | 2,285 | 5 | 4 | 2,284 |

- **Lost:** the same five pairs above in both runs. All were read. **No correct
  `assign` pair is lost.**
- **Gained:** all four are right. "La Condesa" no longer competes with "Malverde at
  La Condesa". Three Schlotzsky's no longer share their facility with a "Cinnabon at
  Schlotzsky's" venue.
- **Kept:** "Fairmont Austin - Good Things", "Omni Barton Creek Resort & Spa
  (Nopales)" and "ABIA - East Side Pies".
- 8 more pairs that were not `assign` also stop being strong: seven for "Cinnabon at
  Schlotzsky's" venues, and "Malverde at La Condesa".

**Why not for websites too?** On the staged Foursquare and OSM records (9,575
`assign` pairs), rule 1 mostly drops real errors, such as event listings "at" a
venue. Rule 2 mostly drops correct pairs there: "Captain Quackenbush's" / "Captain
Quack's", "BarChi" / "Bar Chi", "Donn's Barbeque" / "Donn's Bar-B-Que". A website is
checked again after the match (crawl, page verifier, place check). A score is not, so
it needs the stricter rule.

### Not covered

No general rule separates these four from correct pairs, so they stay `assign`:

- 18087 Oasis Texas / Oasis Texas Brewing Co. APH also lists "Oasis Cantina" at the
  same address, so this is the least certain.
- 25662 Walmart Bakery / Walmart #5479. The score would be the whole store's.
- 34044 Foxtail / Mama Bettys Tex Mex Y Foxtail. The facility names both.
- 5238 Chicken Fried Austin / Fried. Same address, 18 m apart.

### Stop-and-ask (owner)

1. **Accept both rules?** *Recommendation:* yes.
2. **Inspections only?** *Recommendation:* yes. Rule 1 for websites can be proposed
   on its own later.
3. **Leave the four uncertain pairs as `assign`?** *Recommendation:* yes. The
   alternative is a manual exception, which the owner has ruled out.
