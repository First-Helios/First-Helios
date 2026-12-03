# P8-43 · Why venues with websites still get no menu, sized catalog-wide (2026-12-03)

**Question (owner, 2026-12-03).** The Pflugerville audit
([record](./2026-12-03-pflugerville-link-audit.md)) found that links, not locations, are
missing. Which losses can ADR-0032 Amendment 1 not fix? Size each lever across the catalog,
with Pflugerville examples, and propose fixes. Rules: read-only databases; live probes with the
discovery User-Agent, robots.txt honoured, 1 request/s per host and fewer than 200 sites per
probe set; no way past bot protection; universal rules only, no manual entries.

**Short answer.** The biggest loss is that **discovery has not run since 2026-10-28**. 5,881
of the 5,937 venues with a website and no menu URL are past their 20-day retry window, and no
schedule retries them. Four discovery improvements have merged since then and never reached
them. A plain retry finds little (about 1 % in October). What a monthly discovery step buys is
that every later fix reaches the catalog. After that, the levers are modest and mostly
universal:

- rendering in discovery on the Pi (⟨A_JS_PCT⟩ of stuck `no_menu_found` sites are
  JavaScript-only);
- menu links to sibling subdomains and to unlisted ordering hosts (⟨A_OFF_PCT⟩);
- page-check recall on pages that print prices (⟨A_L2_PCT⟩);
- Foursquare/OSM alternatives for bot-blocked sites (10 venues).

Price-less pages are mostly real: 617 of the 885 venues with pages but no Gold show no prices at
all. The one large Gold gap is 60 venues whose 1,729 prices carry no section, which a kept
rule holds back. Fabaceae's withdrawal is **correct**: the restaurant moved to Houston. About
1,940 venues have no link in any source and no closure signal. That is the floor.

