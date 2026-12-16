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
or the operator at [hijazi@firsthelios.com](mailto:hijazi@firsthelios.com).

## User-Agents

| User-Agent | What it does |
|---|---|
| `helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)` | Reads a restaurant's homepage, robots.txt, sitemap and a few menu-named pages to find the page that shows its menu. |
| `helios-v2-menu-pipeline/0.1 (+https://github.com/First-Helios/First-Helios)` | Fetches the menu pages found above, to read item names and prices. |

**Pages that need JavaScript** are loaded in Chromium. Its User-Agent is the browser's own string
with the Helios token above appended, for example
`Mozilla/5.0 (X11; Linux aarch64) … Chrome/… Safari/537.36 helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)`.
Every request we send carries a `helios-v2-…` token, rendered or not. We use no stealth plugins
and never present ourselves as another crawler.

**Signed requests.** Requests that aren't rendered may also carry a
[Web Bot Auth](https://developers.cloudflare.com/bots/reference/bot-verification/web-bot-auth/)
signature (`Signature-Agent: "https://firsthelios.com"`, with `Signature-Input` and `Signature`)
that proves they come from us. The public key directory is
<https://firsthelios.com/.well-known/http-message-signatures-directory>. The signature only adds
to the User-Agent above; everything on this page applies to signed requests too.

## What we fetch, and how often

- **Sites:** public websites of restaurants, cafés, bars and food trucks in the Austin–Round Rock
  area, plus their public pages on ordering platforms (for example Toast, Square, DoorDash) when
  the restaurant's own site links them.
- **Pages:** the homepage, robots.txt, sitemaps, and pages that look like a menu or an ordering
  page. We don't submit forms, log in, add to carts or place orders.
- **Rate:** at most **one page request per second per host**, slower when robots.txt sets a
  `Crawl-delay`. A site whose `Crawl-delay` is over 60 seconds is skipped.
- **Rendered pages:** when Chromium loads a page, the scripts and data requests that page makes
  itself are not paced. Each one is checked against its own host's robots.txt first, and images,
  fonts and media are never fetched.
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
- If robots.txt is missing (`4xx`), the site is treated as allowing access, as RFC 9309 §2.3.1.3
  says.
- If robots.txt can't be read at all (a server error, a timeout, a TLS failure), we currently treat
  the site as allowing access. The page fetches themselves are still paced and capped as above.

## Blocks and challenges

If a site refuses a request (for example `403`), shows a CAPTCHA or a bot challenge, we stop.
We never solve challenges or CAPTCHAs. We never change our User-Agent, browser fingerprint,
network or IP address to get past a refusal. A refused site is recorded as refused.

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
