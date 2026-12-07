# ADR-0033: Discovery recall levers: bot-blocked sites, off-site menu links, rendering on the Pi

**Status:** Accepted 2026-12-03 by the owner (session P8-43), with changes to D1, D2 and D3.1:
see [Owner answers](#owner-answers-2026-12-03). Nothing is built.
**Date:** 2026-12-03
**Amended:** 2026-12-04 — chain and order-flow menus, see [Amendment 1](#amendment-1-2026-12-04-accepted-chain-and-order-flow-menus) (session P8-44; **accepted** with changes to Q8 and Q9, not built)

## Context

The [P8-43 record](../reviews/2026-12-03-p8-43-menu-loss-levers.md) sizes why venues with
websites still get no menu, catalog-wide. Of 9,996 current venues on the Pi master, 1,233 have
a menu in Gold and 5,937 have a website but no menu URL. Most of those 5,937 need nothing new:
they need discovery to run again, which ADR-0030 Amendment 3 proposes. This ADR covers the
three discovery **rule** changes the record found, each universal (no per-site or per-platform
code, no manual entries) and each gated by the existing page check (`classifier-v2+v3`) and
place check (`place-v3`):

- **D1, bot-blocked websites (audit question 2).** 864 venues (678 websites) end at
  `failed/http_403`. ADR-0032 Amendment 1 does not fall back on a 403, by design.
- **D2, rendering in Pi discovery (audit question 5, lever L5).** ADR-0013 §4 keeps
  `resolve_urls --render` off on the Pi until a Pi measurement is recorded. The Pi's page fetch
  already renders (P8-23).
- **D3, menu links that leave the website's host (audit question 4, lever L4).** "Same site"
  is an exact host match (ADR-0010 Amendment 3), and only nine listed ordering platforms are
  followed off-site (ADR-0011 §7).

Audit question 3 (the homepage or a `/menu` page that prints prices and fails the page check)
is not a discovery rule. It is page-check recall, so it goes to measurement first (record §5),
not into this ADR.

## D1. A 403 moves to an alternative on another host

**Measured.** Of the 864 bot-blocked venues, 760 (88 %) have no other link in any source
(Foursquare, OSM, the November Overture release, a second Overture website, an OSM
`website:menu` tag). 104 have one. The probe (record §2) fetched all 98 distinct alternatives
with the discovery User-Agent: **10 venues** get a verified menu page with current code, 26
alternatives answer 403 too (the same CDN or brand), 35 are dead, moved or refuse robots.txt,
15 are chain location pages that link only the brand-wide menu,
and the rest have no menu. Many of the blocked "websites" are not the venue's own: Overture
gives a Groupon, eventseeker, Hyatt, Marriott, Tock or `order.online` page, while Foursquare or
OSM has the restaurant's own domain (Sugar Mama's Bakeshop, Tony's Jamaican Food, Supper
Friends). In Pflugerville, 0 of the 20 bot-blocked venues gain a menu. The Kebab Shop's OSM
`website:menu` is blocked too, and Russell's/Genuine Joe has no alternative anywhere.

**Proposal.**

1. ADR-0032 Amendment 1 decision 2 gains a trigger: **`http_403` on the homepage**, but only
   toward a candidate whose host differs from every host that answered 403 for this venue.
   The blocked host is never requested again in that attempt, and nothing about the request
   changes (User-Agent, headers, rendering). This is a different site with its own robots.txt,
   not a way past the block.
2. **An OSM `website:menu` tag** (also `menu:url`) is a menu-URL candidate for its venue,
   checked like a deep-link website (ADR-0022): the page check and place check. Like Am 1 Q1, it
   is a crawl seed only. The OSM value is never stored as a served value.
3. Provenance as Am 1 decision 4: `origin` `foursquare` / `openstreetmap`, method
   `website-<origin>`.
4. **Bot-blocked venues are labelled for a possible future workaround (owner).** No new schema:
   the failure Capture's reason (`http_403`, or `bot_challenge` from a render) is the label. The
   monthly run report's Discovery section counts the venues whose latest discovery outcome is
   bot-blocked with no verified alternative, and writes their list (`bot_blocked.csv`: venue,
   website, reason, first and last blocked date) to the run directory. This ADR builds no
   workaround and allows none. Any future one needs its own decision.

**Cost.** One more site attempt for at most ~104 venues per run.

## D2. Rendering in Pi discovery

**Measured.** In the probe's 150 random stuck `no_menu_found` sites, 39 (26 %) are
JavaScript-only (the homepage or a menu-named candidate has under 300 characters of text behind
scripts, `looks_js_only`). Catalog-wide that is about 540 of the 2,063 `no_menu_found`
websites. The laptop's rendered discovery of 2026-10-28 shows what rendering buys: 460 of the
3,122 resolved menu-URL records were verified from a render (393 platform pages for 309 venues,
67 own-site pages), from 2,339 renders. On the Pi, the P8-23 fetch measured a median 52 s per
render (24 renders per 50-URL batch), and the laptop's S6f
measurement put a render's peak at 1.79 GB PSS. The Pi's render memory has not been recorded on
its own.

**Proposal.**

1. The monthly discovery step (ADR-0030 Amendment 3) runs with `--render` under `xvfb-run`,
   like the fetch already does, keeping the per-site cap (`MAX_RENDER_CANDIDATES` = 2) and all
   ADR-0013 Amendment 2 rules (browser-read robots.txt, sub-request checks, a challenge is
   `bot_challenge`, never solved).
2. **No render budget (owner).** Every candidate that needs a render gets one, within the per-site
   cap. The run report records the render count and time, so a budget can be added later if a
   run grows too long.
3. ADR-0013 §4's Pi gate is closed by recording the first run's render success rate, median and
   peak time, and peak RAM in the run report.

**Expected.** The 540 JS-only websites need 1–2 renders each (≈ 8–16 h on the
Pi). The laptop pass's own-site yield was 67 menus from its renders. Platform pages are the
larger gain: 309 venues' platform menus were verified from a render.

## D3. Menu links that leave the website's host

**Measured** (record §4). 46 of 150 random stuck sites (31 %) link a menu- or order-named page
on another host that discovery never tries. Probe C fetched those links (194 links on 50 hosts)
and ran the page check and `address_on_page` on them:

- **A sibling subdomain of the same domain** (31 of 150, 29 of them chains): chain location pages
  (`locations.whataburger.com`, `restaurants.subway.com`, `locations.pizzahut.com`, KFC, Papa
  John's, Via 313, Denny's, IHOP) link the brand's menu on `www.<brand>.com`. Of 59 such sites
  (with probe B's chain pages), 6 pass the page check: Subway, Chipotle, Hard Rock Cafe, PJ's
  Coffee. All are the brand-wide national menu, and **none shows the venue's address**. Most of
  the rest answer 403 (dennys.com, whataburger.com), are disallowed, or are script shells.
- **Another host** (23 of 150, 13 of them chains): ordering or menu hosts outside the
  nine-platform list, such as SpotOn, `order.online`, Boons, Arryved, Incentivio, Thanx,
  Postmates, ezCater, and in Pflugerville themenustar8.com and hotplate.com. Of 21 sites, 3 pass
  the page check, and **2 show the venue's address**: Old Thousand (SpotOn) and Counter Cafe (its
  own `countercafetogo.com`). About 28 websites catalog-wide.

**Proposal.**

1. **Same site = same registrable domain, for candidate links (owner, against the agent's
   recommendation).** A homepage link to another subdomain of the website's domain (the host minus
   its first label, when that leaves at least two labels) is an own-site candidate, checked like
   any own-site page: the page check, then the place check (its other-location and chain rules,
   ADR-0025). Records stay per venue (ADR-0022), with the sibling host kept in the URL. No
   public-suffix dependency: two-label domains cover the catalog. Expected effect from the probe:
   brand-wide chain menus (6 of 59 sites), no venue-specific ones. The first run report measures
   how many reach Gold and whether any are wrong-place.
