# Pflugerville link audit: why most venues have no menu (2026-12-03)

**Question (owner, 2026-12-03).** Pflugerville is the first test set for the new
discovery sources (ADR-0032). We have lots of locations but few menus: why, and
are we missing the right links?

**Short answer.** Locations are not the problem. Links are. Of the 267 current
Pflugerville venues on the Pi master, **31 (12 %) reach firsthelios.com with a
priced menu**. 212 never get a menu URL, and 23 have menu pages that never
reach Gold. The new sources add almost no new Pflugerville restaurants. They
give a better website for about 22 venues, of which roughly half look right.
The bigger losses are in our own pipeline: no scheduled retry of URL discovery,
menus on homepages and off-site menu hosts that the crawler rejects, JS-only
sites with rendering off, and pages whose prices don't extract.

Everything here is read-only: Pi `helios_work` and `helios` (identical counts,
DEPLOYED_COMMIT fab16aa, MASTER pi/fab16aa), the ADR-0032 staged files of
2026-12-02, one homepage GET per site for 33 sites, and DNS lookups. No
database was written. The per-venue table is
[`2026-12-03-pflugerville-link-audit.csv`](./2026-12-03-pflugerville-link-audit.csv)
(267 rows).

## Scope

"Pflugerville venue" = a current Establishment whose Place address contains
"Pflugerville". This includes the Wells Branch strip, which uses Pflugerville
postal addresses. The Pi catalog is seeded from Overture 2026-08-19. Website
resolution last ran 2026-10-01, and menu-URL discovery and page fetches last ran
2026-11-23 (P8-23).

## 1. APH covers Pflugerville; the catalog already has most of it

APH inspects Pflugerville under contract (facility names start `PF -`). In the
2026-12-02 inspection file:

| APH Pflugerville facilities | Count |
|---|---|
| In the file (3 years) | 248 |
| Inspected in the last 12 months | 219 |
| Address already in the catalog | 151 |
| Leads (address not in the catalog) | 68 `PF -` + 19 more with a Pflugerville address = 87 |

