# P8-44 · Before the full discovery scan: rendering on the Pi, robots.txt, and the `no_menu_found` loss (2026-12-04)

**Questions (owner, 2026-12-03/04).** Before the full discovery scan of the ~5,200 stuck
websites ([P8-43](./2026-12-03-p8-43-menu-loss-levers.md) L1):

1. Does rendering work on the Pi, next to the resident `llama-server`? (This closes
   [ADR-0013](../adr/0013-phase5-menu-pipeline.md) §4's Pi gate for discovery.)
2. Why do 639 websites end at `skipped/robots_unavailable`, and what does "unavailable grants
   permission" (RFC 9309 §2.3.1.4) buy?
3. Refine P8-43's `no_menu_found` loss rate: what is behind the 2,068 websites, by reading their
   pages.

Rules: read-only databases (`default_transaction_read_only=on`); renders only on the Pi; the
discovery User-Agent, robots.txt obeyed on every host and sub-request, 1 request/s per host,
fewer than 200 sites per probe; no challenge solved; universal rules only, no manual entries.

**Short answer.**

- **Rendering on the Pi works and is safe.** 278 renders, none crashed, timed out or hit a
  challenge. Peak memory (browser, Python and Xvfb, PSS) was 1.7 GB (2.1 GB in the later 312-render probe), the
  host never fell below 24.7 GB available, swap stayed at 59 MB, and `llama-server` kept its
  4.44 GiB throughout. A median render took 7–8 s.
- **But today's render rule finds almost nothing.** On 150 JavaScript-only stuck sites,
  `--render` adds 1 menu (0.7 %) to the 8 that a static retry already finds. Discovery renders
  only the guessed `/menu` candidates of a page that looks JavaScript-only. Rendering pays where
  the homepage itself carries the menu links in script (§3c, ADR-0033 Amendment 1 Q7).
- **robots_unavailable:** half the sites (49 %) have a robots.txt that redirects to another
  host, because the website moved. The 30-day rule (ADR-0010 Amendment 4, PR #238) opens
  68 of 199 sampled sites, but only 1 verifies a menu: about **3 websites** catalog-wide.
  Following a moved website behind a guard (Amendment 5) finds 5 of 92: about **16**.
- **no_menu_found, refined:** the full scan's static retry should find menus for **6.2 % (CI
  3.3–11.3 %), about 128 websites (69–233)**. The two biggest buckets are chain store pages whose
  menu sits on the brand's domain (25 %) and menus behind an order button (17 %).
- **Chain and order-link probe (179 sites):** 25 menus with prices that today's crawl misses.
  The accepted D2/D3 builds plus ADR-0033 Amendment 1 would add **roughly 230–270 websites**,
  about twice the scan's static yield.
- **Go/no-go: GO.** Static plus render costs about 24 s per site, about **34 h** for the 5,246
  websites on the Pi. It fits before the 2026-12-10 18:00 UTC monthly timer if it starts by
  2026-12-08 12:00 UTC. The yield is the static yield (§5). **Owner (2026-12-04): GO, static
  plus `--render`.**

## Data and method

- **Pi host.** Deployed at main `2452604` (backup `~/helios-backups/deploy-2452604`). Probes ran
  in the worker container under `xvfb-run`, with `SiteFetcher` and `BrowserRenderer` exactly as
  `resolve_urls --render` uses them, and `classifier-v2+v3`. The master `helios_work` was opened
  read-only (`PGOPTIONS=-c default_transaction_read_only=on`, checked before anything else). No
  database was written.
- **Catalog (Pi funnel, `cat.sql` → `funnel.py`).** 9,996 current, not-closed venues (267 in
  Pflugerville). 5,937 have a website and no menu URL: **5,246 distinct websites**. Of them,
  2,374 venues (2,068 websites) end at `failed/no_menu_found` and 732 venues (639 websites) at
  `skipped/robots_unavailable`. Table in §4.
- **Step 1 sample (`probe.py`, `out.jsonl`, 245 sites).**
  - **Set 1:** 150 `no_menu_found` websites that look JavaScript-only (`looks_js_only`).
  - **Set 2:** 150 fresh random `no_menu_found` websites (seed `20261203`) plus 49 in
    Pflugerville. 104 sites are in both sets.
  - **Per site:** a static `discover_menu_attempt` (hubs on, ADR-0032 Am 1 secondary websites,
    `place-v3` on every verified page), then the same with the real renderer (static fetches
    from the cache), then a counterfactual render of the homepage. Every render logs its
    seconds, outcome, page check and a memory sample.
  - **Host log:** every 30 s, `host.log` (to the end of step 1) and `host4.log` (to the end of
    step 3c).
  - **Render controls:** `diag_render.py` → `diag.json`.
- **Step 2 sample (`robots_out.jsonl`, `an2.py`).** 199 of the 639 `robots_unavailable` websites
  (732 venues), seeded. robots.txt and the homepage were re-fetched and the failure classified.
  Then a discovery run under the 30-day rule as built in #238. The off-site redirects were
  followed in `offsite_home.jsonl`, and the moved websites crawled in `moved_out.jsonl`.
- **Step 3 loss split (`an3.py`, `an3b.py`, `dossier/`).** The 199 set-2 sites:
  - **Mechanical labels:** 32 sites, where the probe itself settles the bucket (a find, a PDF,
    a site failure).
  - **Read:** the cached and rendered text of the rest. 135 read in all: the whole
    **105-site signal census** (pages with prices, menu words or menu links) and **30 of the 62
    no-signal sites**, drawn at random.
  - **Weights:** each read no-signal site counts **2.067** (62/30). 32 no-signal sites were not
    read and weigh 0.
  - **Evidence:** every label carries a quote from the page.
- **Step 3c chain/order probe (`mksample4.py`, `probe4.py`, `out4.jsonl`, `an4b.py`–`an4d.py`).**
  179 websites. Details in §3c.
- **Reproduce.** Every number below is printed by the scripts in `var/p8-44/` in the main
  checkout (`python3 an1.py out.jsonl`, `an2.py robots_out.jsonl`,
  `an3b.py out.jsonl dossier <csv>`, `an4b.py out4.jsonl sample4.json`,
  `an4c.py out4.jsonl sample4.json`, `an4d.py out4.jsonl`). The probe outputs stay there.
  Per-site labels and evidence:
  [`2026-12-04-p8-44-no-menu-found-sites.csv`](./2026-12-04-p8-44-no-menu-found-sites.csv)
  (`an3b.py`'s output; pre-commit normalised its CRLF line endings).

## 1. Rendering on the Pi (step 1)

| | Discovery renders (guessed candidates) | Homepage renders (counterfactual) | Both |
|---|---|---|---|
| Renders | 168 | 110 | **278** |
| Rendered | 133 (79 %) | 96 (87 %) | 229 |
| Refused by policy | 35 | 14 | 49 |
| …`redirect_refused` (the guess redirects off-site) | 25 | 11 | 36 |
| …`robots_unavailable` (browser-read robots.txt) | 5 | 1 | 6 |
| …`too_large` | 3 | 2 | 5 |
| …`http_404` | 2 | 0 | 2 |
| Crash, render timeout, challenge | 0 | 0 | **0** |
| Seconds: median / p90 / max | 7.3 / 30.6 / 77.9 | 8.1 / 20.6 / 78.4 | |
| Rendered pages that pass the page check | 3 | 1 | |
| …empty (< 300 chars) / still JS-only / with prices | 22 / 33 / 25 | 20 / 22 / 13 | |

**Memory and host** (in-process samples at each render; `host.log` every 30 s, 04:45–06:48 UTC):

| Measure | Step 1 (278 renders) | Step 3c (312 renders) |
|---|---|---|
| Peak Chromium PSS | 1,370 MB | 1,618 MB |
| Peak Python PSS | 324 MB | 478 MB |
| Peak Xvfb PSS | 73 MB | 73 MB |
| Peak total PSS | **1,704 MB** | **2,105 MB** |
| Lowest host available (in-process) | 25,097 MB | 24,686 MB |
| Host available, `host.log` / `host4.log` | 25.9–26.8 GB (kB samples) | 25.5–26.8 GB |
| Swap used | 59 MB, flat | 59 MB, flat |
| `llama-server` RSS | 4,657,204 kB (4.44 GiB), unchanged in all 406 `host4.log` samples (04:45–09:42 UTC) | same |
| SoC temperature | 37.0–45.3 °C | same |

- Step 3c's 312 renders had 1 browser crash, 2 render timeouts and 5 challenge pages
  (`bot_challenge`, not solved). The probe went on and finished all 179 sites without an error,
  so a crash costs one render, not the run.
- **Controls (`diag.json`): 9 known menu pages.**
  - **Own-site pages:** all 5 render (Papa John's, Noodles, Egg Laari's order page, Red
    Robin's location menu, Wholly Cow). Four pass the page check. Wholly Cow's menu page renders
    1,275 characters with no prices.
  - **Platform pages:** Uber Eats and DoorDash render and pass. Grubhub renders an empty page
    (1 character). Toast's browser-read robots.txt is unavailable, so the page is refused.
  - **So 7 of 9 render with content and 6 of 9 pass the page check.** The failures are the
    sites, not the Pi.
  - **Three empty probe pages, re-rendered:** Firehouse Subs (0 characters), Chuy's location
    (2,011 characters, 2 prices, page check fails), Lefty's (195 characters). A second render gives
    the same thin pages.
- **Yield on the 150 JavaScript-only sites** (Wilson 95 % CIs):

  | Pass | Sites with a verified menu |
  |---|---|
  | Static, current main | 8 / 150 = 5.3 % (2.7–10.2 %) |
  | With `--render` | 9 / 150 = 6.0 % (3.2–11.0 %) |
  | Only with `--render` | **1 / 150 = 0.7 % (0.1–3.7 %)**: Herbalife's tea category page |
  | Rendering the homepage adds | 1 / 150 = 0.7 % (0.1–3.7 %): Whataburger, a menu category page |

- **Why the yield is low.** Discovery renders only the guessed `/menu` candidates of a site
  whose page looks JavaScript-only (at most 2 per site). It never renders the homepage.
  - Of the 133 rendered candidates, 22 are empty, 33 are still JavaScript-only, and only 3 pass
    the page check.
  - 25 of the 168 candidate renders redirect off-site (`redirect_refused`): the guessed `/menu`
    is often the brand's ordering app on another host.
  - In §3, a quarter of stuck sites are chain store pages with the menu on the brand's domain,
    and a sixth have the menu only behind an order button. Rendering the guessed candidate
    reaches neither.
  - **What does pay:** rendering the homepage when it shows no menu link at all (§3c, 5 of 70
    non-chain sites). Those pages carry static text but build their links in script.
- **Cost per site** (static plus render, the 245 sites): median 16.6 s, mean 23.6 s (static mean
  13.4 s, render pass mean 10.1 s). On the JavaScript-only set, median 17.4 s, mean 27.8 s.

**Verdict.** Rendering in discovery is safe on the Pi next to `llama-server`: no swap and no
memory pressure, and `llama-server` untouched. This is the Pi measurement ADR-0013 §4 asked for.
ADR-0033 D2 adds the same numbers to every run report.

## 2. robots_unavailable (step 2)

199 of the 639 websites (732 venues), seeded. **What happens to robots.txt today:**

| Cause | Sites | Share (95 % CI) | Venues | Outcome under the 30-day rule (#238) |
|---|---|---|---|---|
| robots.txt redirects to another host | 98 | 49.2 % (42.4–56.1 %) | 124 | still skipped (`redirect_refused` is not "unreachable") |
| TLS failure | 33 | 16.6 % (12.1–22.4 %) | 36 | rule applies |
| Readable again now, `2xx` | 24 | 12.1 % (8.2–17.3 %) | 26 | crawled normally: 13 `redirect_refused`, 8 `no_menu_found`, 1 PDF/platform, 2 still skipped |
| Timeout | 14 | 7.0 % (4.2–11.5 %) | 15 | rule applies |
| `5xx` | 8 | 4.0 % (2.1–7.7 %) | 8 | rule applies |
| DNS | 7 | 3.5 % (1.7–7.1 %) | 8 | `failed/dns_unresolved` (ADR-0027) |
| Readable again now, `4xx` (allow all) | 6 | 3.0 % (1.4–6.4 %) | 7 | 3 `http_403`, 1 `no_menu_found`, 2 still skipped |
| Connection reset | 5 | 2.5 % (1.1–5.7 %) | 5 | rule applies; **1 menu: Baked by Amy's** |
| Connection refused | 3 | 1.5 % (0.5–4.3 %) | 3 | rule applies |
| Other network error | 1 | 0.5 % (0.1–2.8 %) | 1 | rule applies |

- **How long unreachable.** Every site has had `robots_unavailable` since the October runs: 36,
  43, 62, 63 and 64 days (5, 3, 37, 89 and 65 sites), median 63. 191 sites have two such
  Captures, 8 have one. So all of them are past 30 days.
- **Outcome under the 30-day rule.**
  - The rule applies to **68 of the 199** (5xx and network errors).
  - **59 homepages don't answer either**, so they stay `skipped/robots_unavailable` and the venue
    moves on to its Foursquare or OSM website (ADR-0032 Am 1).
  - **8 answer a Cloudflare `52x`** (530 ×4, 520 ×2, 521, 526).
  - **1 answers `200` and verifies a menu:** Baked by Amy's `/menu`, from the `well_known` guess,
    without the address on the page.
  - None of the 68 has a JavaScript-only homepage.
  - **Catalog-wide: 1/199 → about 3 websites (95 % CI 1–18).** #238 is a correctness change
    (RFC 9309), not a yield change.
- **The 30 sites readable again** (15 %) verify nothing in this probe: 13 now redirect off-site
  from the homepage, 9 end at `no_menu_found`, 3 at `http_403`.
- **The moved-website follow-up (ADR-0010 Amendment 5, accepted, not built).**
  - Of the 98 sites whose robots.txt leaves the host, **92 have a homepage that leaves too**
    (78 end on the robots.txt target's host). ADR-0010 Amendment 4's text says 91.
  - Crawling the 92 new hosts (107 venues) as the website, under their own robots.txt:
    24 verify a page. 17 of the 24 are Sonic pages on `sonicdrivein.com`.
  - **Pages that name the venue: 5** (ADR-0010 Amendment 5's table): Maggiano's, Pinthouse,
    Swedish Hill, The Flower Shop ATX, El Monumento → Encantada.
  - **Caveat: the 5 come from reading the pages, not from a script.** `moved_out.jsonl` records
    only whether the new *homepage* shows the venue's name or address. Most of the Sonic
    homepages do show the store's address. So it is open whether the guard as written
    (name or address on the page or the new homepage, then `place-v3`) admits Sonic's
    brand-domain pages. That overlaps D3's same-registrable-domain question and is for
    Amendment 5's build to settle, with `place-v3` measured.
  - **Catalog-wide: 5/92 of about 295 moved websites → about 16 websites (95 % CI 7–36).**
    Amendment 5 rounds the CI to 7–35.
  - Breakdown by new-host kind (parking/spam ~32, the chain's brand site ~28, the same restaurant
    on a new domain ~15, hotels and venues ~10, other ~7): see ADR-0010 Amendment 5.
- **Top robots.txt targets:** `www.sonicdrivein.com` 17, `expireddomains.com` 8, `www.bk.com` 3,
  `mediciroasting.com` 2. The rest are single sites, including spam and gambling domains on
  expired names.

## 3. no_menu_found, refined (step 3)

The 199 set-2 sites, labelled into 12 buckets (`an3b.py`). Shares are weighted (no-signal sites
×2.067). Wilson 95 % CIs are on the effective count. Catalog counts multiply by **2,068
websites / 2,374 venues** (catalog) and **68 / 69** (Pflugerville).

**Catalog** (the 150 fresh random sites, weighted total 145.2):

| # | Bucket | Weighted sites | Share (95 % CI) | Catalog websites | Venues |
|---|---|---|---|---|---|
| 1 | **Found now** (current main, static, after `place-v3`) | 9.0 | **6.2 % (3.3–11.3 %)** | **128 (69–233)** | 147 |
| 2 | Found only with `--render` | 0.0 | 0.0 % (0.0–2.5 %) | 0 (0–52) | 0 |
| 3 | Found only by rendering the homepage (not built) | 1.0 | 0.7 % (0.1–3.7 %) | 14 (3–77) | 16 |
| 4 | Off-site or sibling link passing the page check and address/place (D3) | 4.0 | 2.8 % (1.1–6.8 %) | 57 (23–140) | 65 |
| 5 | Chain or brand menu on a sibling or ordering host, not verifiable as this venue's | 36.1 | **24.8 % (18.6–32.3 %)** | **514 (385–668)** | 590 |
| 6 | Real menu on a fetched page, the page check misses it | 7.1 | 4.9 % (2.4–9.6 %) | 101 (50–198) | 116 |
| 7 | Menu only as an image (or image-only PDF) | 4.0 | 2.8 % (1.1–6.8 %) | 57 (23–140) | 65 |
| 8 | Menu only behind an order button, app or platform | 25.2 | **17.4 % (12.1–24.2 %)** | **359 (251–501)** | 412 |
| 9 | Menu link exists, page not reached in the probe | 12.2 | 8.4 % (4.9–13.9 %) | 174 (102–288) | 199 |
| 10 | No menu online (including closed) | 11.1 | 7.7 % (4.4–13.1 %) | 159 (91–270) | 182 |
| 11 | Not a food venue, or the wrong website | 16.3 | 11.2 % (7.1–17.2 %) | 232 (147–357) | 266 |
| 12 | Site failure (DNS, 403, robots, parked, undecodable) | 19.3 | 13.3 % (8.7–19.6 %) | 274 (181–406) | 315 |

**Pflugerville** (all 52 Pflugerville sites in set 2, weighted total 58.9):

| # | Bucket | Weighted sites | Share (95 % CI) | Pflugerville websites |
|---|---|---|---|---|
| 1 | Found now | 1.0 | 1.7 % (0.3–9.8 %) | 1 (0–7) |
| 2 | Found only with `--render` | 1.0 | 1.7 % (0.3–9.8 %) | 1 (0–7) |
| 3 | Found only by rendering the homepage | 0.0 | 0.0 % (0.0–6.9 %) | 0 (0–5) |
| 4 | Off-site or sibling link, D3 | 3.0 | 5.1 % (1.6–14.7 %) | 3 (1–10) |
| 5 | Chain or brand menu, not verifiable | 14.1 | 23.9 % (14.3–37.0 %) | 16 (10–25) |
| 6 | Page check misses a real menu | 3.0 | 5.1 % (1.6–14.7 %) | 3 (1–10) |
| 7 | Image-only menu | 3.1 | 5.2 % (1.7–14.9 %) | 4 (1–10) |
| 8 | Behind an order button | 13.2 | 22.4 % (13.2–35.4 %) | 15 (9–24) |
| 9 | Menu link, page not reached | 5.1 | 8.7 % (3.6–19.5 %) | 6 (2–13) |
| 10 | No menu online | 6.2 | 10.5 % (4.7–21.7 %) | 7 (3–15) |
| 11 | Not food / wrong website | 7.2 | 12.2 % (5.8–23.8 %) | 8 (4–16) |
| 12 | Site failure | 2.1 | 3.5 % (0.9–12.5 %) | 2 (1–8) |

- **Method.** 32 sites were labelled mechanically and 135 by reading: the 105-site signal census,
  plus 30 of the 62 no-signal sites at weight 2.067. The other 32 no-signal sites weigh 0. The
  CSV lists every site with its label, how it was labelled, its weight and the quoted evidence.
- **Against P8-43.** P8-43's probe found 4.0 % (6 of 150) with current main. This fresh sample
  finds 6.2 %, and the two CIs overlap. This probe also counts a verified linked PDF as found and
  ran ADR-0032 Am 1's secondary websites (#236 had merged since P8-43).
- **Rendering does not move this table.** Bucket 2 is empty in the random sample and bucket 3
  holds one site. This matches §1.
- **The brotli finding.** Popeyes store pages (`popeyes.com/store-locator/store/restaurant_…`,
  two sites in the sample) answer with a brotli-compressed body although our client does not
  offer `br`. Without the `brotli` package, `httpx` can't decode it. The page check sees a
  4,382-character binary blob and the site counts as a site failure (bucket 12).
  - **Reach:** Popeyes has **29 `no_menu_found` venues**, the size of its brand in the step-3c
    sample.
  - **Yield unknown:** with `brotli` installed, the static page would be read. Whether a menu
    then verifies was not measured. The browser decodes it, and the rendered store page in step
    3c was empty (0 characters, still JavaScript-only, no menu link).
  - It is a correctness fix for any site that does this. Only Popeyes did in this sample. It
    needs a runtime dependency (owner question).

## 3c. Chain and order-link probe (step 3c)

**Sample (179 websites, `mksample4.py`).**

- **chain_rep_big:** one store page for each of the **49 brands with ≥ 5** `no_menu_found`
  venues (685 venues).
- **chain_rep_mid:** **20 of the 56 brands with 3–4** venues (188 venues).
- **chain_labelled:** the 11 chain sites labelled in step 3.
- **order_labelled:** the 31 sites labelled order-only in step 3.
- **order_random:** **70 random non-chain sites** of 1,381.

**What the probe did (`probe4.py`).** The discovery User-Agent, robots.txt on every host and
sub-request, 1 request/s per host, read-only database.

- Up to four of the menu, order and iframe links a visitor would use, store-id links first.
- Static first, then a render.
- Each page: the page check, price tokens, the venue's name and address on the page, `place-v3`.

**Results by group** (`an4b.py`; a "venue menu" has ≥ 3 prices and passes `place-v3`):

| Group | n | Venue menu | Other outcomes |
|---|---|---|---|
| chain_rep_big | 49 | **6 (12 %, CI 6–24 %)** = 70 of 685 venues | robots refused 11, price-less menu 9, other location 2, no menu link 3, nothing 18 |
| chain_rep_mid | 20 | **5 (25 %, CI 11–47 %)** ≈ 47 of 188 venues | brand menu 1, price-less 1, robots refused 1, no menu link 6, nothing 7 |
| chain_labelled | 11 | 2 (18 %, CI 5–48 %) | robots refused 5, price-less 2, nothing 2 |
| order_labelled | 31 | 3 (10 %, CI 3–25 %) | robots refused 11, other location 2, price-less 1, challenge 1, no menu link 4, nothing 9 |
| order_random | 70 | **12 (17 %, CI 10–28 %)** → 237 of 1,381 (139–381) | brand menu 2, price-less 2, robots refused 2, other location 1, no menu link 27, nothing 26 |

**The 27 finds by the rule that reaches them** (`an4d.py`):

| Rule | Finds | Sites (venues in the catalog) |
|---|---|---|
| Today's static crawl | 2 | Mama Noy's Kitchen, Sesame Hill (counted in §3) |
| **Accepted:** D2 render + D3.1 sibling own-site | 9 | Chipotle (address shown), Subway (store 25297), Taco Bell (`store=`), Panera, Pieous, Applebee's (`storenumber=80001`, probably a default store), IHOP ×2 (`StoreNumber=`)\*, Perky Beans\* |
| **Accepted:** D3.2 off-site link with the address | 5 | Tadashi, Bamboo Garden (MealKeyway), Feral Pizza (Square), Ike's (orderexperience), Dosa Labs (`order.online`)\* |
| **New (Am 1 item 1):** render the homepage when it shows no menu link | 6 | Go Crawfish, Cowbells, Buffet King, The Table (Canva), Barrio, Lil Nonna's |
| **New (Am 1 item 2):** the venue's name instead of its address, on its own off-site order link | 5 | Special Noodle (bestfoodtoday, 228 prices), Afuga (Cash App), Counter Cafe, Lamppost (Square), Baskin Robbins (its DoorDash store)\* |

\* **Static `403`, browser `200` (5 of the 25 new finds):** IHOP ×2, Perky Beans, Dosa Labs,
Baskin Robbins. Our static client got `403`. The browser, with the same User-Agent, was served
and saw no challenge. ADR-0033 Amendment 1 Q9 asks whether that `403` is a refusal.

- **Place check at work:** `place-v3` rejected menus of other locations, for example Michi
  Ramen's Spicewood Springs store for its North Lamar venue (89 prices) and a Walmart store page
  (98 prices).
- **robots.txt refuses the menu or order page:** 29 of the 179 sites, 11 of the 49 big brands.
  - Chains: Wingstop (6 sites), Little Caesars (3), Pizza Hut, KFC, Krispy Krunchy, Mojo (2
    each), Papa John's, Papa Murphy's, Waffle House, Marble Slab, Chuy's, Tropical Smoothie.
  - Independents: Mirchi, Poke Bowl, Poke-Jo's, The Bonneville, Villa Italian Kitchen, Los
    Magueyes' order site.
  - About 170 venues. Never worked around.
- **Out of reach for other reasons:**
  - Menus that need clicks (category tiles, choosing a location): Whataburger, Burger King,
    Jack in the Box.
  - Brand menus without prices: Domino's, Five Guys, Raising Cane's, MOD, Wendy's, Church's,
    Tacodeli, Via 313 (9 of 49 big brands, with UT's dining hall).
  - One challenge site (Cherrywood Coffeehouse; 5 challenge renders).
- **Chain identity.** Counting only location-specific menus (a store id or the address), the big
  brands give 5 of 49 = 61 of 685 venues and the mid brands about 12 of 188. Brand-wide menus
  (one menu for every store) add Panera, Perky Beans, Lil Nonna's, Counter Cafe and Lamppost:
  6 of 49 = 70 of 685 venues, mid about 47.

**Catalog projection** (`an4b.py`/`an4c.py`; detail and owner questions in
[ADR-0033 Amendment 1](../adr/0033-discovery-recall-levers.md#amendment-1-2026-12-04-accepted-chain-and-order-flow-menus)):

| Lever | Basis | Catalog |
|---|---|---|
| Accepted D2 + D3.1, chains | Chipotle 32, Subway 7, Panera 9, Taco Bell 4 (+ Applebee's 5 if its store page is real) | ~50–60 venues |
| Accepted D3.2, non-chain (address guard) | 2 of 70 (Tadashi, Feral) | ~39 websites (11–136) |
| Am 1 item 1, homepage render | 5 of 70 non-chain + Lil Nonna's | ~99 websites (43–216) |
| Am 1 item 2, name guard | 5 finds across the labelled and mid-chain sets | ~20–35 websites (wide CI) |
| Q9 as "render after a 403" | IHOP 12, Perky Beans 3, Baskin Robbins 5, ~1 in 70 non-chain | ~20 venues + ~20 websites |
| **Together** | | **~230–270 websites** |

All non-chain new rules together: 9 of 70 → 178 websites (95–313).

## 4. "Website, no menu": what the full scan should find

Catalog from the Pi funnel (`cat.json`), by the website's last discovery outcome:

| Last outcome | Venues | Websites | Full scan, static (expected) | Basis | What accepted builds and Am 1 add |
|---|---|---|---|---|---|
| `failed/no_menu_found` | 2,374 | 2,068 | **~128 websites (69–233)**, 147 venues | §3 bucket 1 | D2+D3: ~50–60 chain venues + ~39 websites; Am 1: ~120–135; image-only and click-only menus stay out |
| `skipped/non_public_host` (dead domains, pre-ADR-0027 label) | 958 | 926 | ~0 on the dead host | not probed in P8-44 | The scan relabels them; ADR-0032 Am 1 (#236) moves the venue to a Foursquare/OSM website |
| `failed/http_403` | 866 | 679 | ~0 (same client, same host; October's retry moved 60 sites *into* 403) | P8-43 §1 | D1: 10 venues verified through alternatives (P8-43 probe B); Q9 alternative: ~20 venues |
| `skipped/robots_unavailable` | 732 | 639 | **~3 websites (1–18)**, only once #238 is merged and deployed; ~0 without it | §2 | Am 5 (moved websites, guarded): ~16 (7–36) |
| `skipped/redirect_refused` | 259 | 234 | not measured; a plain retry repeats the refusal | — | Am 5 covers the moved homepages among them |
| `failed/http_404` | 245 | 232 | not measured | — | — |
| `skipped/robots_disallowed` | 161 | 155 | 0 unless the site changed its robots.txt | rule | — (never worked around) |
| Other (`social_link` 82, `platform_root` 74, `not_html` 54, `menu_pdf_only` 44, `wrong_place` 15, HTTP errors and the rest) | 342 | 313 | not measured; small | — | `menu_pdf_only` already gets the ADR-0029 linked-PDF reader |
| **Total** | **5,937** | **5,246** | **~130 websites**, plus an unmeasured tail | | **D2/D3 + Am 1 together: ~230–270 more** |

- **ADR-0032 Am 1 in the scan.** Venues whose website ends at `dns_unresolved` (the old
  `non_public_host`), `redirect_refused`, `http_404`, `social_link` or `robots_unavailable` move on
  to their Foursquare or OSM website in the same attempt (#236). P8-44 measured that only inside
  the `no_menu_found` sample, not for these groups.
- **A rough prior for the unmeasured groups.** The 2026-10-28 run moved 67 of about 5,900
  websites from a failure to a menu (1.1 %). Most of those came from `no_menu_found`, which §3
  already counts.
- **The scan is still worth more than its static yield.**
  - It relabels the dead domains, which feeds ADR-0032 Am 1.
  - It reaches every site with the four discovery changes merged since October.
  - It gives every later build (D2, D1, D3, Am 1) the baseline its run report compares against.

## 5. Go/no-go for the full discovery scan

**Recommendation: GO**, on the Pi against the master `helios_work`. **Owner decision
(2026-12-04): GO, static plus `--render` (34 h).** It is the "before the 10th,
discovery by hand" step of the pipeline-host README, until ADR-0030 Amendment 3 makes it a loop
step on 2027-01-10.

- **Safe.** §1: 590 renders in two probes, peak 2.1 GB PSS, at least 24.7 GB available, no swap
  growth, `llama-server` unchanged. One crash in 590 costs one render. Nothing points to a risk
  for the resident model or the API.
- **Duration.** About 24 s per site (static 13.4 s plus the render pass 10.1 s, mean of 245
  probe sites) × 5,246 websites ≈ **34 h**. Static only, about **20 h** (13.4 s × 5,246).
  - The probe sites are slower than the catalog average: dead domains and refused robots.txt end
    in seconds (ADR-0030 Amendment 3). So 34 h is an upper estimate.
- **What to run it for: the static yield** (~130 websites, §4). `--render` adds 0.7 % of
  JavaScript-only sites under today's rule (of ~540, ≈ 4 websites) for +14 h. It would be the first
  catalog-scale render run before the D2 build. Include it if the start leaves 34 h plus a
  margin before the timer; otherwise run static only.
- **Timing constraints.**
  - **The master has one writer.** The scan writes Bronze and menu-URL records to `helios_work`,
    the database the monthly loop writes. It must finish before
    `helios-pipeline-monthly.timer` fires at **2026-12-10 18:00 UTC** (02:00 on 12-11 on the
    Pi's clock).
  - **Not during a swap.** It must not run while `AWAITING_SWAP` exists, or while a swap,
    recover or backup holds `var/pipeline-host/db.lock`. None is due before the 10th.
  - **Latest start with no margin:** 2026-12-09 08:00 UTC for static plus render (34 h),
    2026-12-09 22:00 UTC for static only (20 h). **Recommended: start by 2026-12-08 12:00 UTC**
    (static plus render, ≈ 20 h of margin for a slower run or a pause).
  - **Order with the other pre-12-10 Pi work.** If the November Overture apply (P8-43 L8, dry
    run first) goes ahead before the 10th, run the scan **after** it. Then the 34 venues that
    gain a website and the 130 whose host changes are scanned too.
  - **#238 and `brotli`.** The owner merged #238 (`b07d57c`, 2026-12-04). The `brotli`
    dependency is approved and built in #240 (draft). Each reaches the scan only once it is on
    main **and deployed to the Pi** (the Pi runs `2452604`). Deploying first adds the ~3
    robots_unavailable sites, RFC 9309-correct behaviour, and readable Popeyes pages
    (29 venues). Neither is needed for GO.
- **Not a gate:** the image-only, click-only and robots-refused losses (§3, §3c) stay out under
  the standing rules whatever the scan does.

## Owner questions

1. **ADR-0033 Amendment 1 Q7:** render the homepage when it shows no menu link, not only when it
   looks JavaScript-only (recommended), or keep D2's trigger.
2. **Q8:** the venue's name as an alternative to the address on its own off-site order link,
   with `place-v3` kept (recommended), or the address only.
3. **Q9:** a static `403` that the browser is served (same User-Agent, no challenge):
   - **Recommended:** treat it as a refusal (bot-blocked, labelled per D1) and don't render. This
     costs ~20 venues.
   - **Alternative:** render it.
4. **Q10:** fold Amendment 1's items into the D2 and D3 build PRs (recommended), or a separate PR
   after D3.
5. **`brotli` runtime dependency:** add it so `httpx` decodes `br` bodies that servers send
   unasked (Popeyes, 29 venues; yield after decoding not measured). It needs an ADR-0001-style
   note and a lockfile change.
6. **Merge #238** (ADR-0010 Amendment 4, robots.txt unreachable for 30 days), ideally before the
   scan.
7. **Go/no-go:** GO for the full scan as in §5, with or without `--render`.

## Owner answers (2026-12-04, session P8-45)

| Question | Answer |
|---|---|
| Q7: render the homepage when it shows no menu link | **Yes** (as recommended) |
| Q8: the name as an alternative to the address | **Yes, the name or the address, matched on stripped, normalised text computed cheaply** (the owner's rule; built as set lookups over one token stream per page, see ADR-0033 Amendment 1) |
| Q9: static `403`, browser served | **Render after a `403`** (the alternative, against the agent's recommendation). D1 still applies when the render is refused too. |
| Q10: build order | **Fold into the D2 and D3 build PRs** (as recommended) |
| `brotli` runtime dependency | **Add it**: built in #240 (ADR-0010 Amendment 6) |
| #238 | **Merged by the owner** (`b07d57c`) |
| Full scan | **GO, static plus `--render`** (34 h; start by 2026-12-08 12:00 UTC) |

ADR-0033 Amendment 1 is accepted with these answers. Nothing in it is built yet: it goes into
the D2 and D3 PRs after ADR-0030 Amendment 3.

## Doc drift found while writing this

- ADR-0010 Amendment 4 (on #238) says 91 of the 98 off-site robots.txt homepages leave the host.
  `offsite_home.jsonl` has 92, the 92 that `moved_out.jsonl` crawled. Amendment 5 gives the
  moved-site CI as 7–35; the Wilson bound computes to 7–36. Amendment 4 also says 9 of the 68
  homepages answer a Cloudflare `52x`: `an2.py` gives 8, plus Baked by Amy's `200`. None of
  these changes a decision. #238 merged first, so they are fixed in #240.
- The P8-44 hand-off said "controls 7/10". `diag.json` has 9 controls (7 render with content)
  plus 3 re-rendered empty probe pages.

## References

- [ADR-0010](../adr/0010-website-and-menu-url-resolution.md) Amendments 4–5 (#238, merged) and 6 (#240),
  [ADR-0013](../adr/0013-phase5-menu-pipeline.md) §4 and Amendment 2,
  [ADR-0030](../adr/0030-pipeline-host-runs.md) Amendment 3,
  [ADR-0032](../adr/0032-inspection-leads-and-secondary-discovery-sources.md) Amendment 1,
  [ADR-0033](../adr/0033-discovery-recall-levers.md) and its Amendment 1
- Records: [P8-43 menu-loss levers](./2026-12-03-p8-43-menu-loss-levers.md),
  [Pflugerville link audit](./2026-12-03-pflugerville-link-audit.md)
- Run timing: [infra/pipeline-host/README.md](../../infra/pipeline-host/README.md),
  [docs/plans/2026-12-adr0031-deploy.md](../plans/2026-12-adr0031-deploy.md)
