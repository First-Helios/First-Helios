# P8-50: the moved-websites run (ADR-0010 Amendment 5)

**Session:** P8-50 (continued), 2026-12-07. Everything ran on the Orange Pi (master `helios_work`).
The laptop only edited this record and ran `make ci`.
**Follows:** ADR-0010 Amendment 5 (built in #257, merged as `cdeaccd`) and the
[P8-49 record](./2026-12-06-p8-49-december-discovery-finish.md) §6 (323 moved websites).
**Estimate under test:** [P8-44](./2026-12-04-p8-44-pre-scan-loss-refinement.md) §2: 5 of 92 sampled
moved websites, about 16 websites catalog-wide (95 % CI 7–36).

## 1. Summary

| Step | Outcome |
|---|---|
| Deploy | Main CI green on `cdeaccd`. Pi deployed 2026-12-07 00:24–00:26 UTC (P8-49 pattern, only `NEW=` changed): build 1 min 18 s, tree matches, `MASTER` = pi/`cdeaccd`, `/readyz` ok. The worker image's `resolve_urls --help` lists the moved-website paragraph and `moved_guard` imports from `apps.discovery.url_pipeline`. |
| Venue list | **741 venues on 668 websites** whose latest discovery Capture is `skipped/redirect_refused` (§2). P8-49's 323 are all in it; 345 more had the same verdict from earlier runs. |
| Run | 00:26–01:16 UTC (50 min), `--workers 4 --render --follow-menu-hubs --ignore-cooldown`, 6 GB cap, no hard stop needed. 723 of 741 venues worked, 168 renders, 0 crashed, peak 2.35 GiB. |
| Yield | **99 websites, 104 venues, 146 menu-URL records** from moved websites. Without the sibling-subdomain rule (`same_site`, 52 websites, 44 of them Sonic): **47 websites** through the name or address guard, against P8-44's ~16 (7–36) (§3). |
| Guard | Kept 160 pages: 55 `same_site`, 52 `address`, 53 `name`. Dropped 27 pages on 14 websites. `place-v3` rejected 12 more pages after the guard (§4–§6). |
| **Wrong menus that got through** | **18 records on 7 venues**: a Wisconsin restaurant, a sauce brand's recipe pages, an energy-bar shop, other locations' and other concepts' menus. Another 7 Sonic records point to a store page that is now a 404 (§7). All 25 are `resolved` and **the 12-10 monthly run would fetch them**. Owner Q1. |
| ADR-0032 skip | 11 moved websites were not crawled because a later website already holds the venue's menu (§8). |
| Owner-reported venue | Russell's Bakery / Genuine Joe, 2525 W Anderson Ln: not a moved website. The only website is behind a Cloudflare block; the priced menus are per-location Square stores (§9). |

## 2. The venue list

`var/p8-50/moved_venues.py` (Pi, worker container): every current venue through the CLI's own
`iter_venues_to_resolve` and `_website_candidates`, each website's latest discovery Capture through
`latest_capture_at`, on a connection with `default_transaction_read_only=on`.

| | Count |
|---|---:|
| Website endpoints whose latest discovery Capture is `skipped/redirect_refused` | 704 |
| …held by a current venue | **668** (36 belong to no current venue) |
| …of which last captured by the P8-49 robots run (2026-12-06 21:09) | 323 |
| …of which last captured earlier (2026-10-21 to 12-05) | 345 |
| Current venues with such a website | **741** (12,594 iterated) |
| …moved website is the first candidate / a later one | 723 / 18 |
| …a later website already holds the venue's menu (ADR-0032 skip expected) | 11 |

The difference from 323 is scope: P8-49 counted only the websites its own run captured. The
catalog is the whole Austin metro (`AUSTIN_METRO_BBOX`), not one town.

## 3. Yield

From the report counters, the `moved_page` lines in `var/p8-50/run.log` (199 lines) and the
menu-URL records written since the run start (all 146 carry `moved_from` and are `resolved`):

| Guard | Pages kept | Records | Venues | Websites |
|---|---:|---:|---:|---:|
| `same_site` (sibling subdomain, ADR-0033 Q4) | 55 | 55 | 53 | 52 |
| `address` | 52 | 39 | 24 | 23 |
| `name` | 53 | 52 | 27 | 27 |
| **All** | **160** | **146** | **104** | **99** |

14 kept pages were duplicates of another kept page (`menu_pages_duplicate`), so 160 pages became
146 records. A website is counted under its first guard (address, then name, then same_site):
23 address, 24 name, 52 same_site.

**Against P8-44.** P8-44 scaled 5/92 to about 295 moved websites. This list has 668, so the same
rate predicts about 36 (roughly 16–82). The run found **47** name/address websites. Taking out
the 3 whose every record is wrong (Casa Tequila, Stubb's, Luna Bar; §7), that leaves 44. That is
inside the scaled range and above P8-44's 16. P8-44 counted only pages a reader judged to name
the venue; the guard is looser (§7).

`same_site` adds 52 websites: Sonic 44 (one national page, `/menu/categories/breakfast/`), Dunkin'
3 (one page, the iced-coffee category), Smashburger, Water 2 Wine Buda, Chuck E. Cheese,
Dickey's (PDF), Dutch Bros (nutrition PDF), Maggiano's. P8-44 counted Sonic as "the chain's brand
site" and left open whether the guard admits it. Under #257's agent decision (a sibling subdomain
is the same site) it does, with no name or address check.

Other report numbers: `website_fallbacks` 73 (venues that moved on to a Foursquare/OSM website,
none found a menu there), `platform_ambiguous` 16, `menu_urls_wrong_place` 13, `other_location` 3,
`dns_unresolved_skipped` 9. Discovery Captures since the run start: 637 `skipped/redirect_refused`
(540 websites: moved, nothing kept), 78 `succeeded`, 29 `no_menu_found`, 7 `http_403`, 3
`menu_pdf_only`, 3 `social_link`, 3 `network_error`, 1 each `bot_challenge`, `platform_root`,
`http_404`, `pdf_no_text`, `wrong_place`. Renders: 168, 130 rendered, median 6.6 s, max 68.1 s;
3 met a bot challenge and stopped there.

## 4. Kept pages by guard (name and address)

Read from the site cache inside a worker container. ✔ = plausibly the venue's menu.

| Venue | Old website → new host | Guard | Verdict |
|---|---|---|---|
| Pinthouse Pizza | pinthousepizza.com → pinthouse.com | name | ✔ rename |
| Kesos Taco House / Kesos Tacos | kesostacohouse.com → kesostacos.com | name / address | ✔ rename |
| Guero's Oak Garden | guerostacobar.com → gueros.com | name | ✔ rename |
| Granny's Tacos (×2) | grannystacosatx.com → grannystacos.com | name / address | ✔ |
| Ranch 616 | theranch616.com → ranch616.com | address | ✔ |
| Sweet Caroline's (×2) | sweetcarolinessnowshack.com → sweetcsnowballs.com | name / address | ✔ |
| Himalayan Flavor | himalayanflavorpflugerville.com → himalayanflavorpv.com | address | ✔ (Pflugerville address on the page) |
| EJ's Hot Pot & Sushi, J5, Carousel Lounge, Chada Thai, Muse Cafe, Stay Put, Pho Saigon, Yaghi's, LeRoy & Lewis, La La Land, Lucky's Puccias, Magnolia Cafe, Ski Shores, Swedish Hill, JuiceLand, Wings and Rings, Micheladas el Guero | new domain of the same restaurant | name / address | ✔ |
| Bureau de Poste → Tiny Grocer; Sociedad → Alcove; Wax Myrtle's → Arriba Abajo; Dahlia Cafe; Circleville Store → Mi Casa | new business at the same address | address | ✔ the address's current menu |
| El Monumento → Encantada | elmonumentogeorgetown.com → encantadagtx.com | address | ✔ (P8-44's find) |
| Taco Flats, The Pitch | thepitchaustin.com → popstroke.com | address | ✔ PopStroke Austin (`/venues/austin/menu/`), plus the generic `/menu/` |
| Thirdcoast Wings (Elgin), Dairy Queen (Mayfield) | bit.ly links → Clover / mayfielddq.com | address / name | ✔ |
| Long John Silver's, Häagen-Dazs, I CE NY | brand domain moved | name | ✔ chain menu (no prices on I CE NY) |
| Pluckers Corporate Office | pluckers.net → pluckers.com | address | the venue is an office; the menu is Pluckers' |
| The Flower Shop Austin | theflowershopaustin.com → theflowershopnyc.com | address | `/menu-atx/` ✔; **`/menu-nyc/`, `/menu-snowmass/` ✘** (§7) |
| Postino (1615 W 35th) | postinowinecafe.com → postino.com | address | Bryker Woods ✔; **Vernon Hills ✘**; `/menu`, catering generic |
| Grape Creek on the Square (Georgetown) | grapecreekvineyard.com → heathfamilybrands.com | name | Grape Creek winery menus (Fredericksburg); **Heath Sparkling Wine ✘** |
| REVL Social Club | revlsocial.com → austinspark.com | name | `/revl/menu/` ✔; **4 pages of other Austin's Park concepts ✘** |
| Casa Tequila (Pflugerville) | casatequilawisconsin.com → mycasatequila.com | name | **✘ Wisconsin restaurant** |
| Stubb's Legendary BBQ | stubbsbbq.com → mccormick.com | name | **✘ sauce brand and recipe pages** |
| Luna Bar (Kessler Dr) | lunabar.com → clifbar.com | name | **✘ energy-bar shop collections** |

## 5. Pages `place-v3` rejected after the guard

12 pages on 6 websites (7 venues), all correctly rejected:

| Venue | Guard | Page | `place-v3` |
|---|---|---|---|
| Taco Flats, The Pitch | address | popstroke.com `/venues/cedar-park/menu/` | other_location |
| Taco Flats, The Pitch | address | popstroke.com `/venues/college-station/menu/` | wrong_place |
| Chuck E. Cheese (401 W Louis Henna) | same_site | chuckecheese.com `/round-rock/food/menu/` | other_location |
| Rosati's Pizza (×2 venues) | address | myrosatispizza.com `/menu/`, `/menu/pizzas-calzones/` | wrong_place |
| Paperboy | name | eatpaperboy.com `/paperboy-denver` | wrong_place |
| Postino | address | postino.com `/locations/postino-chapel-hill/menu` | wrong_place |
| The Dirdie Birdie | name | dirdiebirdie.club `/fort-worth-tx/menu/` | wrong_place |

## 6. Pages the guard dropped

All 27 dropped pages, on 14 websites, read from the site cache:

| Venue | Old website → new host | Page read | Reason |
|---|---|---|---|
| Odaku Sushi | odaku-sushi.com → smokeykitchen.co.uk | "MAHJONG … Slot Gacor" / a UK restaurant | **hijacked expired domain**: the case the guard is for |
| Citizen All Day | citizensallday.com → citizenallday.com | "Citizen Rec … Montrose Menu" | another business (Houston) |
| Carmela's Dripping Springs | carmelascafe.com → carmelaslakeway.com | "Carmela's Lakeway – Food Menu" | sister location's site ✔ drop |
| Jewboy Cantina (×2) | jewboycantina.com → jewboyburgers.com | "Menu – JewBoy Burgers" | sister concept ✔ drop |
| Dreyer's Grand Ice Cream | dreyers.com → icecream.com | a recipe page | brand site, not a shop menu ✔ drop |
| Taco Hot | tacohut.biz → tacohutgrill.com | "Taco Hut Grill \| Rancho Cucamonga" | another business (California) ✔ drop |
| CJ's Sports Bar (at Mel's) | melslonestarlanes.com → bowlero.com | Lucky Strike Georgetown / "JB's on 41" drinks | bowling chain ✔ drop |
| Mas Vino | eno-vino.com → enovinodowntown.com | "Eno Vino Downtown – Madison, WI" | another business ✔ drop |
| Pecan Street Station | pecanstreetstation.com → bedrockbreakfast.com | "Bed Rock Breakfast & Bar" | another business at a new domain; unclear |
| Wings-N-Things | wingsnthings.com → epicwings.com | "Epic Wings – Serving Wings Since 1982" | probably a chain rebrand; unclear |
| Community Vegan | communityveganatx.com → communitykitchentaproom.com | "PlantbasedComfortFood" | **possible miss**: likely the same kitchen renamed |
| Sabor Veracruz | saborveracruz.com → jarochosatx.com | "Mariscos Los Jarochos – Food Menu" | **possible miss**: a seafood restaurant; same place unconfirmed |
| Elsie's Egg Rolls Filipino Kitchen | elsieseggrolls.com → sites.google.com/elsieseggrolls.com | "ELSIE'S EGGROLLS – Menu" | **miss**: the same restaurant; "Filipino"/"Kitchen" not on the page, and the name rule needs every distinctive token |
| Dale's Walburger – Walburg | dales-essenhaus.com → dales-essenhaus-walburg.com | "Dale's Essenhaus – Food Menu" | **likely miss**: same place, the venue name differs |

So the guard dropped what it was built to drop (a hijacked domain, other businesses, sister
locations), and missed 2–4 renamed restaurants.

## 7. Wrong menus that got through

**25 records on 14 venues, all `resolved`.** The 12-10 monthly run (18:00 UTC) fetches resolved
records, so their pages would reach Gold and the public site.

| Venue | Records | What the pages are | Why it passed |
|---|---:|---|---|
| Casa Tequila (15803 Windermere Dr, Pflugerville) | 3 | menus of a Wisconsin restaurant (Pewaukee, West Bend, Waukesha addresses on the site) | Overture's website was already the Wisconsin restaurant's; the name matches; `place-v3` didn't catch the out-of-state addresses |
| Stubb's Legendary BBQ | 3 | McCormick's Stubb's sauce page and two recipe pages (with prices) | the name is on the page |
| Luna Bar (17605 Kessler Dr) | 4 | Clif Bar shop collections (product prices) | Overture's website is the LUNA energy bar; "Luna" is the only distinctive token |
| REVL Social Club | 4 | other Austin's Park concepts (buffet, Napoli Express, grill, food) | the name guard passed: REVL is on the new site (the log doesn't say whether on the page or the new homepage) |
| The Flower Shop Austin | 2 | the NYC and Snowmass menus | the address guard passed; most likely through the new homepage, which covers NYC, Austin and Snowmass |
| Postino (Bryker Woods) | 1 | Vernon Hills (IL) menu | the address guard passed; most likely through the multi-location homepage |
| Grape Creek on the Square | 1 | Heath Sparkling Wine menu (another brand) | the name guard passed on the group's site |
| Sonic (7 stores) | 7 | the national breakfast page | the store page redirects to `/404`: the store may be gone, and `same_site` checks nothing |