2. **Off-site menu links without a host list.** A homepage anchor whose text or path is
   menu-named (`looks_like_menu`) or says "order", and that points to another public host (not
   a sibling subdomain), is a candidate. At most `MAX_PLATFORM_CANDIDATES` (3) are tried per
   site, as for platforms. It is accepted only when the page passes the page check **and** shows
   the venue's street address (`address_on_page`, the chain guard of ADR-0015 item 5), then the
   place check. Records are keyed `<gers>|<host>` like platforms (ADR-0011 §7). The nine-host
   list stays as is. This adds a path for hosts nobody listed and adds no host to any list.
3. Social, review, news and app-store hosts never qualify: social and review hosts as today
   (`facebook.com`, `instagram.com`, `linktr.ee`, `yelp.com`), and other pages fail the page
   check anyway (the probe saw KXAN, CBS Austin, Apple and Samsung links).

**Risk.** Off-site pages bring wrong-place menus (a franchisor's page, another location). The
address requirement is the guard, and the place check still runs. The requirement costs one
probe find (Bombay Walaa Chaat's Boons page, no address).

## Owner questions

- **Q1 (D1).** Add `http_403` to Am 1's triggers toward a different host only (recommended).
  The alternative is to keep 403 as "not at all", which leaves ~10 venues.
- **Q2 (D1).** OSM `website:menu` as a crawl seed (recommended), or ignore OSM menu tags. 51
  stuck venues carry one.
- **Q3 (D2).** Render in Pi discovery with a 600-render budget (recommended), or keep discovery
  static and render only in fetch.
- **Q4 (D3.1).** Keep exact-host matching (recommended: siblings gave only brand-wide chain
  menus), or treat sibling subdomains as the same site.
- **Q5 (D3.2).** Off-site menu-named links with the address guard (recommended), or keep the
  nine-host list only.
- **Q6. Order.** #234 first, then ADR-0030 Amendment 3, then D2, D1 and D3.2 as separate build PRs
  (recommended). Each is measured on the next monthly run's report.

## Owner answers (2026-12-03)

- **Q1 (D1):** yes, `http_403` moves to an alternative on another host only, **and** bot-blocked
  venues are labelled for a possible future workaround (D1 item 4).
- **Q2 (D1):** OSM `website:menu` as a crawl seed.
- **Q3 (D2):** render in Pi discovery, **with no budget** (D2 item 2).
- **Q4 (D3.1):** **yes**, sibling subdomains count as the same site (the agent recommended no).
- **Q5 (D3.2):** off-site menu links with the address guard.
- **Q6:** #234, then ADR-0030 Amendment 3, then D2, then D1 (on top of ADR-0032 Am 1, #236),
  then D3.1 and D3.2 together. Each is its own build PR, measured on the next monthly run report.

## References

- Record: [P8-43 menu-loss levers](../reviews/2026-12-03-p8-43-menu-loss-levers.md); audit:
  [Pflugerville link audit](../reviews/2026-12-03-pflugerville-link-audit.md)
- [ADR-0010](./0010-website-and-menu-url-resolution.md) Amendment 3, [ADR-0011](./0011-provenance-endpoints-vs-identity-match-keys.md) §7,
  [ADR-0013](./0013-phase5-menu-pipeline.md) §4 and Amendment 2, [ADR-0015](./0015-menu-url-reverification.md) item 5,
  [ADR-0022](./0022-several-menu-pages-per-venue.md), [ADR-0025](./0025-menu-page-location-choice.md),
  [ADR-0030](./0030-pipeline-host-runs.md) Amendment 3, [ADR-0032](./0032-inspection-leads-and-secondary-discovery-sources.md) Amendment 1
- Bug fix: #234 (re-verification without a renderer keeps a JavaScript-only menu URL)

## Amendment 1 (2026-12-04, accepted): chain and order-flow menus

**Status:** Proposed by the agent (session P8-44). **Accepted 2026-12-04 by the owner, with
changes to Q8 and Q9** (session P8-45; see [Owner answers](#owner-answers-amendment-1-2026-12-04)).
**Not built.** It is folded into the D2 and D3 build PRs. Record:
[P8-44](../reviews/2026-12-04-p8-44-pre-scan-loss-refinement.md) §3 and §3c.

**Context.** P8-44 read the pages of 199 `no_menu_found` websites (150 random, 49 Pflugerville).
Two buckets hold almost half the loss:
- **25 % (CI 19–32 %, ~514 websites):** chain store pages whose menu sits on the brand's own
  domain.
- **17 % (CI 12–24 %, ~359 websites):** menus reachable only through an order button or
  ordering app.

**Measured** (record §3c). One Pi probe of 179 websites, discovery User-Agent, robots.txt obeyed
on every host and sub-request, 1 request/s per host, no challenge solved, read-only database:
- **Chain brands:** one store page for each of the 49 brands with ≥ 5 `no_menu_found` venues
  (685 venues), and for 20 of the 56 brands with 3–4 (188 venues).
- **Order buttons:** the 31 labelled order-only sites, plus 70 random non-chain sites (of 1,381).
- **What the probe tried:** the menu, order and iframe links a visitor would use, up to four,
  store-id links first. Static first, then a render. Page check, prices, venue name and address,
  `place-v3`.

The probe found 25 menus with prices that today's crawl misses:

| What finds it | Finds | Examples |
|---|---|---|
| **Already accepted:** D2 render + D3.1 sibling own-site | 9 | Chipotle (store page, address shown), IHOP ×2 (`StoreNumber=`), Subway (store 25297), Taco Bell (`store=`), Panera, Perky Beans, Pieous, Applebee's (`storenumber=80001`, probably a default store) |
| **Already accepted:** D3.2 off-site link with the address | 5 | Tadashi and Bamboo Garden (MealKeyway), Feral Pizza (Square), Ike's (orderexperience), Dosa Labs (order.online) |
| **New:** render the homepage when it shows no menu link | 6 | Go Crawfish, Cowbells, Buffet King, The Table (Canva), Barrio, Lil Nonna's |
| **New:** the venue's name instead of its address, on its own off-site order link | 5 | Special Noodle (bestfoodtoday, 228 prices), Afuga (Cash App), Counter Cafe, Lamppost (Square), Baskin Robbins (its DoorDash store) |

- **Other finds:** 2 more were found by today's static crawl (counted in record §3). The place
  check rejected 3 menus of another location, e.g. Michi Ramen's Spicewood store for its North
  Lamar venue.
- **Static 403, browser 200:** 5 of the 25 came after our static client got `403`: IHOP ×2,
  Perky Beans, Dosa Labs, Baskin Robbins. The browser was served, with the same User-Agent and no
  challenge. See Q9.

**Out of reach under the standing rules:**
- **robots.txt refuses the menu or order page:** 29 of the 179 sites, 11 of the 49 big brands.
  Wingstop, Little Caesars, Pizza Hut, KFC, Krispy Krunchy, Papa John's, Waffle House, Papa
  Murphy's, Marble Slab: about 170 venues.
- **Items only after clicking category tiles or choosing a location:** Whataburger, Burger
  King, Jack in the Box.
- **Brand menus without prices:** Domino's, Five Guys, Raising Cane's, MOD, Wendy's, Church's,
  Tacodeli, Via 313: 9 of 49 big brands.
- **Pages that need clicks** are out of reach because discovery never clicks. **Challenge pages**
  (5 renders) are recorded as `bot_challenge` and never solved.

**Proposal.**

1. **Render the website page when the static homepage shows no menu or order link** (fewer than
   two candidate links), not only when it looks JavaScript-only (D2). The rendered page is
   page-checked as the website (ADR-0026), and its links feed the crawl. Non-chain websites:
   5 of 70, about **99 websites (CI 43–216)**. Step 1 measured almost nothing here because it
   rendered only pages that looked JavaScript-only. These pages carry static text but build their
   menu links in script.
2. **Off-site links from the venue's own homepage: the venue's name is a guard too (D3.2).** Today
   the page must show the street address. Proposed: the address **or** every distinctive token of
   the venue's name (generic words like "restaurant" or "Austin" dropped). `place-v3` still runs
   and rejects another location's page; the link must still come from the venue's own website.
   This adds 5 of the 25 finds, about **20–35 websites** catalog-wide (the name-only finds come
   from the labelled and chain-mid sets, so the CI is wide).
3. **Candidate order for D3.1/D3.2 (agent decision inside D3).** Links carrying a store id
   (`store=`, `StoreNumber=`, `unitNum=`, `/restaurant/<n>`) are tried first. Candidates are tried
   until one passes the page check **and** the place check, up to the existing cap. Today the
   first page-check pass ends the search, which keeps another location's menu.

**Expected (catalog, websites unless noted).**
- **Already-accepted D2 + D3 builds:** about 50–60 chain venues (Chipotle 32, Subway 7,
  Panera 9, Taco Bell 4; Applebee's 5 if its store page is real), plus ~39 non-chain websites
  through off-site order links with the address (2 of 70, CI 11–136).
- **Items 1–2:** about 120–135 more.
- **With Q9 as "render after a 403":** +IHOP 12, Perky Beans 3, Baskin Robbins 5 and ~1 in 70
  non-chain sites.
- **Together:** roughly **230–270 websites**, about twice the full scan's static yield (~128,
  record §3).

**Owner questions.**

- **Q7.** Render the homepage when it shows no menu link, not only when it looks JavaScript-only
  (recommended), or keep D2's trigger.
- **Q8.** The venue's name as an alternative to the address on its own off-site order link
  (recommended, with `place-v3` kept), or address only (D3.2 as accepted).
- **Q9.** When the static client gets `403` and the browser is served, with no challenge and the
  same User-Agent:
  - **Recommended:** treat the `403` as a refusal (bot-blocked, labelled per D1 item 4) and
    don't render. This costs IHOP, Perky Beans, Baskin Robbins and Dosa Labs: ~20 venues.
  - **Alternative:** render it, since nothing is solved.
- **Q10. Order.** Fold items 1–3 into the D2 and D3 build PRs already scheduled (recommended), or
  a separate PR after D3.

### Owner answers (Amendment 1, 2026-12-04)

- **Q7: render the homepage** when the static homepage shows no menu or order link (item 1, as
  recommended).
- **Q8: the name or the address, matched on stripped, normalised text, computed cheaply**
  (item 2, as recommended, with the owner's matching rule). For the build:
  - The page text is normalised **once per page**: tags, scripts and styles dropped, casefolded,
    accents and punctuation stripped, whitespace collapsed, into one token stream. It builds on
    the tokenizer `address_on_page` already uses (`_ordered_tokens` in
    `apps/discovery/menu_url.py`: lowercase, split on punctuation) and adds accent folding.
  - The venue's name is normalised the same way once per venue, and its generic words
    ("restaurant", "cafe", "grill", "austin", "tx", "the", …) are dropped.
  - The guard passes when the street address matches (`address_on_page`), **or** every remaining
    name token appears in the page's token set. A name left with no distinctive token passes
    only on the address.
  - Set lookups only: linear in the page's length, with no fuzzy or pairwise string distance.
    `place-v3` still runs after the guard.
- **Q9: render after a `403`** (the alternative, against the agent's recommendation). When the
  static client gets `403` on a page discovery would fetch, the page is rendered once with the
  same User-Agent under every ADR-0013 Amendment 2 rule: browser-read robots.txt, sub-request
  checks, and a challenge recorded as `bot_challenge` and never solved. **Agent decisions inside
  Q9:**
  - If the render is served and verifies, the menu is kept like any rendered find. The site is
    not labelled bot-blocked.
  - If the render also gets `403` or a challenge, the site is bot-blocked: D1 applies (the move
    to an alternative on another host, and the `bot_blocked.csv` label).
  - **Cost:** about one render per `403` site. 679 websites end at `http_403` today, about 1.5 h
    of renders at the probe's median of 8 s.
  - **Expected:** IHOP 12, Perky Beans 3 and Baskin Robbins 5 venues, plus Dosa Labs and about
    1 in 70 non-chain sites (record §3c).
- **Q10: fold items 1–3 and Q9 into the D2 and D3 build PRs** (as recommended). The order stays
  ADR-0030 Amendment 3 → D2 (with item 1 and Q9) → D1 → D3 (with items 2–3).

**Note (2026-12-06, P8-50).** ADR-0010 Amendment 5 (a moved website) was built before D3, with
the owner's leave. It built item 2's matcher to the Q8 rule (`name_on_page` in
`apps/discovery/menu_url.py`) and Q4's sibling rule (`same_domain`) for its own guard; D3.1 and
D3.2 reuse both rather than adding another.

**Note (2026-12-07, P8-51).** D1 item 4 left any workaround for bot-blocked websites to its own
decision. [ADR-0035](./0035-declared-crawler-identity.md) (proposed, not accepted) is that decision
for Cloudflare: a declared, verifiable identity (Verified bot by Web Bot Auth), experimental and off
by default, with no change to the User-Agent's honesty, robots.txt or pacing. The
[P8-51 record](../reviews/2026-12-07-p8-51-blocked-websites.md) §4 and §6 also propose two small
items for the D3 build: order-page platform links under the chain rule, and `rank_by_address`
reading host labels. They also propose a one-time re-discovery of venues whose saved page yields
no priced rows. Owner questions Q2–Q3 there.
