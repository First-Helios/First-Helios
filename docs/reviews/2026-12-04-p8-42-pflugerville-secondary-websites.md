# P8-42: secondary websites on the Pi, Pflugerville slice (2026-12-04)

**What this is.** The Pi run of [ADR-0032 Amendment 1](../adr/0032-inspection-leads-and-secondary-discovery-sources.md#amendment-1-2026-12-03-accepted-secondary-websites-for-catalog-venues)
(built in #236), before the 2026-12-10 monthly run. It follows the
[Pflugerville link audit](./2026-12-03-pflugerville-link-audit.md).

**Short answer so far.** 7,662 Foursquare/OSM records are now assigned to catalog venues on the
Pi master. On the 47 Pflugerville venues with a different FSQ/OSM website:
- 20 fell through to it, and one gained menu URLs: Arby's, via its OSM website.
- 16 had no fall-through trigger (mostly `http_403`, which by design never moves on).
- 12 already hold menu URLs from their own website.

The menu pages are fetched and extracted by the 12-10 run, so the funnel result (baseline
**31/267**) is pending; see §6.

## 1. Deploy (2026-12-04 03:55 UTC)

main **467e25c** (#236 + #237) replaced release 94198a5 on the Pi, following the
[runbook](../../infra/pipeline-host/README.md) deploy-plan step 2:
- Only the code and the `worker` image changed. The API image and container were not touched,
  because #236 doesn't change `apps/api`.
- No D1/restic/watch/D5 units were installed and `web` was not started.
- The rollback dirs `~/helios-backups/p841-jsonld-94198a5` and
  `~/helios-backups/deploy-467e25c` (previous code tarball, image ids, MASTER) are both kept.

| Check | Result |
|---|---|
| Deployed tree vs `git archive 467e25c` | identical |
| DEPLOYED_COMMIT / MASTER | 467e25c / `host=pi commit=467e25c…`, `dump_sha256` carried over (c08a75ee…) |
| #232 smoke (`p841-live-smoke.py` in the new worker) | `jsonld-v2;validator-v14;segment-v2`, the three exact spans (Egg Rolls Small/Large, Crab Rangoon) |
| `readyz` | `{"status":"ok"}` |
| Loop / monthly timer | inactive / enabled, next 2026-12-10 18:00 UTC; no STOP, no AWAITING_SWAP |
| main CI on 467e25c | all six checks green |

main has since gained #234 (a `web_client` fix from P8-43). It isn't deployed. The 12-10 run
uses 467e25c unless the owner redeploys first.

## 2. Inputs and the pre-write dump

| Item | sha256 / size |
|---|---|
| `var/discovery-leads/20261202/staged/fsq.parquet` | 3d291469… (same on laptop and Pi) |
| `…/osm.parquet` | 5a595f55… |
| `…/manifest.json` | 2cfedd48… (row counts checked by `match-catalog`) |
| `~/helios-backups/deploy-467e25c/helios_work-pre-p842.dump` | 781b61d4…, 152 MB (taken before any P8-42 write) |

## 3. Match and assign (catalog-wide)

`match-catalog` (read-only, 3 min 39 s) gave **exactly** the laptop dry run's output: the CSV
is byte-for-byte identical, venue ids included. 9,996 venues produced 10,360 strong pairs:

| | FSQ | OSM |
|---|---|---|
| `assign` | 5,214 | 2,453 |
| `ambiguous_venue` | 628 | 42 |
| `ambiguous_record` | 251 | 119 |
| `closed_record` | 1,647 | 6 |

**CSV review.**
- No record went to two venues, and no venue got two records from one source.
- Every name score is ≥ 0.86.
- 36 address-rule pairs are more than 1 km apart. 34 of them share the name and street
  address, so they are the same venue with an off FSQ geocode.
- Eight pairs have opposite street directions but are 2–14 m apart: frontage-road naming,
  same venue. They are kept.

Five rows were set to `review_rejected` in a reviewed copy of the CSV
(`p842/catalog_matches_reviewed.csv`, sha256 813e3e59…). The original is untouched. This is an
**agent decision**:

| Venue | Record | Why |
|---|---|---|
| 1854 "Ben White" (a Dutch Bros) | fsq Bus Stop 733 - Manchaca & Ben White | a bus stop; name containment, 68 m |
| 8061 "Chavez" | fsq Cesar Chavez And Congress Southbound Bus Stop | a bus stop; name containment, 55 m |
| 27492 Denny's, 2700 **N** IH-35 | fsq "Dennys - ATM", 2700 **S** Interstate 35 | an ATM, opposite direction, 6.3 km |
| 27390 Y'all's Cafe, 2000 **N** I-35 | osm node/9140388132, 2000 **South** Interstate 35 | opposite direction, 4.4 km |
| 29055 John Beere BBQ, 525 **W** TX-29 | fsq 545fb8c9…, 525 **E** State Highway 29 | opposite direction, 780 m |

None is in Pflugerville, and FSQ/OSM records never reach Gold or the API. A rule fix is a
follow-up for the owner (§7): reject an address match whose street direction differs when the
pair is more than 75 m apart, and reject name containment when the record's name is mostly
other words.

`assign-catalog` (4 min 21 s) assigned all **7,662** reviewed rows, with no skips. In the database:
- FSQ: 5,210 records `resolved` to 5,210 distinct venues.
- OSM: 2,452 records `resolved` to 2,452 distinct venues.
- Each record has one `open` event (`deterministic-admission`) and one `assign` event
  (`leads-catalog-strong-match`, method version 1, actor `rule`).

## 4. Resolver run on Pflugerville (2026-12-04 04:09 UTC, 9 min 44 s)

The run list has **47 venues**: Pflugerville venues with an `assign` FSQ/OSM website whose
identity differs from the resolver's current one, or that have no website (owner: "candidates
only"). Same-host page variants are included, so the list is larger than the audit's 22
different-host-or-none.

```
python -m apps.menu_pipeline.with_db helios_work -m apps.discovery.resolve_urls \
  --config config/sources.yaml --venues var/discovery-leads/20261202/p842/pflugerville_venues.txt
```

No `--render` (headed rendering stays off on the Pi) and no `--follow-menu-hubs`, as in earlier
Pi runs.

Report counters:
- `venues=47`, `website_fallbacks=20`, `websites_updated=20`
- `menu_urls_found=6`, `menu_urls_reused=10`, `menu_urls_absent=51`
- `menu_urls_wrong_place=4`, `platform_ambiguous=3`, `menu_pdf_only=1`, `needs_review=4`

| Outcome | Venues | Notes |
|---|---|---|
| Fell through, new menu URLs | **1** | Arby's: Overture and FSQ `locations.arbys.com` are dead (`dns_unresolved`). The OSM `arbys.com/locations/…/store-8675/` yields 5 cheesesteak product pages (§7). |
| Fell through, no verified menu | 18 | FSQ/OSM websites were crawled and failed (no_menu_found, 403, DNS, robots, PDF-only, wrong place) |
| No trigger, nothing new | 16 | Primary failed with `http_403` (Austin's Pizza, DQ, 2× McDonald's, Panda, El Taquito), `robots_disallowed`, or plain `no_menu_found` on a non-branch secondary. None of these move on by design. |
| Already holds menu URLs from its own website | 12 | Reused inside the cooldown. Chicken Salad Chick also gained `/catering/` from its own website. |

**Fall-through triggers seen:**
- `robots_unavailable`: 6 primaries.
- `redirect_refused`: 3.
- `dns_unresolved`: 2.
- `social_link`: 1 (Zaxby's Facebook page).
- No website at all: 2 (A Touch by Tonya; Cell Repair Solution, which is not a food venue).
- `no_menu_found` with a same-host branch path: Walmart, IHOP, Raising Cane's, Papa Johns, Domino's.
  Domino's fell through from `/en/` to the same page with `?redirect=homepage`. That follows
  the rule as written but is a wasted crawl.

`place-v3` rejected Cheesy Bites' FSQ `thecheesybite.com/menu` as `wrong_place`: the page
verified as a menu, but for another restaurant.

**Owner question 2 (byte-identical OSM menu URL): none.** No verified menu URL equals its OSM
seed.

Per-venue table:
[`2026-12-04-p8-42-pflugerville-secondary-websites.csv`](./2026-12-04-p8-42-pflugerville-secondary-websites.csv)
(47 rows: Overture website, FSQ/OSM websites, this run's outcome per website, website Versions
written, new menu URLs, class).

## 5. Due for the 12-10 fetch phase

I evaluated `page_bronze.page_targets` read-only at 2026-12-10 18:00 UTC for the 47 venues'
saved menu URLs. 19 targets came back; **11 are due**, including **all 6 new URLs**:
- Arby's 5 product pages. Two were never fetched. Three are shared with three other Arby's
  venues and are due because this venue's record was saved after the last fetch.
- Chicken Salad Chick `/catering/`.

The 8 that aren't due were fetched on 2026-11-21…23. They fall due during the run as their
20-day window passes, as for every other venue.

## 6. After the 12-10 run (pending)

- [ ] Funnel after: re-run the read-only funnel count below on `helios_work` once the run's
  Gold refresh is done, and compare with the baseline.

  ```sql
  -- current Pflugerville Establishments; priced Gold rows on the Establishment or its Organization
  with pf as (select e.subject_id, e.organization_subject_id from identity.establishment e
    join identity.place p on p.subject_id = e.place_subject_id
    join identity.subject_currentness c on c.subject_id = e.subject_id and c.is_current
    where p.address ilike '%pflugerville%')
  select count(*), count(*) filter (where exists (select 1 from gold.current_menu g
    where g.price_state = 'priced' and g.subject_id in (pf.subject_id, pf.organization_subject_id)))
  from pf;
  ```

  The baseline re-measured on 2026-12-04 (after the assign, before the 12-10 run) is
  **267 venues, 31 priced**, unchanged from the audit.
- [ ] Per-venue: did Arby's and Chicken Salad Chick reach Gold?
- [ ] Post the swap decision for the owner. **Don't swap.**

## 7. Owner questions and follow-ups

1. **The five review rejections** (§3) are agent decisions. Should the strong rule be tightened
   in code (direction check above 75 m, name containment) so the next `match-catalog` needs no
   manual review? That would be an ADR-0032 Amendment 1 follow-up.
2. **Arby's product pages.** The verifier (classifier-v2 AND v3) accepted single-product
   cheesesteak pages as menu pages. They are shared chain pages that three other Arby's venues
   already hold, so this is existing verifier behaviour, not something the fall-through caused.
   Extraction on 12-10 will show whether they carry prices.
3. **`http_403` primaries.** Six of the 16 no-trigger venues have a FSQ/OSM store-locator page
   that was never tried, because 403 never moves on (Amendment 1 decision 2). This run doesn't
   change that decision. It is the largest remaining lever in this slice.
4. **Website records now name FSQ/OSM websites** for the 20 fall-through venues: the record
   names the last website tried (#236 behaviour note), and some are poor (a giftrocket gift-card
   page, a cell-repair shop that Overture lists as a venue). No API route returns a website.
   Next month's order is still registry → Overture → FSQ → OSM, so the Overture website is
   retried first after its cooldown.
