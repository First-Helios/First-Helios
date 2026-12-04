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
them. A plain retry finds little (about 1 % in October). Current code on 150 stuck sites finds 6
(4 %), 4 of them through the homepage rule that never ran catalog-wide. What a monthly discovery
step buys is that every later fix reaches the catalog. After that, the levers are modest and mostly
universal:

- rendering in discovery on the Pi (26 % of stuck `no_menu_found` sites are
  JavaScript-only);
- menu links to unlisted ordering hosts, behind an address guard (2 of 150 sites; sibling
  subdomains only lead to brand-wide chain menus);
- page-check recall on pages that print prices (2 %);
- Foursquare/OSM alternatives for bot-blocked sites (10 venues).

Price-less pages are mostly real: 617 of the 885 venues with pages but no Gold show no prices at
all. The one large Gold gap is 60 venues whose 1,729 prices carry no section, which a kept
rule holds back. Fabaceae's withdrawal is **correct**: the restaurant moved to Houston. About
1,940 venues have no link in any source and no closure signal. That is the floor.

Also found and fixed: a resolve_urls run without a renderer would **withdraw** the 460 menu
URLs that a render verified ([#234](https://github.com/First-Helios/First-Helios/pull/234), a
bug-fix PR with tests).

Accepted by the owner on 2026-12-03 (§9): [ADR-0030 Amendment 3](../adr/0030-pipeline-host-runs.md#amendment-3-2026-12-03-accepted-discovery-runs-at-the-start-of-each-monthly-run)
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
- **Probe C.** The off-site menu- or order-named links on the homepages of 61 probe-A sites and
  15 probe-B chain pages: up to 3 links per site (194 links, 50 hosts), each through
  `SiteFetcher.fetch` (robots.txt on every hop), `classifier-v2+v3` and `address_on_page`.
- **Questions 3–6 were reconstructed.** The task text arrived cut off after question 2. The
  questions answered in §3–§6 (homepage and `/menu` misses, off-site hosts, JavaScript-only sites,
  price-less pages) follow the Pflugerville audit's levers.
- **Not run:** the place check on probe finds (it needs the master's area). Probe finds are
  candidates, not menus.
- Scripts and per-venue outputs are kept outside the repo, in `var/p8-43/` in the main checkout.
  Per-site probe results: [`2026-12-03-p8-43-probes.csv`](./2026-12-03-p8-43-probes.csv).

## Lever table

"In reach" counts venues a lever could move. A measured yield is given where a probe measured
one.

| # | Lever | In reach, catalog | Pflugerville | Effort | Gate |
|---|---|---|---|---|---|
| L1 | `resolve_urls` at the start of each monthly run | 5,881 venues (5,200 websites) retried; probe: 6 of 150 `no_menu_found` sites find a menu now | 169 retried; 1 of 49 found | Small: one loop step + report section; ~22 h per run on the Pi | **ADR-0030 Am 3, accepted** |
| L1′ | Re-verification without a renderer keeps JS-only URLs | protects 460 records (309 platform venues, 67 own-site pages) | — | Done | [#234](https://github.com/First-Helios/First-Helios/pull/234) review |
| L2 | Page-check recall on pages that print prices (homepage or `/menu`) | 3 real misses (11 flagged) of 150 → ~41 websites | 2 (both kwickmenu.com) | Labelled measurement, then classifier work | ADR-0013 §8 (measure first) |
| L3 | Secondary websites (ADR-0032 Am 1, accepted, being built) | 324 website venues on Am 1 triggers + 233 without a website have a different-host alternative | 17 | Being built | Built under Am 1 |
| L4a | Sibling subdomains as own-site candidates | 31 of 150 link one (29 chains); **0** venue menus (6 brand-wide chain menus) | 17 of 49 link one, all chains; 0 | Small rule change | **ADR-0033 D3.1, accepted** (agent recommended no) |
| L4b | Off-site menu or order links, with the address guard | 23 of 150 link one; **2** pass page check + address → ~28 websites | 6 of 49 link one; 0 (Los Magueyes' themenustar8 page refused) | Medium | **ADR-0033 D3.2, accepted** |
| L5 | Rendering in Pi discovery, no budget | 39 of 150 → ~540 websites, plus platform pages | 14 (audit: 12) | Small code (`--render`), ~8–16 h on the Pi | **ADR-0033 D2, accepted** (closes ADR-0013 §4's Pi gate) |
| D1 | A 403 moves to an alternative on another host; OSM `website:menu` | 104 of 864 have an alternative; **10 verified** in probe B | 0 of 20 | Small, inside Am 1's code | **ADR-0033 D1, accepted** (+ bot-blocked list) |
| L6 | Price-less pages | 885 venues with pages, no Gold: 617 show no prices, 60 unsectioned (L9), extraction loss ~3 of 34 labelled | 0 of 8 independents | — | Labels owner-confirmed (§6) |
| L9 | Unsectioned prices into Gold | 60 venues, 1,729 prices | 0 | ADR-0006 change | Owner: size a rule change (§9) |
| L7 | Fabaceae `wrong_place` | 0: the rule is right | 1 (stays out) | — | — |
| L8 | Apply the November Overture release | 34 stuck venues gain a website, 130 change host; 895 absent (783 stuck) | 1 gains, 13 absent | ADR-0009 refresh | Owner: apply after #236's Pi run (§9) |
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
- **Probe A with current main** (static): 6 of 150 random sites (4.0 %, 95 % CI 1.8–8.5 %; about 83
  websites catalog-wide) get a verified page now. 4 come from the ADR-0026 homepage rule
  (Giovanni's Pizza Stand, A.T. Eatz, Cow Bells, Odd Duck) and 2 through a hub page (Terry Black's
  `/catering` → `/austin#menu`; Jefes Tacos `/catering` → a menu PDF). In Pflugerville, 1 of 49
  (Chicken Salad Chick's catering page, from the sitemap). The place check did not run: Jefes is
  P8-18's New Jersey case and probably fails it. This is what re-running **current code** buys,
  before Am 1, ADR-0033 or rendering.
- **Cost.** A median 11.4 s and a mean of 13.7 s per site on the laptop (network-bound) →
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

Probe A flagged 11 of 150 random and 5 of 49 Pflugerville sites where the homepage or a menu-named
page prints at least 10 prices and `classifier-v2+v3` rejects it. Their cached text was read and
labelled:

| Site | Set | Label | What the page shows |
|---|---|---|---|
| Desi District (`/menu`) | random | **missed menu** | combos and dishes, $7.99–$14.99 |
| Falafel N' More (homepage) | random | **missed menu** | dishes with prices and calories |
| Hari Hara Kshethram canteen (`/cafeteria/`) | random | **missed menu** | a WooCommerce order list (Aloo Samosa $4.99) |
| JJ's Wok (`jjswok.kwickmenu.com`) | Pflugerville | **missed menu** | the website is the ordering page (Egg Drop Soup from $2.50) |
| Oriental Kitchen (`…kwickmenu.com`) | Pflugerville | **missed menu** | the same host, wings $10–$14.50 |
| Perry's Steakhouse location page | random | correct reject | weekly specials and promotions |
| Tien Jin (blogspot) | random | correct reject | a restaurant review quoting prices |
| Armadillo, Greater Goods (coffee), Mama Hono (grocery), TaterQue (rubs) | both | correct reject | retail shops |
| Kilwins, Anthony's | both | correct reject | gift and clothing price navigation |
| Perfectly PFrosted | Pflugerville | correct reject | custom-cookie pricing text |
| Sharpy Creations (quilt shop) | random | correct reject | not a food venue |
| The Oasis | random | correct reject | the "menu" link is an image file |

- **Missed menus: 3 of 150 random sites (2.0 %, 95 % CI 0.7–5.7 %), about 41 websites
  catalog-wide.** In Pflugerville, 2 of 49, both on kwickmenu.com, whose page the audit also named.
- The homepage rule (ADR-0026) **works** where it ran: it accounts for 4 of the 6 probe finds.
  It has never run catalog-wide (L1).
- This is page-check recall, not a discovery rule. The five pages (plus §6's bucket A pages)
  belong in the next classifier measurement set (ADR-0013 §8). No rule change is proposed.
- Several flagged sites are not restaurants (a quilt shop, a clothing store, roasters selling
  beans). The catalog's food filter lets some retail through, and the page check is right to
  reject them.

## 4. Off-site menu hosts (question 4, L4)

Of the 150 random stuck sites, **46 (31 %)** link a menu- or order-named page on another host
that discovery never tries (Pflugerville: 21 of 49). Probe C fetched up to 3 such links per site
(194 links on 50 hosts, robots.txt honoured) for the 61 probe-A sites with links and the 15
chain location pages from probe B. Each page went through `classifier-v2+v3` and `address_on_page`:

| Link kind | Sites | Page check passes | …and shows the venue's address | Blocked (403 / robots / other) | JavaScript-only |
|---|---|---|---|---|---|
| Sibling subdomain (same domain, e.g. `locations.x.com` → `www.x.com`) | 59 | 6 | **0** | most links | 17 |
| Another host | 21 | 3 | **2** | 23 links | 4 |

- **Sibling subdomains are chain pages linking the brand-wide menu.** The 6 passes are Subway
  (×2, one in Pflugerville), Chipotle (×2, one in Pflugerville), Hard Rock Cafe and PJ's Coffee.
  Each is the same national page for every location, with no address and often no prices.
  dennys.com, whataburger.com and others answer 403 to the discovery User-Agent. Yield for a
  per-venue menu: **0 of 150**. Denny's location pages do link a per-location menu
  (`dennys.com/location/denny-s-…#top-menu-section`), but those answer 403.
- **Other hosts:** Old Thousand (SpotOn ordering, shows the address), Counter Cafe (its own
  `countercafetogo.com`, shows the address), and Bombay Walaa Chaat (Boons ordering, no address on
  the page) pass. That is **2–3 of 150 (≈ 28–41 websites catalog-wide)**. The hosts are varied:
  order.online, ezCater, Thanx, SpotOn, Boons, Arryved, Incentivio, Postmates, HoneyCart, Shopify,
  and in Pflugerville themenustar8.com, hotplate.com and donburibehappy.com. Some of them are not
  menus at all: news sites (KXAN, CBS Austin), Apple and Samsung app-store links.
- **Pflugerville, the audit's off-site cases:** Los Magueyes links its menu on themenustar8.com,
  but the fetch was refused (robots.txt or no answer), so D3.2 would not reach it either.
  Rollie Rolls' homepage only embeds Google Maps, Cafe Lumea's shows no menu link, and El Rincon
  was not in the 49 sampled. The 6 Pflugerville other-host links (order.online ×2, ezCater ×2,
  themenustar8, hotplate) gave no address-backed pass.
- **Conclusion:** a generic off-site rule with the address guard (ADR-0033 D3.2) is worth a few
  dozen venues. Treating sibling subdomains as the same site (D3.1) adds brand-wide chain menus,
  not venue menus, so the record recommends **not** adopting D3.1.

## 5. JavaScript-only sites and rendering (question 5, L5)

- **JavaScript-only: 39 of 150 random sites (26 %, 95 % CI 19.6–33.6 %), about 540 of the 2,063
  `no_menu_found` websites.** In 36 the homepage itself is a script shell; in 3 it is a menu-named
  page. Examples: Chuy's, Lefty's Pizza Kitchen, The Little Darlin', Cantine, Trattoria Lisina,
  Tapas Bravas, Usta Kababgy. 3 declare Square Online; the rest name no generator.
- **Pflugerville: 14 of 49** (the audit counted 12): Kings n Queens Jamaican, VeneSushi, Gina's
  Cuban Food, Fusion Seafood, Red Rooster's, Las Cochinadas, amigos bbq grill, CookieCrowd, Spirit
  of Texas, plus the chains Wingstop, Little Caesars, Domino's, In-N-Out, Andy's.
- **Not measured: whether a render shows a menu.** The probe ran static only. The
  2026-10-28 laptop render pass is the evidence: 2,339 renders verified 67 own-site pages and 393
  platform pages (309 venues). Platform links that fail statically in this probe (Jack Allen's
  Toast page, Luxe Sweets' Square page) are the same case.
- **Cost on the Pi:** about 540 websites × 1–2 renders × 52 s (P8-23 median) ≈ 8–16 h. ADR-0033
  D2 proposes a 600-render budget per run (≈ 9 h) on top of the ~22 h static pass.
- **Iframes are not menus:** the 7 + 4 iframe-only sites embed a tag manager, Google Maps, YouTube
  or a Weebly widget. No lever.
- **Prerequisite:** #234, so a static re-verification never withdraws a rendered URL.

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

| Venue | Page | Label (owner-confirmed) | What the page shows |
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

## 9. Owner decisions (2026-12-03)

The owner answered every question on 2026-12-03:

| Question | Answer |
|---|---|
| ADR-0030 Am 3 Q1–Q4 | As recommended: a step in the monthly loop, retry every month, `--follow-menu-hubs` on, #234 first and the first scheduled discovery on 2027-01-10 |
| ADR-0033 Q1 (D1, 403) | Yes, toward a different host only, **and label bot-blocked venues** for a possible future workaround (a list in each run report; no workaround built or allowed) |
| ADR-0033 Q2 (D1, OSM `website:menu`) | Yes, as a crawl seed |
| ADR-0033 Q3 (D2, render) | Yes, **with no render budget** |
| ADR-0033 Q4 (D3.1, sibling subdomains) | **Yes** (the agent recommended no) |
| ADR-0033 Q5 (D3.2, off-site links) | Yes, with the address guard |
| ADR-0033 Q6 (order) | #234 → Am 3 → D2 → D1 → D3 |
| §6 labels | Confirmed: the audit's 8 independents print no prices; 3 extraction losses among 34 others |
| L9 (unsectioned prices) | Size a rule change: an ADR-0006 amendment with a labelled precision check on the 60 venues, stop before building |
| L8 (November Overture release) | Apply to the Pi master after #236's secondary-website run, before the 2026-12-10 run, with a dry-run diff first |

Also decided: CI's coverage gate omits `scripts/` (one-off measurement scripts, like these
records). The coverage gap from #233 had turned main's Tests job red.