The 87 leads, by proposed disposition (ADR-0032 rules): 42 not public (schools,
care homes, canteens), 19 public but no menu (fuel, convenience, grocery), 9
inspection-only, 6 food-secondary, 5 store departments, 4 single-source new
venues, 1 shared site, 1 out of business. **None clears the two-source bar.**
The plausible new restaurants are 2–4 (Nearby Coffee, Spare Time,
JD's Market Bakery-Kitchen). New locations are not where the gap is.

## 2. The funnel for the 267 venues we already have

| Stage | Venues | Share |
|---|---|---|
| No website anywhere (Overture) | 44 | 16 % |
| Website, but no menu URL ever found | 168 | 63 % |
| Menu URL, no page (Torchy's PDF on a CDN) | 1 | 0 % |
| Menu pages published, but not in Gold | 23 | 9 % |
| **On the site with a priced menu** | **31** | **12 %** |

60 of the 168 venues with a website but no menu URL are chains, and 108 are
independents. The 31 on the site are 29 independents and 2 chains.

### 2a. Website but no menu URL (168): the last discovery outcome

| Last capture outcome | Independent | Chain | Total | What it means |
|---|---|---|---|---|
| `failed/no_menu_found` | 33 | 31 | 64 | Site fetched, no page verified as a menu |
| `skipped/non_public_host` | 37 | 2 | 39 | 35 still have no DNS today: dead domain. The label predates ADR-0027's `dns_unresolved` |
| `skipped/robots_unavailable` | 13 | 8 | 21 | robots.txt timed out, or redirected to another host or site |
| `failed/http_403` | 9 | 11 | 20 | Bot-blocked |
| `skipped/redirect_refused` | 6 | 2 | 8 | Site moved to another domain (e.g. `casagarcias.net` → `.com`) |
| `failed/http_404`, `robots_disallowed`, `social_link`, other | 10 | 6 | 16 | |

**Nothing retries these on a schedule.** The monthly loop
(`apps.menu_pipeline.batch_loop`, ADR-0030 Amendment 1) fetches and extracts known
menu URLs only. `resolve_urls` is not part of it. These attempts date from
2026-09-30 to 2026-11-23, and once the 20-day failure cooldown passes, no
scheduled job retries them.

**Probe of the 33 independent `no_menu_found` homepages** (one GET each,
2026-12-03):

| Why no menu was found | Venues | Examples |
|---|---|---|
| The menu is on the homepage, with prices | 3 | JJ's Wok (292 prices), Oriental Kitchen (154; both on kwickmenu.com), Anthony's (48) |
| A `/menu` link exists but didn't verify | 5 | China Dragon, Michi Ramen, Habibi Bros (Google Sites), Spicy Boys, Las Cazuelas (`#menu` one-pager) |
| The menu is on another host | 4 | El Rincon → leonpos.com, Los Magueyes → themenustar8.com, Rollie Rolls → Square/Uber Eats, Cafe Lumea → GoDaddy ordering |
| JS-only page (≤ 12 words without rendering), incl. Wix and Square Online | 12 | Fusion Seafood, True Texas BBQ, Red Rooster's, Taco House, Ice Cream Pedalers |
| No menu content, or not a restaurant site | 9 | Walmart, Illusion Productions, a Shopify store, an age gate, an image of drink specials |

So at least 12 of the 33 independent "no menu found" sites have a menu that is
reachable in principle. The verifier and discovery rules miss it today, and
another 12 need rendering, which stays off on the Pi (ADR-0013 §4).

### 2b. Menu pages but not in Gold (23)

All 23 have **zero priced observations** on their published pages, except
Chili's (5 prices, still absent, unexplained here) and two withdrawn as
`wrong_place`:

- **Chains whose sites show no prices (9):** Starbucks ×6 (`/discover/featured-menu`),
  Chick-fil-A, Dutch Bros, Wendy's (via a DoorDash business page).
- **Independents with large menus and no extracted prices:** Russo's (2,286 items),
  Gen Korean BBQ (1,551), Springhill (828), Tumble 22 (339), Pollo Regio (418),
  Prost (82), Sagarmatha Momo (94), Black Rock Coffee (126). Some may truly
  show no prices (all-you-can-eat, a drinks list). Others look like
  extraction losses. Needs a labelled spot check before any fix.
- **`wrong_place`:** Cheesy Bite's page is the Richmond, TX store (correct).
  **Fabaceae African Cuisine's own `/menu` (135 prices) looks like a false positive.**

### 2c. No website (44)

41 have no website in Foursquare or OSM either. Three gain one from Foursquare
(A Touch by Tonya, Grand Pizza Land; the third is a phone-repair shop, i.e. a
non-food catalog row). The November Overture release (not yet on the Pi) adds
websites for 2 (Wingstop, Jack N Jill Donuts), and 13 of the stuck venues are
gone from it.

## 3. What the new sources add to links

Catalog venues were matched to the staged Foursquare and OSM records with the
ADR-0032 §2 strong rule (name ≥ 0.85, and an address match or ≤ 75 m). That gave
174 Foursquare and 69 OSM matches out of 267. For the 212 stuck venues:

| Alternative website | Venues |
|---|---|
| None | 119 |
| Same URL as Overture | 42 |
| Same host, only tracking-parameter or http/https differences | 29 |
| **Different host, or a website where Overture has none** | **22** |

About half of the 22 look right: Casa Garcia's (.com), Patty's Pizza & Wings,
Tropical Curry and Grill, Phoenix Grille, Iron Fish, El Rincon, Grand Pizza
Land, A Touch by Tonya, Zaxby's (OSM, replacing a Facebook link) and Cranky
Granny's (OSM). Some are wrong: a gift-card reseller page and a parent company.
So a source website can only ever be a candidate for the existing verifier and
place check, never a trusted value. 15 of the 22 come from Foursquare and 7 only
from OSM. [ADR-0032 Amendment 1](../adr/0032-inspection-leads-and-secondary-discovery-sources.md#amendment-1-2026-12-03-proposed-secondary-websites-for-catalog-venues)
proposes this.

## 4. Levers, ranked by Pflugerville venues they could move

| # | Lever | Venues in reach | Kind | Gate |
|---|---|---|---|---|
| L1 | Run `resolve_urls` in the monthly run (before fetch), so cooled-down failures are retried | up to 168 retried; realistic gain unknown until run | infra / ADR-0030 amendment | stop-and-ask (infra) |
| L2 | Verify a homepage that is itself a priced menu, and follow `/menu` links that fail today | 3 + 5 = 8 | discovery code | build after review |
| L3 | Secondary websites from Foursquare/OSM (ADR-0032 Am 1) | 22 candidates, ~11 plausible | discovery code | **ADR proposed, stop for review** |
| L4 | Off-site menu hosts linked from the homepage (kwickmenu, leonpos, menustar-type) | 4+ | discovery code / ADR-0011 §7 platform list | owner (which hosts count) |
| L5 | Rendering for JS-only sites on the Pi | 12 | ADR-0013 §4 measurement | owner |
| L6 | Price-less pages: labelled spot check of the 8 independents above | 8 | measurement first | none (read-only) |
| L7 | Check Fabaceae's `wrong_place` withdrawal (place-v3) | 1 | bug check | none |
| L8 | Apply the November Overture refresh to the Pi | 2 new websites, 13 removals | ADR-0009 refresh | owner (Pi write) |

The 35 dead domains and the 41 venues with no website anywhere have no
automated source of links. They are likely closed or offline. Delivery-app
listings were judged unusable on 2026-12-02 (licence and terms).

## 5. Owner case: Russell's Bakery & Genuine Joe Coffeehouse (North Austin)

The owner asked why this coffee shop (2525 W Anderson Ln #270, menu at
`russellsbakeryanderson.square.site/s/order`) has no menu. It is outside
Pflugerville, but it shows a fourth failure mode:

1. **It is in the catalog:** venue 12618, "Genuine Joe Coffeehouse (russell's
   Bakery)", from Overture.
2. **Its website blocks us.** Overture's website is `genuinejoecoffee.com`,
   which is behind Cloudflare and returns 403 to the discovery User-Agent,
   **including for robots.txt**. Captures 2026-10-01, 10-02, and 10-21 twice
   failed with `http_403`, and it still did on 2026-12-03, so the site was
   skipped.
3. **No source has the Square storefront.** It is absent from Overture
   (August and November), OSM and Foursquare. Foursquare has "Russell's Bakery &
   Genuine Joe's Coffee, 2525 W Anderson Ln Ste 270" with no website.
   Amendment 1 would not help here.
4. **The storefront needs rendering.** `/s/order` returns 8 words and no prices
   without JavaScript. A bare `*.square.site` root is skipped as
   `platform_root`.
5. **The sister site is no help either.** `russellsbakery.com` (the Hancock Dr bakery, a
   separate venue) links a *different* Square store
   (`russells-bakery-cake-pie.square.site`), not the Anderson one.

What would find it: a way past bot-blocked own sites, and a rendered or
structured read of Square Online storefronts. Both belong to the
investigation (levers L4/L5 plus a 403 lever).

## Method notes

- Funnel export: one JSON row per venue from `helios_work` inside a
  `default_transaction_read_only` session, with Overture payloads,
  `website-resolution` / `menu-url-discovery` records and their captures,
  published `menu_page` counts, items, priced observations, and Gold rows on the
  Establishment or its Organization (Gold holds organization-scoped prices as
  separate rows, ADR-0006 owner decision 4).
- Failed discovery attempts have no record Version. They are captures on the
  `menu-url-discovery` source, keyed by the website endpoint. The "last outcome"
  above is the newest capture for the venue's Overture website.
- "Chain" = a branch-path website, an Overture `brand`, or a host shared by ≥ 3
  captured endpoints.
- Probe: `httpx` GET with the discovery User-Agent, 1 s between sites, no
  rendering, word and price counts after stripping scripts and styles.
