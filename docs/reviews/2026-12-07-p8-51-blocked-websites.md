# P8-51: venues behind a blocked website: the census, Russell's / Genuine Joe, honest identity

**Session:** P8-51, 2026-12-06/07. **Read-only throughout.** The investigation ran on the
Orange Pi:
- SQL against the master `helios_work` with `default_transaction_read_only=on`;
- the site cache read inside throwaway worker containers;
- two small live probes through `SiteFetcher`/`BrowserRenderer` (discovery User-Agent,
  robots.txt, 1 request/s per host, a private cache `var/p8-51/cache`).

The laptop only wrote this record and [ADR-0035](../adr/0035-declared-crawler-identity.md). Nothing
was written to any database, registered or published. Scripts and outputs: `var/p8-51/` on the Pi.

**Follows:** [P8-43](./2026-12-03-p8-43-menu-loss-levers.md) §2 (864 bot-blocked venues),
[ADR-0033](../adr/0033-discovery-recall-levers.md) D1/D3 and Amendment 1, the P8-50 facts on venue
12618.

## 1. Summary

| Question | Finding | Proposal |
|---|---|---|
| **Census** (§2) | 1,242 current venues' websites end at a 403/429 refusal. **629 websites refuse through Cloudflare:** 495 challenge, 134 block page. 637 of their venues have no other website and no menu. Akamai 95, DataDome 47, Vercel 24, other 136. **26 "403s" are our ISP's Safe Browsing page**, not the site. | ADR-0035 (identity). Label the ISP pages apart (Q4). |
| **2a. Duplicates** (§3) | 12618/22194 are 853 m apart with different names; dedupe needs the same name fingerprint within 50 m. A "same website + same street" rule fires on 29 pairs catalog-wide and mixes moves with distinct businesses. Merging gains no menu. | No rule. A review list (Q5). |
| **2b. Store by location** (§4) | Already built for homepage links (ADR-0015 item 5). Russell's four stores are on `/online-order`, not the homepage. Live sample: 0 of 54 order pages add a platform link (CI 0–6.6 %). `rank_by_address` ignores Square's subdomain slug. | Belongs in ADR-0033 D3 (order-flow), two small items (Q2). |
| **2c. Brand site → unlinked venue** (§5) | Name containment: 1,437 no-menu venues get a candidate site; in a sample of 45, 10 are the same business (22 %, CI 13–36 %). The parenthetical form fires on 4 venues; 1 is right (Russell's). | Too loose; not proposed. |
| **2d. Weak own-site menus** (§6) | Platform pages are already tried beside own-site pages. **The real block is reuse.** A venue whose saved page keeps re-verifying is never re-discovered: 1,527 venues hold a menu URL and have 0 Gold rows, and 656 of those pages were fetched fine. Re-running today's rules on a sample gains 1 of 97 venues. | One-time re-run list with the D3 build (Q3). |
| **Russell's end to end** (§7) | Hancock (12840) gets its Square store (103 prices, address shown) only with 2b + 2d. Anderson (12618) has no route but its blocked website. 22194 is probably a stale duplicate. | Through Q2/Q3 and ADR-0035. No per-venue entry. |
| **Identity** (§8) | Cloudflare's only route for a dynamic residential IP is a Verified bot by Web Bot Auth. It needs registration, an Ed25519 key, a hosted key directory and a public bot page. What it lifts is mostly undocumented, and an owner's own rule still blocks. | **ADR-0035 proposed, STOP** (Q1, Q6–Q10). |

## 2. Census: who refuses us, and how

**Method** (`var/p8-51/census.py`). For each of the 12,594 current venues:
- the CLI's own venue iterator and website trial order (`iter_venues_to_resolve`,
  `_website_candidates`), and each website's latest `menu-url-discovery` Capture;
- for a `4xx`/`5xx` verdict, the cached homepage body (and robots.txt) from `var/site-cache`,
  classified by its page: title first, then vendor markers;
- the response headers aren't cached.

