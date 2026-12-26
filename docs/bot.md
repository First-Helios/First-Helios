# Helios crawler

This page describes the automated agents that fetch web pages for Helios, an open-source project
that publishes current restaurant menu prices for the Austin, Texas metro at
[firsthelios.com](https://firsthelios.com). The source code is
[github.com/First-Helios/First-Helios](https://github.com/First-Helios/First-Helios).

The published copy of this page is <https://firsthelios.com/docs/bot> (the frontend repo's
`pages/bot.html`). Keep the two in step.

## Who runs it

Helios and its crawler are operated by **Abdullah Hijazi**, an individual in Texas, United States
(<https://firsthelios.com/legal>). Contact: [crawler@firsthelios.com](mailto:crawler@firsthelios.com),
or the owner at [hijazi@firsthelios.com](mailto:hijazi@firsthelios.com).

## User-Agents

| User-Agent | What it does |
|---|---|
| `helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)` | Reads a restaurant's homepage, robots.txt, sitemap and a few menu-named pages to find the page that shows its menu. |
| `helios-v2-menu-pipeline/0.1 (+https://github.com/First-Helios/First-Helios)` | Fetches the menu pages found above, to read item names and prices. |

**Pages that need JavaScript** are loaded in Chromium. Its User-Agent is the browser's own string
with the Helios token above appended, for example
`Mozilla/5.0 (X11; Linux aarch64) … Chrome/… Safari/537.36 helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)`.
Every request we send carries a `helios-v2-…` token, rendered or not. We use no stealth plugins
and never present ourselves as another crawler. A page that refused us (see
[Blocks and challenges](#blocks-and-challenges)) is never retried in Chromium.

**Signed requests.** Requests that aren't rendered may also carry a
[Web Bot Auth](https://developers.cloudflare.com/bots/reference/bot-verification/web-bot-auth/)
signature (`Signature-Agent: "https://firsthelios.com"`, with `Signature-Input` and `Signature`)
that proves they come from us. The public key directory is
<https://firsthelios.com/.well-known/http-message-signatures-directory>. Only requests that pass
Web Bot Auth verification receive verified status. Requests without a valid signature, including
every page loaded in Chromium (those are not signed), are unverified even though they carry the
Helios token, and a site may treat them like any other unverified client. The signature only adds
to the User-Agent above; everything on this page applies to signed requests too.

## What we fetch, and how often

- **Sites:** public websites of restaurants, cafés, bars and food trucks in the Austin–Round Rock
  area. A restaurant's website comes from public place data (Overture Maps, Foursquare Open Source
  Places, OpenStreetMap) or from a short list of corrections we keep by hand.
- **Ordering platforms** (for example Toast, Square, DoorDash). We fetch a restaurant's public page
  on an ordering platform in two cases:
  - **The page is listed as the restaurant's website.** We fetch that page itself, plus the
    platform's robots.txt. We don't look for other pages on the platform from it, and we don't
    fetch a platform's own homepage.
  - **The restaurant's own site links to the page.** We follow the link from the homepage, one
    page per platform. When a chain's homepage links several of its locations on one platform, we
    fetch a few of those pages to find the one for this location.

  The robots.txt, rate and refusal rules on this page apply to each platform's host as they do to
  any other host.
- **Pages:** the homepage, robots.txt, sitemaps, and pages that look like a menu or an ordering
  page. We don't submit forms, log in, add to carts or place orders.
- **Rate:** at most **one page request per second per host**, slower when robots.txt sets a
  `Crawl-delay`. A site whose `Crawl-delay` is over 60 seconds is skipped.
- **Rendered pages:** we load a page in Chromium only when we could read it but it needs
  JavaScript. The scripts and data requests that page makes itself are not paced. Each one is
  checked against its own host's robots.txt first and never goes to a host that has refused us.
  Images, fonts and media are never fetched.
- **Cadence:** a full pass about once a month. A site sees a few dozen page requests per pass at
  most (up to 12 candidate pages, plus robots.txt, sitemaps and the pages' own scripts when
  rendered). Most sites see far fewer.
- **Size:** a response is abandoned after 3 MB.
- **Network:** requests come from a single residential connection in Austin. There is no fixed IP
  range to publish.

## robots.txt

We read robots.txt on every pass, on every host we fetch, and follow its rules (RFC 9309, longest
match, `Allow`/`Disallow`, `*` and `$`, `Crawl-delay`). That includes the hosts a rendered page's
own scripts call.

- A readable robots.txt's rules always apply.
- If robots.txt returns `400`, `404` or `410`, we treat the file as missing and may fetch public
  pages.
- Any other result is not permission to crawl. We defer the site: we send it no page requests and
  read robots.txt again on a later pass. That covers `401`, `403` and `429`, server errors
  (`5xx`), timeouts, TLS failures and other network failures, a bot challenge, an HTML page
  instead of a robots file, more than five redirects, and a file over 3 MB.
- Chromium reads robots.txt itself and follows the same rules.

## Blocks and challenges

- **`403`, `429` or a challenge stops us.** If a host answers `403` or `429`, or shows a bot
  challenge or CAPTCHA, we send it no more requests for the rest of that pass. That applies whether
  the refusal came from a page or from robots.txt, and to every page on the host, including its
  robots.txt. A host and its `www.` name count as one host. We don't retry a refused page in
  Chromium or any other way.
- **`Retry-After` is honoured.** If a `403`, `429` or `503` response has a `Retry-After` header
  (seconds or a date), we don't contact that host again before that time, on this pass or a
  later one.
- We never solve challenges or CAPTCHAs. We never change our User-Agent, browser fingerprint,
  network or IP address to get past a refusal.
- A refused site is recorded as refused. We try it again on the next monthly pass, or later if its
  `Retry-After` asks for longer.

## What we do with the data

We publish menu item names and prices, with a link to the page they came from. We don't collect
personal data, reviews or images.

## Opting out or slowing us down

- **Block both agents:** add a group to your robots.txt:

  ```
  User-agent: helios
  Disallow: /
  ```

  `helios` matches both User-Agents above (case-insensitive). To block only one, use
  `helios-v2-discovery` or `helios-v2-menu-pipeline`.
- **Slow us down:** add `Crawl-delay: 10` (seconds) to that group.
- **Anything else** (a correction, a removal, a problem with our traffic): email
  [crawler@firsthelios.com](mailto:crawler@firsthelios.com), or open an issue at
  [github.com/First-Helios/First-Helios/issues](https://github.com/First-Helios/First-Helios/issues).
  We read both.
