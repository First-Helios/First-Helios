# ADR-0035: Declared crawler identity for Cloudflare-refused websites (experimental, off by default)

**Status:** Proposed by the agent (session P8-51, 2026-12-07). **Q1–Q4 accepted by the owner on
2026-12-07, by commissioning the Stage 1 build; they may be overturned before merge.** Stage 1 is
**built behind `--signed-identity`, off by default** (session P8-52, #261; see "Owner decisions and the
Stage 1 build" below). **Cloudflare has approved the bot** (confirmed 2026-12-23), and Stage 2, the
signed measurement, has started (Amendment 3). Whether signing becomes the default is still the
owner's decision, after Stage 2.
**Date:** 2026-12-07
**Record:** [P8-51 blocked websites](../reviews/2026-12-07-p8-51-blocked-websites.md) §2 (census)
and §5 (research).

## Context

Discovery fetches every website with one honest User-Agent,
`helios-v2-discovery/0.1 (+https://github.com/First-Helios/First-Helios)`. It obeys robots.txt,
sends at most one request per second per host, and never solves a challenge (ADR-0010 Amendment
1, ADR-0013 Amendment 2). Those rules stay as they are.

**The P8-51 census** (Pi master `helios_work`, 2026-12-07, read-only) looked at the latest
discovery verdict of every current venue's websites and classified the cached refusal page:

| Refusal page (latest discovery verdict 403/429) | Websites | Venues | …no other website and no menu |
|---|---:|---:|---:|
| Cloudflare **challenge** ("Just a moment…", a branded "Security Check") | 495 | 692 | 522 |
| Cloudflare **block** ("Attention Required! … Sorry, you have been blocked") | 134 | 164 | 115 |
| Akamai "Access Denied" | 95 | 103 | 38 |
| DataDome (Jersey Mike's, Panda Express, …) | 47 | 70 | 56 |
| Vercel Security Checkpoint (429) | 24 | 25 | 13 |
| Other (`mod_security`, the site’s own 403, Groupon, CloudFront) | 136 | 162 | 106 |
| Optimum Safe Browsing (our ISP's filter, not the site) | 26 | 29 | 27 |

So **637 venues with no other website and no menu sit behind a Cloudflare refusal** (276
independents; Dairy Queen alone is 50 of the block pages). ADR-0033 D1 moves a 403 venue to an
alternative website on another host, but 88 % of blocked venues have none.

**What we can't tell from the page.** A Cloudflare block or challenge page looks the same whether
it comes from Cloudflare's own bot detection (Bot Fight Mode, Super Bot Fight Mode, Bot
Management), a managed "block AI bots" setting, or a rule the site owner wrote (block by country,
ASN or User-Agent). The response headers aren't cached, so the census can't split them either. Two
signals hint at automated detection rather than an owner's rule:
- P8-44 found 5 of 25 sites where the static client got 403 while the browser, with the same
  User-Agent, was served (ADR-0033 Amendment 1, Q9);
- 274 of the 495 challenge sites served robots.txt with a `200` while challenging the homepage.

## What Cloudflare offers a declared crawler (primary sources, read 2026-12-06)

Quotes were read through a summarising fetcher on 2026-12-06. Re-read the pages before acting on
them.

1. **Verified Bots.** "Being Verified means a bot or agent meets two bars": it "declares who it is
   deterministically, through a cryptographic Web Bot Auth signature" or "a published IP list
   with a stable user-agent, or reverse DNS", and "it obeys robots.txt and crawl directives,
   maintains reasonable request rates". One listed breach is "Adding a set of IPs that are not
   solely used by Verified service".
   - Bots are submitted through the BotBase form in the Cloudflare dashboard.
   - The page states no minimum traffic, no notability rule and no review time.
   - Source: <https://developers.cloudflare.com/bots/concepts/bot/verified-bots/>, and for IP
     validation ("A fixed and limited set of IP addresses", "IP addresses used solely by the bot
     owner"): <https://developers.cloudflare.com/bots/concepts/bot/verified-bots/ip-validation/>.
2. **IP validation is closed to us.** The crawler runs from one dynamic residential IP that the
   owner's household shares, so neither "fixed" nor "solely used" can hold.
3. **Web Bot Auth** (HTTP Message Signatures, [RFC 9421](https://www.rfc-editor.org/rfc/rfc9421)).
   The bot generates an Ed25519 key, hosts a JWKS key directory at
   `/.well-known/http-message-signatures-directory` (HTTPS,
   `application/http-message-signatures-directory+json`), and sends `Signature-Agent`,
   `Signature-Input` (tag `web-bot-auth`) and `Signature` on each request. "You need to register
   your bot and its key directory to add your bot to the list of verified bots. After successful
   verification, you will be able to send verified requests."
   - Source: <https://developers.cloudflare.com/bots/reference/bot-verification/web-bot-auth/>.
   - Cloudflare's page names draft-meunier-http-message-signatures-directory-03 and
     draft-meunier-web-bot-auth-architecture-02. Their current IETF status was not checked.
   - The docs never say outright that signatures remove the need for a fixed IP. That is
     inferred from the two validation methods being alternatives.
4. **Signed agents are now Verified.** "As of July 1, 2026, the distinction between a Verified
   bot and a signed agent is expressed by a new metadata field tracked in BotBase: Direct versus
   Intermediary access" (same Verified Bots page). There is one program, not two.
5. **What verification lifts is mostly not documented.**
   - **Bot Fight Mode** (free plan) challenges "requests matching bot patterns", and "You cannot
     bypass or skip Bot Fight Mode using WAF custom rules or Page Rules". The page does not say
     whether Verified bots are exempt
     (<https://developers.cloudflare.com/bots/get-started/bot-fight-mode/>).
   - **Super Bot Fight Mode** (Pro and up) has a separate "Verified bots" group with its own
     action. Its default is not stated
     (<https://developers.cloudflare.com/bots/get-started/super-bot-fight-mode/>).
   - The Verified Bots page says Verified bots "have been excluded in default bot configurations
     across all plans" historically.
   - Bot score puts Verified bots in their own group, not on the score scale
     (<https://developers.cloudflare.com/bots/concepts/bot-score/>).
   - **A site owner's custom WAF rule** passes a Verified bot only if the rule references
     `cf.client.bot` ("whether the request originated from a known good bot or crawler") or a
     Verified category
     (<https://developers.cloudflare.com/ruleset-engine/rules-language/fields/reference/cf.client.bot/>).
     Otherwise it still blocks, which is the owner's right.
   - **Not documented:** whether the managed challenge, "I'm Under Attack" or the AI-crawler
     blocking setting exempts a non-AI Verified bot.
6. **The Agent Registry** (Oct 2025) is an open list format of signature-agent cards (operator,
   contact, expected rate, keys). It sets no rules for small crawlers
   (<https://blog.cloudflare.com/agent-registry>). **Pay per crawl** is a closed beta for sites
   that charge crawlers. Neither changes this proposal.

**Honest estimate.** The share of the 629 Cloudflare-refused websites a Verified identity would
reopen **can't be measured before registration**. A signature Cloudflare hasn't registered is
ignored, and we won't probe in any other way. The bounds are:
- **Upper bound:** all 637 venues with no other website and no menu.
- **Lower bound:** 0. Cloudflare may reject a small, single-metro, residential crawler, and every
  refusal may be an owner's own rule.
- **Not reached by any Cloudflare route:** Akamai, DataDome, Vercel and the sites' own 403s
  (about 300 websites). Whether those vendors run their own verified-bot programmes was not
  researched; this ADR does not cover them.

## Decision (proposed)

A declared, verifiable identity is **an addition to the honest User-Agent, never a replacement**.
It is opt-in for site owners, and it is not a way past a refusal: a site that still refuses a
Verified, signed request has said no, and that is final.

1. **Stage 0: apply, no code (owner).**
   - Publish a bot page at `https://firsthelios.com/bot`: who runs it, what it fetches (homepages
     and menu pages for Austin-area restaurants), how often (monthly, at most 1 request/s per
     host), robots.txt obedience, the two User-Agents (`helios-v2-discovery`,
     `helios-v2-menu-pipeline`), a contact address and an opt-out.
   - Point both User-Agents' `+URL` at that page in Stage 1, and keep the GitHub URL on the page.
   - Submit the bot through BotBase with Web Bot Auth validation, category "Data Collection" /
     "Aggregator" (whichever BotBase offers; never an AI category).
2. **Stage 1: build, only after Cloudflare accepts.** The key and the directory come first,
   because registration needs them:
   - an Ed25519 key, stored on the Pi as a 0600 secret outside the repo;
   - the public JWKS served at `https://firsthelios.com/.well-known/http-message-signatures-directory`.
     **It can't be a static file:** Cloudflare requires the directory response itself to be signed
     ("Sign your HTTP response… by attaching one signature per key"). The signature covers
     `"@authority";req`, carries fresh `created`/`expires`, and uses the tag
     `http-message-signatures-directory`. So something with the key has to answer that path (Q2).

   Then the build, behind `--signed-identity`, **off by default**, on `resolve_urls` and the
   menu-page fetch:
   - **Headers.** Every static request also carries `Signature-Agent`, `Signature-Input` and
     `Signature`: RFC 9421, tag `web-bot-auth`, covering `@authority` and `signature-agent`,
     `created`/`expires` 60 s apart, `keyid` the JWK thumbprint.
   - **Library.** Signing uses `cryptography` (Ed25519). It is a new runtime dependency with
     aarch64 wheels and no service.
   - **Unchanged:** the User-Agent string (apart from its `+URL`), robots.txt, pacing, the size
     cap, redirects and "never solve".
   - **Renders stay unsigned in this stage.** Playwright would need per-request signing through
     route interception. That is a separate decision if Stage 2 shows it matters.
3. **Stage 2: measure once.** With the flag on, discovery re-crawls the Cloudflare-refused venues
   once (`--venues FILE --ignore-cooldown`, ADR-0010 Amendment 7 item 6). The record reports,
   by block or challenge type, how many sites now answer `200`, how many keep refusing, and the
   menus gained.
   - A site that still refuses a signed request is labelled bot-blocked (ADR-0033 D1 item 4) and
     never re-tried for that reason.
   - The owner then decides whether the flag becomes the default.
4. **Conduct obligations** (Cloudflare can revoke Verified status, for one bot or for "all of an
   organization's bots"):
   - no change to pacing or robots handling without updating the bot page;
   - one identity per operator;
   - the key is rotated if it may have leaked;
   - the opt-out on the bot page is honoured by a registry entry in `config/sources.yaml` that
     skips the host. That is an existing mechanism, not a per-site workaround.

**Out of scope, and still not allowed:** browser or User-Agent impersonation, TLS/HTTP fingerprint
mimicry, proxies or IP rotation, challenge solvers, and retrying from another network. Akamai,
DataDome and Vercel programmes would each need their own ADR.

## Alternatives considered

| Option | Pros | Cons |
|---|---|---|
| **Verified Bot via Web Bot Auth (proposed, experimental)** | Honest, site owners keep control, works from a dynamic IP, one identity for both pipelines | New dependency and secret, public endpoint, Cloudflare may refuse, yield unknown until registered, conduct obligations |
| Verified Bot via IP list or reverse DNS | No signing code | Impossible: dynamic residential IP, shared with the household |
| Do nothing (ADR-0033 D1 label only) | No cost | 637 no-menu venues stay unreachable unless another source links them |
| Ask site owners one by one | Precise | Manual per-venue work (owner rule: automate) |
| Anything that hides or changes who we are | — | Forbidden (project hard lines) |

## Consequences

- **Easier:** a site owner who allows Verified bots gets us without doing anything. Cloudflare's
  own bot detection may stop treating us as unknown automation.
- **Harder:**
  - a secret to keep and rotate;
  - a static endpoint that must stay up, or signatures fail to verify;
  - a dependency;
  - an external account relationship that can be revoked;
  - the bot page becomes a public commitment about crawl conduct.
- **Not changed:** robots.txt, pacing, the User-Agent's honesty, and "never solve a challenge".

## Owner questions

- **Q1. Apply at all?**
  - **Recommended:** yes, as Stage 0 only, now. The review is the unknown that gates everything
    else, and Stage 0 needs no code.
  - **Alternative:** wait until ADR-0033 D1–D3 are built and measured, then size the remaining
    refusals again.
- **Q2. Where the key directory is served.** The bot page is `docs/bot.md` on GitHub (#260). The
  directory must be answered by something holding the key, because each response is signed (see
  Stage 1).
  - **Recommended:** one small route in the Pi's API container, reached through the existing
    tunnel. The key stays on the Pi only, and the code is in the repo, reviewed and tested in CI.
  - **Alternative:** a Cloudflare Worker on that path, as in Cloudflare's reference example
    (`cloudflare/web-bot-auth`, `examples/signature-agent-card-and-registry`). It needs no Pi
    change, but the private key is then also a Worker secret, and the config lives outside the
    repo.
  - GitHub can't serve the content type or sign the response.
- **Q3. Key custody.** Recommended: a 0600 file next to the Pi's `.env`, mounted read-only into
  the worker, backed up with the deploy backups. Rotate on suspicion.
- **Q4. The `cryptography` dependency** for Ed25519 signing (Stage 1), or PyNaCl. Recommended:
  `cryptography`, the more common choice with typed wheels for aarch64.
- **Q5. Contact address on the bot page**, which is public. The owner chooses it; the agent won't.
- **Q6. Category.** "Data Collection" or "Aggregator", whichever BotBase lists, never an AI
  category.

## Owner decisions and the Stage 1 build (2026-12-07, P8-52, #261)

Accepted by the owner by commissioning this build; they may be overturned before merge.

- **Q1, apply: yes.** The owner is setting up BotBase. The bot's documentation URL is
  <https://github.com/First-Helios/First-Helios/blob/main/docs/bot.md> (#260), not a page on
  firsthelios.com.
- **Q2, the key directory:** a small route in the Pi's API container
  (`apps/api/routes/key_directory.py`), reached through the existing tunnel at
  <https://firsthelios.com/.well-known/http-message-signatures-directory>. Not a Worker.
- **Q3, key custody:** a 0600 file on the Pi next to `.env` (`~/First-Helios/web-bot-auth.pem`),
  mounted read-only into the `api` and `worker` containers. It is never committed, printed,
  logged, copied off the Pi or put in a Cloudflare secret. This replaces the proposal's "backed up
  with the deploy backups": the key isn't backed up. A lost key is replaced by a new one, and
  the directory then serves the new key.
- **Q4:** `cryptography` (Ed25519) is a new runtime dependency.
- **robots.txt policy unchanged:** a readable `Disallow` stops us, and a missing robots.txt
  means allowed.
- **Q5 and Q6** stay with the owner. The bot page's contact is GitHub issues. The category is
  chosen in the BotBase form, never an AI category.

**Stage order.** The proposal put the build after Cloudflare's acceptance. Registration needs a
live key directory, so the key and the directory come first. The crawl stays unsigned until
Cloudflare approves.

**What was built:**
- `packages/helios_core/web_bot_auth.py` signs, following Cloudflare's page (re-read 2026-12-07,
  dated 2026-10-08):
  - `Signature-Agent: "https://firsthelios.com"` is an sf-string. Cloudflare rejects the
    dictionary form that the newer drafts (architecture -04 onward) use.
  - `Signature-Input: sig1=("@authority" "signature-agent");alg="ed25519";keyid=<thumbprint>;nonce=<64 random bytes, base64url>;tag="web-bot-auth";created=…;expires=created+60`.
  - `keyid` is the RFC 7638 JWK thumbprint (the RFC 8037 A.3 vector is a test).
  - The directory response is signed with `("@authority";req)`, tag
    `http-message-signatures-directory`, valid 300 s. It carries `Cache-Control: max-age=60`, so a
    cached copy never holds an expired signature.
    The signed authority is always `firsthelios.com`, the published one, not the `Host` the API
    receives: the tunnel rewrites `Host` to a local name before the front door (follow-up after
    #261).
  - Until the ADR-0031 D4 cutover to nginx `web`, the public path reaches the API through the
    frontend's `dev_server.py`, which proxies that one path as it does `/v1/`.
- **`SiteFetcher`** signs every static request it sends after the pacing wait: robots.txt, pages
  and each redirect hop, each for its own `@authority`. This is behind `--signed-identity` on
  `apps.discovery.resolve_urls` and `apps.menu_pipeline.run`.
- **Unchanged:** the User-Agent string (its `+URL` stays the GitHub one for now), robots.txt, 1
  request/s per host, the size cap, redirects and "never solve a challenge". **Renders stay
  unsigned.**
- **Infra:**
  - `infra/docker-compose.pi.yml` mounts the key read-only at `/run/secrets/web-bot-auth.pem` and
    sets `WEB_BOT_AUTH_KEY_FILE`. Compose refuses to start `api` or `worker` while the file is
    missing (`create_host_path: false`).
  - `infra/nginx/firsthelios.conf` proxies the directory path to the API.
  - `.gitignore`, `.dockerignore` and the deploy runbook's rsync, tar and diff exclude
    `web-bot-auth.pem`.
  - The file is owned by uid 999, the image's `helios` user, because the containers run as that
    user.
- **Pre-merge check:** one signed GET to `https://crawltest.com/cdn-cgi/web-bot-auth` from the
  laptop, with a throwaway key that was never saved, answered `401` "unknown public key or
  unknown verified bot ID for keyid": the format was read and only the key is unknown. An
  unsigned GET answered `400`.

## Amendment 1 (2026-12-16): the bot page moves to firsthelios.com

**Why.** Cloudflare rejected the BotBase filing. The documentation URL was a GitHub page, nothing
on firsthelios.com documented the bot, and the filing named no operator, legal entity or contact.
The rejection asks for: (1) the documentation on the operator's own domain, for example
`https://firsthelios.com/docs/bot`; (2) the filing's operator set to the legal entity, with its
registration country, and an about or legal page on firsthelios.com naming it; (3) a contact for
site owners on that page. Cloudflare's published Web Bot Auth and verified-bot pages (read
2026-12-16) list none of these, so the rejection text is the requirement.

**Owner decisions (2026-12-16):**

- **Operator:** Abdullah Hijazi, an individual (sole proprietor), registered in Texas, United
  States. There is no company.
- **Q5, contact:** `crawler@firsthelios.com` for site owners, and `hijazi@firsthelios.com`, the
  owner's own address, listed on `/legal` as the owner's contact. Cloudflare Email Routing
  forwards `crawler@` to it; the owner sets that up in the dashboard. The owner's Gmail address
  is not published. GitHub issues stay as a second channel.
- **Documentation URL:** <https://firsthelios.com/docs/bot>. This replaces Q1's GitHub URL.
  `docs/bot.md` stays in the repo as a copy that says where the published page is.

**What changes:**

- **Frontend:** two static HTML pages with no JavaScript:
  - `pages/bot.html` at `/docs/bot`: the bot page plus a "Who runs it" section.
  - `pages/legal.html` at `/legal`: operator, country, both contact addresses (the owner's is
    `hijazi@firsthelios.com`), and a link to the bot page.
  - Cloudflare's Email Address Obfuscation hid both addresses behind a script the pages' CSP
    blocks; each `mailto:` link is wrapped in `<!--email_off-->` (frontend #22).
  - `dev_server.py`, which serves the public site until the D4 cutover, maps the two paths to the
    files. `index.html` links both from a footer.
- **Backend:** `infra/nginx/firsthelios.conf` gets the same two exact locations (no-cache), so the
  pages stay up after the ADR-0031 D4 cutover. `docs/bot.md` names the operator and contact.
- **Unchanged:** the User-Agent's `+URL` stays the GitHub one. Pointing it at
  `https://firsthelios.com/docs/bot` changes `apps/discovery/web_client.py` and the crawler's
  identity, so it is a separate change. The rejection does not ask for it, and Cloudflare's pages
  don't require it.

**Resubmission (owner):** deploy the frontend, then check that both URLs answer publicly and that
mail to `crawler@firsthelios.com` and `hijazi@firsthelios.com` arrives. Then refile in BotBase
with documentation URL `https://firsthelios.com/docs/bot`, operator "Abdullah Hijazi",
registration country United States, and `hijazi@firsthelios.com` as the owner's contact.

## Amendment 2 (2026-12-17): what the bot page says about verified status

**Owner statement (2026-12-17):** only requests that pass Web Bot Auth verification receive
verified status. The bot page (`docs/bot.md`, frontend `pages/bot.html`) now says so. A request
without a valid signature is unverified even though it carries the Helios token. That includes
every request when `--signed-identity` is off, and every Chromium render, since renders stay
unsigned (Stage 1). A site may treat those like any other unverified client. Nothing in the code
changes.

In the same change, the page describes ADR-0010 Amendment 8: a robots.txt that can't be read
defers the site, a `403`, `429` or challenge stops the host for the run with no browser retry,
and `Retry-After` is honoured. It also describes both ways discovery reaches an ordering-platform
page: listed as the venue's website, or linked from the venue's own site.

## Amendment 3 (2026-12-23): approved, and the Stage 2 pilot

**Approval.** Cloudflare approved the bot. A signed request from the Pi to
`https://crawltest.com/cdn-cgi/web-bot-auth` now answers `200` "this is a verified
web-bot-auth-request" (keyid `qu0ISYPbWU1T6pFH_zlAPg2GA3VyPEYsb3Ri1OXMiyU`).

**Pilot.** 50 hosts drawn at random (seed 20261223) from the 409 the P8-51 census found behind a
Cloudflare refusal: 38 of 378 challenge hosts and 12 of 31 block-page hosts. Each got one signed
read of robots.txt and of the listed page, under the usual rules, with no render.

| Census refusal | Hosts | Page `200` | Page `404` | Still Cloudflare's block page | Other |
|---|---:|---:|---:|---:|---:|
| Challenge | 38 | 30 | 7 | 0 | 1 (redirect refused) |
| Block page | 12 | 6 | 0 | 4 | 2 (robots.txt unreadable) |

No host answered with a challenge. There was no unsigned control group, so a site that changed its
own settings since 2026-12-07 counts as opened here too.

**The monthly loop can sign.** `batch_loop --signed-identity` (off by default) passes the flag to
each fetch. Without it, discovery could find a menu on a reopened site that the monthly fetch,
unsigned, is then refused. Turning it on is a `LOOP_ARGS` edit in the Pi's `loop.env`. Renders stay
unsigned.

## References

- Record: [P8-51](../reviews/2026-12-07-p8-51-blocked-websites.md);
  [ADR-0010](./0010-website-and-menu-url-resolution.md) Amendments 1 and 7;
  [ADR-0013](./0013-phase5-menu-pipeline.md) Amendment 2;
  [ADR-0033](./0033-discovery-recall-levers.md) D1 and Amendment 1 Q9;
  [ADR-0031](./0031-phase8-operations-basics.md) D4.
- Cloudflare: [Verified bots](https://developers.cloudflare.com/bots/concepts/bot/verified-bots/),
  [IP validation](https://developers.cloudflare.com/bots/concepts/bot/verified-bots/ip-validation/),
  [Web Bot Auth](https://developers.cloudflare.com/bots/reference/bot-verification/web-bot-auth/),
  [Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/),
  [Super Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/super-bot-fight-mode/),
  [Bot score](https://developers.cloudflare.com/bots/concepts/bot-score/),
  [`cf.client.bot`](https://developers.cloudflare.com/ruleset-engine/rules-language/fields/reference/cf.client.bot/),
  [Web Bot Auth blog](https://blog.cloudflare.com/web-bot-auth/),
  [Agent registry blog](https://blog.cloudflare.com/agent-registry).
- IETF: [RFC 9421](https://www.rfc-editor.org/rfc/rfc9421);
  [draft-meunier-web-bot-auth-architecture](https://datatracker.ietf.org/doc/draft-meunier-web-bot-auth-architecture/),
  [draft-meunier-http-message-signatures-directory](https://datatracker.ietf.org/doc/draft-meunier-http-message-signatures-directory/).