Also found and fixed: a resolve_urls run without a renderer would **withdraw** the 460 menu
URLs that a render verified ([#234](https://github.com/First-Helios/First-Helios/pull/234), a
bug-fix PR with tests).

Proposed, stopping for review: [ADR-0030 Amendment 3](../adr/0030-pipeline-host-runs.md#amendment-3-2026-12-03-proposed-discovery-runs-at-the-start-of-each-monthly-run)
(L1) and [ADR-0033](../adr/0033-discovery-recall-levers.md) (bot-blocked alternatives,
rendering in Pi discovery, off-site menu links).

## Data and method

- **Databases, read-only.** Pi `helios_work` through `psql` with
  `default_transaction_read_only=on` (DEPLOYED_COMMIT `94198a5`, MASTER moved
  2026-12-03T21:26:42Z, the #232 JSON-LD deploy). Laptop `helios_laptop`, only to rebuild
  Fabaceae's place verdict from its stored bundle, with the connection option
  `-c default_transaction_read_only=on`. An earlier attempt set the option after connecting,
  ran only SELECTs and was replaced. No database was written.
- **Catalog.** Current Establishments that are not closed, the same set `resolve_urls` iterates:
  **9,996** venues, 267 in Pflugerville. Pflugerville matches the audit: 31 in Gold, 23 with
  pages but not in Gold.
- **Matches.** The staged Foursquare (2026-11-17), OSM (2026-12-01) and Overture (2026-11-18)
  files from `var/discovery-leads/20261202/staged/`. ADR-0032 §2 strong rule: name ≥ 0.85, and
  an address match or ≤ 75 m. Result: 6,730 Foursquare and 2,522 OSM matches, and 9,101 venues
  present in the November release. APH out-of-business flags come from the
  2026-12-02 inspection file (an `OOB -` name prefix).
- **Probe A.** 199 websites whose last discovery outcome is `failed/no_menu_found`: 150 drawn
  from all 2,063 such websites (seed 20261203) plus 49 Pflugerville ones. Each site got one run
  of **current main's** `SiteFetcher.discover_menu_attempt` (static, `classifier-v2+v3`,
  `--follow-menu-hubs` on). A diagnosis then re-read the cached homepage and candidates for
  price tokens, JavaScript-only shells (`looks_js_only`), and off-site menu links.
- **Probe B.** The 98 distinct alternative links (Foursquare, OSM, November Overture, OSM
  `website:menu`) of the bot-blocked venues, each through the same discovery run.
- **Not run:** the place check on probe finds (it needs the master's area). Probe finds are
  candidates, not menus.
- Scripts and per-venue outputs are kept outside the repo, in `var/p8-43/` in the main checkout.
  Per-site probe results: [`2026-12-03-p8-43-probes.csv`](./2026-12-03-p8-43-probes.csv).

## Lever table

"In reach" counts venues a lever could move. A measured yield is given where a probe measured
one.

| # | Lever | In reach, catalog | Pflugerville | Effort | Gate |
|---|---|---|---|---|---|
| L1 | `resolve_urls` at the start of each monthly run | 5,881 venues (5,200 websites) retried; probe: ⟨A_FOUND⟩ of 150 `no_menu_found` sites find a menu now | 169 retried; ⟨PF_FOUND⟩ of 49 found | Small: one loop step + report section; ~22 h per run on the Pi | **ADR-0030 Am 3, owner** |
| L1′ | Re-verification without a renderer keeps JS-only URLs | protects 460 records (309 platform venues, 67 own-site pages) | — | Done | [#234](https://github.com/First-Helios/First-Helios/pull/234) review |
| L2 | Page-check recall on pages that print prices (homepage or `/menu`) | ⟨A_L2⟩ of 150 → ~⟨A_L2_CAT⟩ websites | ⟨PF_L2⟩ | Labelled measurement, then classifier work | ADR-0013 §8 (measure first) |
| L3 | Secondary websites (ADR-0032 Am 1, accepted, being built) | 324 website venues on Am 1 triggers + 233 without a website have a different-host alternative | 17 | Being built | Built under Am 1 |
| L4a | Sibling subdomains as own-site candidates | ⟨A_SIB⟩ of 150 | ⟨PF_SIB⟩ | Small rule change | **ADR-0033 D3.1** |
| L4b | Off-site menu or order links, with the address guard | ⟨A_OTHER⟩ of 150 | ⟨PF_OTHER⟩ (audit: El Rincon, Los Magueyes, Rollie Rolls, Cafe Lumea) | Medium | **ADR-0033 D3.2** |
| L5 | Rendering in Pi discovery, 600-render budget | ⟨A_JS⟩ of 150 → ~⟨A_JS_CAT⟩ websites, plus platform pages | ⟨PF_JS⟩ (audit: 12) | Small code (`--render`, a budget), ~⟨A_RENDER_H⟩ h on the Pi | **ADR-0033 D2** (closes ADR-0013 §4's Pi gate) |
| D1 | A 403 moves to an alternative on another host; OSM `website:menu` | 104 of 864 have an alternative; **10 verified** in probe B | 0 of 20 | Small, inside Am 1's code | **ADR-0033 D1** |
| L6 | Price-less pages | 885 venues with pages, no Gold: 617 show no prices, 60 unsectioned (L9), extraction loss ~3 of 34 labelled | 0 of 8 independents | — | Owner confirms labels (§6) |
| L9 | Unsectioned prices into Gold | 60 venues, 1,729 prices | 0 | ADR-0006 change | Owner (#177 Q1 kept the rule) |
| L7 | Fabaceae `wrong_place` | 0: the rule is right | 1 (stays out) | — | — |
| L8 | Apply the November Overture release | 34 stuck venues gain a website, 130 change host; 895 absent (783 stuck) | 1 gains, 13 absent | ADR-0009 refresh | Owner (Pi write) |
| — | No link anywhere, no closure signal (floor) | 1,941 (+78 social-only) | 61 | — | — |

## 1. L1: discovery is not scheduled (question 1)

| Venues with a website and no menu URL, by last outcome | Catalog | Pflugerville |
|---|---|---|
| `failed/no_menu_found` | 2,371 | 65 |
| `skipped/non_public_host` (dead domain, pre-ADR-0027 label) | 960 | 39 |
| `failed/http_403` | 864 | 20 |
| `skipped/robots_unavailable` | 735 | 21 |
| `skipped/redirect_refused` | 262 | 8 |
| `failed/http_404` | 245 | 4 |
| `skipped/robots_disallowed` | 161 | 4 |
| `skipped/social_link`, `platform_root`, `not_html`, `menu_pdf_only`, other | 339 | 8 |
| **Total** | **5,937** | **169** |

- **Past the cooldown:** 5,881 venues, all with their last attempt in October (5,877
  websites tried exactly twice, on 2026-10-01/02 and 2026-10-28). 55 are still inside the 20
  days, and 1 is an odd `succeeded` Capture with no record. Every Pflugerville venue is past
  it. No `dns_unresolved` Capture exists yet: the label postdates every run.
- **Nothing retries them.** `batch_loop` fetches and extracts saved menu URLs only.
  ADR-0030 Amendment 1 left discovery "an owner or agent step … before the 10th", and none has
  run. The 2026-12-10 timer (02:00 on the Pi's clock, 2026-12-11) will not discover.
- **Code merged since the last run** that changes outcomes: the homepage as the menu page
  (ADR-0026, #149, 11-01), `dns_unresolved` (ADR-0027, #160, 11-01), linked PDFs (ADR-0029,
  #168, 11-22; one hand run over 163 `menu_pdf_only` sites), hub following (#186, opt-in), and
  ADR-0032 Am 1 (being built). Only 2 `menu-url-homepage` records exist catalog-wide.
- **Retry yield without new code is small.** The 2026-10-28 run retried the 2026-10-01
  failures: 67 websites went from a failure to a verified menu (about 1.1 %), and 60 went from
  `no_menu_found` to `http_403`. 2,031 were `no_menu_found` both times.
- **Probe A with current main** (static): ⟨A_FOUND_LINE⟩
- **Cost.** A median 11.4 s and a mean of ⟨A_MEAN⟩ s per site on the laptop (network-bound) →
  5,200 websites ≈ 22 h per run. The design and owner questions are in ADR-0030 Amendment 3.

**Hazard found on the way, fixed in #234.** `resolve_urls` on the Pi runs without `--render`
(ADR-0013 §4). Re-verification then treated a JavaScript shell as a verdict
(`failed/no_menu_found`, a withdrawal reason). 460 resolved records (393 platform pages for 309
venues, 67 own-site pages) were verified from a render on 2026-10-28, and their 90-day windows
end around 2026-01-26. The first static monthly discovery after that would have withdrawn every
one whose static page is a shell. #234 makes it `skipped/js_only`, which keeps the URL, as
§4 already says ("skipped Captures (`js_only`), counted, and not lost").

## 2. Bot-blocked websites (question 2)

864 venues (678 websites) end at `failed/http_403`; 541 of them are chains (a shared host or
a branch path). In Pflugerville, 20.

| Alternative link (any source, different host) | Venues | Pflugerville |
|---|---|---|
| None | 760 (88 %) | 19 |
| Another own-site host (Foursquare, OSM, Overture November or a second Overture website) | 93 | 0 |
| OSM `website:menu` tag | 9 | 1 (The Kebab Shop) |
| Ordering-platform page / social only | 1 / 1 | 0 |

**Probe B** (98 distinct alternatives):

| Outcome | Links | Examples |
|---|---|---|
| Verified menu with current code | 11 (10 venues) | Sugar Mama's Bakeshop (Overture gave its `order.online` page), Tony's Jamaican Food (a Groupon page), Supper Friends (Tock), 5th Element Brewing (beacons.ai; also its OSM `website:menu`), Bep Saigon, Oh K-dog, Pieology Mueller, Mayfield Dairy Queen ×3 |
| Also `http_403` | 26 | the brand's other hosts: Freebirds locations, Dairy Queen, Snooze, Panda Express, Toast pages behind Cloudflare |
| Dead, moved or robots.txt unreachable | 35 | `dns_unresolved` 12, `robots_unavailable` 14, `redirect_refused` 5, 404 3, other 1 |
| Chain location page linking the brand's root menu | 15 | Denny's ×9, IHOP ×5, Applebee's (see L4a) |
| JavaScript-only / no menu / platform link | 4 / 6 / 1 | |

- **Share with a legitimate alternative:** 12 % have one, and 1.2 % gain a verified menu (pre
  place check).
- **A pattern in the blocked set:** many blocked "websites" are third-party listings (Groupon,
  eventseeker, Hyatt, Marriott, `delawarenorth.com`, Tock, `order.online`, `dinehere.us`) while
  Foursquare or OSM holds the restaurant's own domain. ADR-0033 D1 adds `http_403` to Am 1's
  triggers toward a different host only. The blocked host is never asked again, and nothing in
  the request changes.
- **Russell's / Genuine Joe (venue 12618):** no alternative in any source, and the Square
  storefront is in none. It stays out. A render of `*.square.site/s/order` would only help
  once a source links it.

## 3. Homepage menus and `/menu` links that fail (question 3, L2)

⟨SEC3⟩

## 4. Off-site menu hosts (question 4, L4)

⟨SEC4⟩

## 5. JavaScript-only sites and rendering (question 5, L5)

⟨SEC5⟩

## 6. Price-less pages: labelled (question 6)

885 venues have published pages and no Gold row (Pflugerville 23). Their newest pages were
bucketed by the price tokens in the stored bundle's body text (`$12`, `12.95`; chrome excluded),
then the independents were read and labelled:

| Bucket | Venues (chains) | Label |
|---|---|---|
| A: priced observations, none in Gold | 131 (68) | **Every one of the 6,046 priced observations has no section.** 71 venues' records are withdrawn anyway (`wrong_place`, R4, …). 60 venues (1,729 prices) still hold a resolved URL: the unsectioned rule (#177 Q1) keeps them out of Gold. These are mostly PDFs and one-page menus: Elementary, Intero, ATX Cocina, Pizza Leon (80), Better Half (18) |
| B: no items extracted | 41 (27) | product pages, empty shells |
| C: items, 0 prices, ≥ 5 price tokens on the page | 7 (5) | none was a priced menu: a franchise blog, nutrition tables, a loyalty banner |
| D: items, 0 prices, 1–4 price tokens | 89 (57) | mostly promotions, fees and per-person packages (below) |
| E: items, 0 prices, no price token | 617 (485) | the page shows no prices (static chain menus, drink lists, AYCE) |

**Labels for the Pflugerville independents the audit flagged** (stored page read in full):

| Venue | Page | Agent label | What the page shows |
|---|---|---|---|
| Russo's | `nypizzeria.com/menu`, `/gluten-free` | no prices shown | sizes ("Medium 12 inch") only |
| Gen Korean BBQ | `genkoreanbbq.com/menu` ×2 | no prices shown | AYCE tiers and selection counts, no amounts |
| Springhill Restaurant | `springhillcatfish.net/food-menu` | no prices shown | portions ("2 fillets", "10-14 oysters") |
| Tumble 22 | `tumble22.com/menu/` | no prices shown | piece counts |
| Pollo Regio | `polloregio.com/menu/` | no prices shown | item names, image captions |
| Prost Alehouse | `prostalehouse.com/drink-menu` | no prices shown | ABV; "$1 off drinks" happy hour |
| Sagarmatha Momo | homepage | no prices shown | dishes and the address |
| Black Rock Coffee | `br.coffee/...`, `wuc.red/...` | no prices shown | items; "Get 10% off" |
| Chili's (chain) | `chilis.com/menu` | no prices shown | calories ("1450-3040 cal."), prices gated by location |

**Bucket C/D independents (34 labelled):** 31 show no item prices. The amounts are
promotions, service fees, happy-hour discounts, event packages ($85+/$95+ per person, a $155
Thanksgiving buffet, a $95 beer dinner), or drink sizes. **Three are extraction losses:**

| Venue | Page | Loss |
|---|---|---|
| Palermo Pasta House | `lunch_special.pdf` | one shared "$13.50" for the section: the ADR-0013 Am 32 case (shared section price) |
| Twin Isle | `twinislerestaurant.com/menu/` | "Starting at $14.75" for build-your-own |
| Don Mario | Lakeway food menu | one inline "Chips and salsa … $2.99" |

**Conclusion:** price-less pages are not where the menus are lost. The extraction loss among
them is about 3 of 34 independents, and 0 of the audit's 8. The owner confirms the labels
where they disagree with the audit's guess ("some look like extraction losses"): all 8 of
those are labelled "no prices shown" here.

## 7. Fabaceae African Cuisine (question 7)

- **Rule:** `place-v1` evidence **E2 `address`** (ADR-0015 Amendment 2), reached through
  `place-v3`'s `wrong_place`. The page's only place mention is "Houston, TX 77025" (in
  chrome), it never names Pflugerville or an area locality, and it is not a chain page. The
  record was withdrawn at re-verification on 2026-10-28 (`menu-url-reverify`, capture
  `failed/wrong_place`). Reproduced from the stored bundle: `wrong=True, metro_named=False,
  evidence=('address',)`.
- **Verdict: correct, not a bug.** The live site (2026-12-03) says "Authentic Nigerian Food in
  Houston", "Mark and Blessing Nwakamma began Fabaceae in Austin in 2016 … in Houston since
  2020", and lists only "South Main Street · Houston, TX 77025". APH has no Fabaceae facility.
  Overture (August and November) and Foursquare (refreshed 2026-10-05) still list 100 12th St,
  Pflugerville. The catalog venue is a stale listing of a restaurant that moved. Its 135
  published prices belong to the Houston restaurant.
- The audit's "looks like a false positive" is withdrawn. A closure lever (stale listings with a
  moved-away website) would retire it; nothing in the place check changes.

## 8. Dead domains and no website: closed or the floor (question 8)

Closure signals: Foursquare `date_closed` on the matched record, APH `OOB -`, absent from
the November Overture release, or not `open` there.

| Group | Venues | Closure signal | No signal, a different-host website (Am 1 reach) | No signal, social only | **No signal, no link (floor)** |
|---|---|---|---|---|---|
| Dead domain (`non_public_host`) | 960 (Pfl. 39) | 374 | 68 | 59 | **459** (Pfl. 24) |
| No website | 1,911 (Pfl. 43) | 272 | 138 | 19 | **1,482** (Pfl. 37) |

- **Signals:** Foursquare `date_closed` 301 and 127, absent from Overture November 145 and 170,
  APH `OOB -` 3 and 4 (APH matched only 75 and 116 of these venues).
- **DNS today:** 28 of the 906 dead-domain hosts resolve again (34 venues). They get a fresh
  attempt once discovery runs (L1).
- **The true no-link floor is about 1,941 venues** (61 in Pflugerville), plus 78 with only
  social links, which the menu pipeline does not read. No automated, legitimate source has a
  link for them. The 646 with a closure signal are candidates for retirement through the
  lifecycle (ADR-0012), not discovery.

## What waits on the owner

1. **#234** (bug fix, draft): review and merge before any `resolve_urls` on the Pi.
2. **ADR-0030 Amendment 3** Q1–Q4: scheduled discovery in the monthly run.
3. **ADR-0033** Q1–Q6: 403 alternatives, OSM menu tags, rendering in Pi discovery, sibling
   subdomains, off-site menu links.
4. **§6 labels:** confirm that the audit's 8 independents print no prices, and the 3
   extraction losses.
5. **L9:** whether to size the unsectioned-price rule again (60 venues, 1,729 prices).
6. **L8:** applying the November Overture release to the Pi (783 stuck venues are absent from it).