**Two weaknesses, both general:**

1. **The new homepage stands in for the page.** The guard passes a page when the page *or the new
   homepage* shows the venue's name or address. On a multi-location or multi-brand site, the
   homepage can show every location and brand, so every page under it passes. `place-v3` caught
   the locations whose URL names another metro (Chapel Hill, Denver, Fort Worth, College
   Station), not the others (Vernon Hills, NYC, Snowmass). The `moved_page` line doesn't say
   which of the two matched; adding that would make the next measurement exact.
2. **A name on a brand or retail site.** Stubb's, Luna and Casa Tequila are name matches on a
   site that is not a restaurant's, or not this one's. The name rule (every distinctive token)
   is too weak when the name has one distinctive token or is a product brand.

## 8. Moved websites the run didn't crawl

143 venue–website pairs had no new Capture on the website itself:

| Why | Pairs |
|---|---:|
| The website was crawled and kept a page (a found menu's Capture is under the menu URL) | 106 |
| Variant URL of a moved website already tried for the same venue (e.g. Sonic's `drippingsprings` and `dripping-springs`) | 22 |
| **ADR-0032 skip (`_known_wrong_link`): a later website holds the venue's menu** | **11** |
| The venue already holds a menu found on this website before it moved (reused) | 4 |

The 11 skipped: Dunkin' ×4 (locations.dunkindonuts.com), Guero's Taco Bar, Gati, Bread Boat,
1886 Cafe and Bakery, Sunflower Vietnamese (Toast), Finley's Round Rock (bit.ly), Walburg German
Restaurant.

## 9. Owner-reported venue: Russell's Bakery / Genuine Joe (2525 W Anderson Ln)

Traced read-only during the session; not a moved website, and outside this run.

- **Venue 12618** (Overture `db648a48…`, "Genuine Joe Coffeehouse (russell's Bakery)", #275) has
  one website, genuinejoecoffee.com. Every request, robots.txt included, gets Cloudflare's
  "Sorry, you have been blocked" (403 on 10-01, 10-21, 12-05). It's a block, not a challenge;
  discovery does not get around it.
- Venue 22194 ("Genuine Joe Coffee", **2001** W Anderson Ln, probably the old address) has the
  same website and holds the Foursquare/OSM records.
- russellsbakery.com belongs to the Hancock Dr venue (12840) and the closed Russell's Bistro.
  Their saved menu, `/lunch`, has no prices, so no Russell's venue has Gold rows.
- `russellsbakery.com/online-order` links four per-location Square stores, including
  `russellsbakeryanderson.square.site`.

Taken up in session P8-51 (blocked websites, draft #258).

## 10. Owner questions

1. **The 25 records in §7, before the 12-10 18:00 UTC run.** (a) *Recommended:* fix the guard
   (Q2) and re-check these 14 venues on the Pi before 12-10, so the saved records are withdrawn
   by the code path (`failed/moved_unconfirmed`), not by hand. (b) Withdraw them now through the
   existing withdrawal path. (c) Leave them: Wisconsin, McCormick and Clif Bar pages reach Gold.
2. **Guard changes (an ADR-0010 Amendment 5 follow-up).** Recommended: (a) the new homepage
   counts only when it shows one location (one street address); otherwise the page itself must
   show the venue's address or name. (b) A `name` match also needs a distinctive name token in the
   new host's domain; otherwise only the address guard can keep the page. This drops
   Stubb's→mccormick and Luna→clifbar and keeps Pinthouse, Kesos, Gueros, but it also drops
   REVL's own `/revl/menu/`, Mayfield DQ and Häagen-Dazs (icecream.com). Casa Tequila still needs
   (c). (c) `place-v3`
   reads street addresses on the page: a page whose only addresses are in another state is
   `wrong_place`. Each to be measured against this run's 199 pages before building.
3. **`same_site` on a 404.** A moved store page that ends on `/404` means the store page is gone.
   Recommended: keep nothing from it (7 Sonic venues), and leave the venue's closure to lifecycle.
4. **`same_site` chain pages.** The sibling-subdomain rule (agent decision in #257) gives 44 Sonic
   and 3 Dunkin' venues one national category page each (breakfast; iced coffee). Accept as the
   chain's menu (as for other brand-domain menus), or require the store's own page?

## Files

On the Pi under `var/p8-50/` (not in git): `moved_venues.py` and `moved_venues.txt` (the list),
`moved_map.jsonl` (each venue's candidates and verdicts), `moved_run.sh`, `run_scan.py` (P8-49's
logging runner, unchanged), `run.log` (stderr: the 199 `moved_page` lines),
`run/scan.out` (report), `run/venues.jsonl`, `run/renders.jsonl`, `run/mem.log`,
`run/pages_named.json`, `run/uncrawled.json`, `yield.sql`, `records.sql`, `peek.py`,
`deploy-cdeaccd.sh`.