Gold rows are counted per venue over `gold.current_menu`, for the Establishment or its
Organization. "Held" means a resolved menu-URL record.

**Latest verdicts that refuse** (`403`, `429`, `406`, `401`, `503`): 1,242 venues. (`404` 295,
`409` 23 and the `52x`/`530` Cloudflare origin errors are dead or broken sites, left out.)

| Page served | Websites | Hosts | Venues | …no other website | …and no menu |
|---|---:|---:|---:|---:|---:|
| Cloudflare challenge: "Just a moment…" 485, "Checking your browser" 2, branded "Security Check … Ray ID" (Texas Roadhouse 6, Five Guys 1), "Security Verification" 1 | 495 | 349 | 692 | 584 | 522 |
| Cloudflare block: "Attention Required! … Sorry, you have been blocked" | 134 | 50 | 164 | 115 | 115 |
| Akamai "Access Denied … Reference #" | 95 | 15 | 103 | 38 | 38 |
| DataDome (Jersey Mike's 31, Panda Express 11, Etsy, SeatGeek, Forbes, Sugarfina) | 47 | 6 | 70 | 56 | 56 |
| Vercel Security Checkpoint (`429`) | 24 | 20 | 25 | 20 | 13 |
| The site's own 403 page (nginx/Apache, Hilton, parked, Softaculous, …) | 98 | 82 | 118 | 97 | 69 |
| `mod_security` (`406`) | 17 | 14 | 21 | 20 | 20 |
| Groupon's own "Access Restricted" (on Cloudflare) | 12 | 1 | 12 | 9 | 9 |
| Cloudflare-served other 403 / CloudFront | 9 | 8 | 11 | 10 | 8 |
| **Optimum Safe Browsing**: the Pi's ISP, not the site | 26 | 24 | 29 | 27 | 27 |

(A venue with two refused websites counts in each row.) Venues with no other website: 973; and no
menu: 874.

- **Cloudflare is two-thirds of it:** 629 websites, 856 venues, **637 with no other website and no
  menu**. Chains are a large part: Dairy Queen alone is 50 of the 164 block-page venues; P. Terry's
  25, Mr. Gatti's 21, Krispy Krunchy 17, Amy's 17, Reef 16 and CAVA 13 are challenges. Without
  hosts that carry 3+ venues, 33 block-page and 276 challenge venues have no other website and no
  menu.
- **robots.txt:**
  - **Block pages:** 81 of the 134 sites block robots.txt too (a host-wide rule); 53 serve it.
  - **Challenge pages:** 274 of the 495 sites serve robots.txt with `200` while challenging the
    homepage. That fits Cloudflare's bot detection better than an owner's host-wide rule. It is a
    hint, not proof.
- **The ISP finding.** All 26 are plain `http://` websites (620 Cafe & Bakery, Bribery Bakery,
  Chez Nous, Julie's Noodles, Taqueria Arandas, …). The body is "Optimum Safe Browsing: Security
  threat detected", a page the ISP injects into unencrypted traffic to domains it flags. The site
  never answered us. These are probably lapsed or compromised domains.
  - Discovery records them as `failed/http_403`, so ADR-0033 D1's `bot_blocked.csv` would list
    them as bot-blocked. Q4.
  - Turning the filter off is not proposed: it would mean fetching pages a security service flags.
- **Alternatives:** 269 refused venues have another website candidate. 285 of those candidates
  were never tried, because a 403 doesn't fall back today; ADR-0033 D1 (accepted, not built)
  tries them.
- **Dates:** every Cloudflare verdict is from the December scan (12-05).

## 3. Lever 2a: duplicate venues (12618 vs 22194)

**The pair** (Overture, latest release 2026-11-18; both `open`):

| Venue | Overture | Name | Address | Confidence | Website |
|---|---|---|---|---|---|
| 12618 | `db648a48…` | Genuine Joe Coffeehouse (russell's Bakery) | 2525 W Anderson Ln # 275, 78757-1180 | 0.95 | `https://genuinejoecoffee.com` |
| 22194 | `15376386…` | Genuine Joe Coffee | 2001 W Anderson Ln, 78757-1219 | 0.99 | `http://genuinejoecoffee.com/` |

They are 853 m apart.

**Why identity didn't merge them.** ADR-0009 owner decision 7 merges only on an equal name
fingerprint within 50 m. Both conditions fail. No other rule applies:
- ADR-0012's lifecycle closes a venue only when Overture marks it closed or drops it for 3
  releases, and Overture keeps both open;
- the website is never a match key (ADR-0009 hazard, ADR-0010 §4).

**A candidate rule, measured** (`var/p8-51/venues.jsonl`): the same Overture website (host and
path), the same street name (house number, unit and direction stripped, suffix normalised), a
different house number, and ≤ 2 km apart. **29 pairs fire.**

| Site shared by | Pairs | Reading (agent's, unverified) |
|---|---:|---|
| 2 venues | 10 | **Plausible move or duplicate:** Genuine Joe, Casa Colombia (1614 → 2409 E 7th), Emerald Point (5739/5973 Hiline), Kiin Di, Fry Baby, Monument Cafe. **Distinct businesses:** Rosita's restaurant vs its truck, Guero's vs Guero's Oak Garden, Hotel Vegas vs Volstead, a trailer park vs its coffee trailer. |
| 3–5 venues | 14 | La Barbecue ×3 (a move, 1906 → 2401 E Cesar Chavez, plus Schipani's Deli in the same lot), Oasis ×3 (one complex), Vegan Nom, Via 313 (two real locations), Lick, Shogun, Lil Mama's |
| 6+ venues | 5 | Flores ×2, Hat Creek, Domino's (two stores), Veracruz |

- **Precision is low.** Roughly 10 of 29 look like the same business at an old address. The rest
  are distinct venues in one complex, or separate locations. Moves can't be told from second
  locations by these fields: ADR-0025 D2 found the same, 10 moves vs 16 other locations.
- **No menu yield:** merging 12618 and 22194 leaves one venue behind the same blocked site.

**Proposal:** no automatic merge. Q5 asks whether the 29 pairs (or the 10 two-venue ones) go to a
human review list, like the ADR-0032 leads review. A merge is a lifecycle decision (ADR-0012),
not a discovery rule.

## 4. Lever 2b: choosing a store by location

**What already exists.** ADR-0015 item 5 and ADR-0010 Amendment 3 (`discover_menu_url`,
`apps/discovery/web_client.py`) handle a homepage that links several venue pages on one ordering
platform:
- up to `MAX_CHAIN_CANDIDATES` (3) pages are fetched, ranked by `rank_by_address`;
- a page is kept only when exactly one passes the page check **and** shows the venue's street
  address (`address_on_page`); otherwise the platform yields `PlatformAmbiguous`.

Platform pages are tried **whether or not** an own-site menu verified. This is the rule the brief
describes, built already, but only for links on the **homepage**.

**The Russell's live probe** (`var/p8-51/russ_probe.py`, 2026-12-07):

| Page | What it links / shows |
|---|---|
| `russellsbakery.com/` | One Square store: `russells-bakery-cake-pie.square.site/s/order`. As a single link it would be taken without an address check, but it fails the page check (9 prices). Own-site `/drinks` and `/lunch` verify, from the sitemap. |
| `russellsbakery.com/online-order` | All four stores: `russells-bakery-coffee-hancock`, `russellsbakeryanderson`, `russells-bakery-coffee-2222`, `russells-bakery-cake-pie` (`.square.site/s/order`) |
| Hancock store | Page check passes after a render, **103 prices**, shows "3339 Hancock Dr" → `address_on_page` true for 12840 only |
| Anderson store | Page check passes (render), 52 prices, `address_on_page` true for 12618 only |
| 2222 store | Page check passes, 88 prices, matches no catalog venue's address |
| Cake & pie store | Page check fails (9 prices). It also shows 3339 Hancock Dr (pickup there). |

The probe also showed:
- **The name guard can't choose a store.** `name_on_page("Russell's Bakery & Coffee Bar")` is
  true on every Russell's store. Only the address tells the locations apart.
- **`rank_by_address` reads only the URL path.** Square puts the store slug in the subdomain
  (`…-hancock.square.site/s/order`), so all four rank equally and the cap of 3 is filled in page
  order. Hancock happens to be first; a fourth-listed store would never be fetched.

**Catalog-wide sample** (`var/p8-51/order_probe.py`, live, 2026-12-07).
- **Population:** 460 websites (635 venues) whose venues hold a fetched own-site menu page, no
  platform page, and 0 Gold rows, i.e. the venues like Hancock.
- **Sample:** 60 websites, seed 51; 54 homepages answered, 97 venues.
- **Today's rule:** platform links from the homepage only.
- **Extended rule:** also platform links on up to two own-site pages the homepage links with an
  "order / ordering / pickup / takeout / delivery" word; `rank_by_address` over path **and** host
  labels; cap 6. `place-v3` was not applied (no database in the probe).

| | Sites / venues |
|---|---|
| Homepage links an own-site order page | 18 sites |
| …whose order page adds a platform link the homepage lacks | **0** (CI 0–6.6 % of sites) |
| Homepage links platform pages | 14 sites |
| Venue gets a platform page, today's rule | 1 venue (Winston's, a DoorDash store, 9 prices, no address) |
| Venue gets a platform page, extended rule | the same 1 |
| `PlatformAmbiguous` (several links, none passes check + address) | 9 venues, all Toast chains (Pho Thai Son, Fly Rite, Interstellar, Austin Rotisserie, JuiceLand Domain) |

**Reading.** Russell's is rare: no other sampled site hides its stores one page down.
- **Order flows:** ADR-0033 Amendment 1 already sized order-button-only menus (17 % of
  `no_menu_found` websites) for the D3 build, and its probe already followed "the menu, order and
  iframe links a visitor would use". Lever 2b is that question, so **it belongs in D3**, not in a
  new rule.
- **The Toast ambiguities:** Toast chain pages didn't pass the page check in a static or rendered
  fetch here, so nothing could be matched. The probe didn't record why (challenge or script
  shell); D2/D3's run report will.

**Proposal (Q2), folded into the D3 build:**
1. A platform link found on an own-site order page the homepage links is a candidate, under the
   same chain rule (exactly one page passes and shows the address).
2. `rank_by_address` also reads the host's labels, so a store slug in a subdomain ranks.

Expected: Hancock, plus a few sites catalog-wide (the 0/54 sample bounds it at about 30 of 460).

## 5. Lever 2c: a brand site reaching a venue it isn't linked to

Venue 12618's name contains "russell's Bakery", and russellsbakery.com (venue 12840's site) lists
the Anderson store, which shows 12618's address. Two general forms were measured on the catalog
(`name_tokens` as `name_on_page` uses them, generic words dropped):

| Form | Candidates | Same business (sample) |
|---|---|---|
| **Containment.** A no-menu venue's distinctive name tokens strictly contain another venue's, and that venue has a usable website on another host. | 1,437 venues (860 with no usable website of their own); 1,257 of the brand names are one token | **10 of 45** (22 %, CI 13–36 %): Chipotle ×3, Papa Murphy's, Pizza Hut, Peaches Coffee, Carmela's, Casa Garcia's, La Tapatia, Nawabi Hyderabad House. The rest are generic tokens, e.g. "sushi" → nysushihouse.com, "little" → littletexas.jp, "south" → twinpeaksrestaurant.com, "round rock" → roundrockcafe.com. |
| **Parenthetical.** The text in "X (Y)" equals another venue's whole name. | **4 venues** | **1 of 4:** Russell's. Wrong: "(512) Brewing" → a bakery, "Arepitas (Round Rock)" → Round Rock Cafe, "Ojos Locos (South Austin, TX)" → Twin Peaks. |

- **The address guard would stop most wrong pairs.** An unrelated site rarely prints the venue's
  street address.
- **Cost:** the containment form adds a crawl of up to 1,437 unrelated sites per run, and its true
  pairs are mostly chains that D3 already reaches through their own sites. The parenthetical form
  reaches one venue.
- **Not proposed.** Russell's Anderson store stays reachable only if a source links it (§7).

## 6. Lever 2d: weak own-site menus

**The brief's premise doesn't hold in discovery.** An own-site page doesn't stop the platform step:
`discover_menu_url` tries the homepage's platform links whatever the own-site result (§4).

**What does stop it is reuse** (`url_pipeline._resolve_with_website`, the `menu_urls_reused` branch).
When a venue holds a resolved menu URL that re-verifies, the menu step returns before discovery.
The homepage, its platform links and any new rule are never looked at again until a re-check
fails. A re-check is every 90 days (`REVERIFY_WINDOW`), and it re-checks only the saved URL.
- russellsbakery.com's last discovery Capture is **2026-10-28**, when `/lunch` was saved.
- The December scan reused it.

**Size** (`var/p8-51/weak.py`, read-only): 2,727 venues hold a resolved menu URL, and **1,527 of
them have 0 Gold rows**. Of those 1,527:

| Saved page state | Venues |
|---|---:|
| Fetched fine (`menu-page` succeeded), still no Gold rows: priceless pages like `/lunch`, or nothing extracted | 656 |
| Not fetched yet (mostly December-scan finds; the 12-10 run fetches them) | 606 |
| Fetch failed | 265 |
| (hold a platform page among them) | 111 |

**Yield of re-running discovery for them today** (the §4 sample is exactly these venues): 1 of 97
(CI 0.2–5.6 %), Winston's 9-price DoorDash store. Today's rules found almost everything they
could on 10-28.

**Why it still matters.** Every accepted, unbuilt discovery lever (ADR-0033 D1, D2, D3 and
Amendment 1, ADR-0010 Amendment 5) reaches only venues that are re-discovered. The 656 fetched,
priceless venues will never be.

**Proposal (Q3):** no standing rule now. When D3 is built, its first run adds these venues
(`--venues FILE --ignore-cooldown`) through a one-time re-discovery that doesn't stop at a reused
page. The run report measures the yield; a standing trigger ("held pages produce no priced Gold
rows after extraction") is decided from that.

## 7. The Russell's case end to end

| Venue | Today | What would change it |
|---|---|---|
| **12840** Russell's Bakery & Coffee Bar, 3339 Hancock Dr | Holds `russellsbakery.com/lunch` (10-28; one "add $1"), 0 Gold rows. Discovery frozen by reuse. | §6 one-time re-discovery **and** §4 item 1 (order-page platform links) → the Hancock Square store: 103 prices, address shown, unique by address. |
| **12618** Genuine Joe Coffeehouse (russell's Bakery), 2525 W Anderson Ln # 275 | Only website `genuinejoecoffee.com`: Cloudflare **block page** on every Capture (10-01, 10-21, 12-05; robots.txt too). No secondary website. | (a) ADR-0035, if the block is Cloudflare's managed detection and not the owner's rule (unknowable until registered); (b) a future Overture, Foursquare or OSM record linking russellsbakery.com, after which ADR-0033 D1 + §4 pick the Anderson store by address; (c) the §5 rule, not proposed. |
| **22194** Genuine Joe Coffee, 2001 W Anderson Ln | Same blocked website. Probably the café's old address (Overture `open`, conf 0.99). | A human lifecycle decision (Q5). No rule. |
| 13491 Russell's Bistro | Closed, not current. | — |

The "2222" store matches no catalog venue's address, so no venue gains it. No venue-specific
entry or registry override was considered.

## 8. Honest crawler identity (Cloudflare)

Full text with sources: [ADR-0035](../adr/0035-declared-crawler-identity.md). In short:
- **One program.** Cloudflare's **Verified bots** program now includes signed agents ("As of July
  1, 2026 … Direct versus Intermediary access"). A bot qualifies by declaring itself
  deterministically (a Web Bot Auth signature, or an IP list or reverse DNS) and obeying robots.txt
  at reasonable rates. Bots are submitted through BotBase.
- **IP validation is impossible here:** it needs a fixed IP set used solely by the bot, and the
  Pi has one dynamic household IP.
- **Web Bot Auth** (RFC 9421 signatures) needs:
  - an Ed25519 key;
  - a JWKS directory at `/.well-known/http-message-signatures-directory`;
  - three request headers;
  - **registration**, before which signatures earn nothing.
- **What it lifts is mostly undocumented:**
  - Bot Fight Mode can't be bypassed with custom rules, and its page doesn't say whether Verified
    bots are exempt.
  - Super Bot Fight Mode has a separate Verified-bots action with an unstated default.
  - The docs say Verified bots were historically excluded from default bot configurations.
  - **An owner's own WAF rule still blocks** unless it references `cf.client.bot` or a category.
  - The managed challenge, "I'm Under Attack" and AI-crawler blocking aren't documented for
    non-AI Verified bots.
- **Share of §2.** Between 0 and the 637 Cloudflare venues with no other website and no menu.
  Unmeasurable before registration, and no other probing is allowed. Two hints that some refusals
  are automated detection: the robots.txt-served challenge sites (274), and P8-44's
  static-403/browser-200 sites. Akamai, DataDome, Vercel and own-403 sites (about 300) are out of
  any Cloudflare route.
- **Process caveat.** The research was read through a summarising fetcher. ADR-0035 marks what the
  pages don't state, and its quotes should be re-read before any registration.

## 9. Process notes

- P8-50's moved-websites run (`p850-moved`) was running on the Pi during the §4 probe.
  - Each process paces its own hosts, so a host both reached could have seen two requests in one
    second.
  - Afterwards the probe's 56 hosts were compared with the 568 hosts in P8-50's venue map. They
    share one host, **toasttab.com**, a shared platform. The probe fetched a few Toast pages
    there; whether any landed within a second of P8-50's wasn't checked.
  - Future probes on the Pi should not overlap a run, or should share its host state.
- The Pi's worker image is `82a1b00` (pre-P8-50), so the census used `getattr` for the venue name.
  Names in §3 and §5 come from the Overture payloads.

## 10. Owner questions

1. **ADR-0035 (identity).** Apply to Cloudflare's Verified bots program via Web Bot Auth, Stage 0
   only (bot page + BotBase submission, no code)? Recommended: yes. The alternative is to wait
   until D1–D3 are built and re-size.
2. **2b into D3.** Fold the two items of §4 (order-page platform links under the chain rule;
   `rank_by_address` reads host labels) into the ADR-0033 D3 build? Recommended: yes. The
   alternative is nothing (Hancock stays without a menu).
3. **2d.** A one-time re-discovery of the 656 fetched-but-priceless venues with the D3 build's
   first run, measured before any standing trigger? Recommended: yes.
4. **ISP filter.** Record Optimum Safe Browsing pages under their own failure reason (for example
   `isp_filtered`, from the body) so `bot_blocked.csv` (ADR-0033 D1 item 4) doesn't list them as
   site refusals? Recommended: yes, inside the D1 build. Turning the filter off is not proposed.
5. **2a duplicates.** Put the 29 same-website, same-street pairs (or the 10 two-venue ones,
   Genuine Joe among them) on a human review list for lifecycle decisions? Recommended: the 10, as
   a list in this record's follow-up, no rule.
6. **ADR-0035 Q2–Q6** (bot page and key directory on firsthelios.com, key custody on the Pi, the
   `cryptography` dependency, the public contact address, the category) apply only if Q1 is yes.
