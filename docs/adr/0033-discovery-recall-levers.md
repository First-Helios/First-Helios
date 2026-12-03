# ADR-0033: Discovery recall levers: bot-blocked sites, off-site menu links, rendering on the Pi

**Status:** Proposed 2026-12-03 (session P8-43). Stop for owner review. Nothing is built.
**Date:** 2026-12-03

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
`website:menu` tag). 104 have one. The probe (record §4) fetched all 98 distinct alternatives
with the discovery User-Agent: **10 venues** get a verified menu page with current code, 26
alternatives answer 403 too (the same CDN or brand), 26 are dead, moved or refuse robots.txt,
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

**Cost.** One more site attempt for at most ~104 venues per run.

## D2. Rendering in Pi discovery

**Measured.** In the probe's 150 random stuck `no_menu_found` sites, ⟨A_JS⟩ (⟨A_JS_PCT⟩) are
JavaScript-only (the homepage or a menu-named candidate has under 300 characters of text behind
scripts, `looks_js_only`). Catalog-wide that is about ⟨A_JS_CAT⟩ of the 2,063 `no_menu_found`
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
2. **A per-run render budget** (`--max-renders`, default 600 ≈ 9 h at 52 s). Past the budget, a
   page that needs a render is a `skipped/js_only` Capture for that run. With #234 that keeps
   any saved URL.
3. ADR-0013 §4's Pi gate is closed by recording the first run's render success rate, median and
   peak time, and peak RAM in the run report.

**Expected.** The ⟨A_JS_CAT⟩ JS-only websites need 1–2 renders each (≈ ⟨A_RENDER_H⟩ h on the
Pi). The laptop pass's own-site yield was 67 menus from its renders. Platform pages are the
larger gain: 309 venues' platform menus were verified from a render.

## D3. Menu links that leave the website's host

**Measured** (probe, 150 random stuck sites): ⟨A_OFF⟩ homepages link a menu- or order-named
page on another host that discovery never tries. Two kinds:

- **A sibling subdomain of the same domain** (⟨A_SIB⟩): chain location pages
  (`locations.whataburger.com`, `restaurants.subway.com`, `locations.pizzahut.com`, KFC, Papa
  John's, Via 313, Golden Chick) link the brand's menu on `www.<brand>.com`. These are chain
  menus, often price-less or gated by location, but they are the brand's own pages.
- **Another host** (⟨A_OTHER⟩): independents' ordering or menu hosts outside the nine-platform
  list, such as SpotOn, `order.online`, Boons, Arryved, Incentivio, Thanx, Postmates, and in
  Pflugerville leonpos.com, themenustar8.com and kwickmenu.com (audit §2a).

**Proposal.**

1. **Same site = same registrable domain, for candidate links only.** A homepage link to
   another subdomain of the website's domain (the host minus its first label, when that leaves
   at least two labels) is an own-site candidate. Records stay per venue (`<gers>|<path>`,
   ADR-0022), and the place check's other-location rule (ADR-0025 D2′) applies. No public-suffix
   dependency: two-label domains cover the catalog.
2. **Off-site menu links without a host list.** A homepage anchor whose text or path is
   menu-named (`looks_like_menu`) or says "order", and that points to any other public host, is
   a candidate. At most `MAX_PLATFORM_CANDIDATES` (3) are tried per site, as for platforms. It
   is accepted only when the page passes the page check **and** shows the venue's street
   address (`address_on_page`, the chain guard of ADR-0015 item 5), or the host serves only this
   one venue in the catalog. Records are keyed `<gers>|<host>` like platforms (ADR-0011 §7).
   The nine-host list stays as is. This adds a path for hosts nobody listed and adds no host to
   any list.
3. Social and review hosts (`facebook.com`, `instagram.com`, `linktr.ee`, `yelp.com`) stay
   excluded, as today.

**Risk.** Off-site pages bring wrong-place menus (a franchisor's page, another location). The
address requirement is the guard, and the place check still runs. ⟨A_OFF_ADDR⟩ of the probe's
off-site pages show the venue's address on the page.

## Owner questions

- **Q1 (D1).** Add `http_403` to Am 1's triggers toward a different host only (recommended).
  The alternative is to keep 403 as "not at all", which leaves ~10 venues.
- **Q2 (D1).** OSM `website:menu` as a crawl seed (recommended), or ignore OSM menu tags. 51
  stuck venues carry one.
- **Q3 (D2).** Render in Pi discovery with a 600-render budget (recommended), or keep discovery
  static and render only in fetch.
- **Q4 (D3.1).** Sibling subdomains as own-site candidates (recommended), or exact host only.
- **Q5 (D3.2).** Off-site menu-named links with the address guard (recommended), or keep the
  nine-host list only.
- **Q6. Order.** #234 first, then ADR-0030 Amendment 3, then D2, D1 and D3 as separate build PRs
  (recommended). Each is measured on the next monthly run's report.

## References

- Record: [P8-43 menu-loss levers](../reviews/2026-12-03-p8-43-menu-loss-levers.md); audit:
  [Pflugerville link audit](../reviews/2026-12-03-pflugerville-link-audit.md)
- [ADR-0010](./0010-website-and-menu-url-resolution.md) Amendment 3, [ADR-0011](./0011-provenance-endpoints-vs-identity-match-keys.md) §7,
  [ADR-0013](./0013-phase5-menu-pipeline.md) §4 and Amendment 2, [ADR-0015](./0015-menu-url-reverification.md) item 5,
  [ADR-0022](./0022-several-menu-pages-per-venue.md), [ADR-0025](./0025-menu-page-location-choice.md),
  [ADR-0030](./0030-pipeline-host-runs.md) Amendment 3, [ADR-0032](./0032-inspection-leads-and-secondary-discovery-sources.md) Amendment 1
- Bug fix: #234 (re-verification without a renderer keeps a JavaScript-only menu URL)
