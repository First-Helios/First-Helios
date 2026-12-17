# First Helios repository review · 12 December 2026

[Read the proposal and follow-up PRs](../rfc/0002-reliable-menu-releases.md) ·
[See the combined release check](2026-12-12-review-evidence.md#follow-up-integration-check)

**Protect the last good database first.** Two recovery scripts can request a database drop
after a precondition fails. The release path can also accept a gate report for the wrong
candidate. Resolve those risks before expanding the monthly run. The most useful product
improvement is letting someone find a specific, recently confirmed price in their area and
see exactly which restaurant, menu and portion it describes.

[Evidence and reproduction notes](2026-12-12-review-evidence.md) · [Read-only SQL](sql/2026-12-12-price-audit.sql) · [Archive checker](check_price_evidence.py)

[Priorities](#findings-in-order-of-consequence) · [Peer comparison](#what-similar-services-do) ·
[Automation plan](#automation-plan) · [Rollout](#suggested-implementation-order)

I reviewed the 566 tracked files at `4662cdf` with the seven existing working-tree edits.
I tested the backend locally, restored a **December 2 work database** and replayed its saved
inputs on a second, disposable copy. The separate frontend, current Pi and public service were
outside the test environment. The [scope and test matrix](2026-12-12-review-evidence.md#scope-and-reproducibility)
separates direct observations, simulated failures and proposals. This review adds documentation
and two diagnostics only. Release decisions and live jobs remain with the owner.
The seven local edits, including the proposed robots policy discussed in R10, are outside
this review branch. Findings below describe the audited checkout. The proposal records
the status of separate follow-up work.

## Where the product stands

| Question | What the restored copy shows | Implication |
| --- | --- | --- |
| Can I find a menu? | 9,996 current venues → 1,233 with menus → 693 with indexed prices. All 1,233 menu responses reconciled to 99,550 priced entries. | Show menu coverage separately from index coverage. Keep the 540 other menus browsable. |
| What does $10.95 mean? | Median of venue medians across 693 venues with 58,391 placed prices. Drinks, sides and variants can count. | Call it a typical listed price. Avoid presenting it as the cost of a meal or a same-dish comparison. |
| How local is the estimate? | 309 of 332 populated fine cells and 53 of 88 wider cells had fewer than five venues. | Lead with the venue count. Keep the chosen area and offer a labelled wider view for thin samples. |
| Can I trust the date? | 72,814 prices were observed in the previous 45 days. 98,829 had matching evidence in a successful recent read of the same final URL. | Distinguish first observation, last matching read, latest attempt and publication. A rebuild alone cannot reconfirm a price. |
| Can I check the source? | 4,418 files and 193,370 unique evidence spans verified. Two image names became $471 and $468 prices. A $4.50 taco became $450. | Preserve the evidence trail. Add checks for the meaning of the cited text and a review queue for large changes. |
| Do the checks pass? | 2,422 tests passed with strict database checks and 88.94% coverage. Both images built on amd64. | The largest gaps I found are between steps, especially host scripts, replay, labelling and publication. |

**A passing release check hid a real regression in the replay.** After reinterpreting 2,863
saved pages, the candidate gained 85 price rows and kept all 693 indexed venues and the $10.95
median. It lost **all 649 course-specific index rows**. Running the pinned labeller and
rebuilding Gold restored all 649 and changed the sorting group for 12,776 listings. The
[release gate passed both candidates](2026-12-12-review-evidence.md#what-the-release-gate-accepted).
Check for missing section labels before building Gold and reconcile the results afterward.

The [roadmap](../../ROADMAP.md#2-scope--v1-of-v2) sets floors of 300 priced venues and 80%
recently observed venues. This copy exceeded both under the project's venue metric (98.46%
at the Gold instant). It cannot certify deployment or today's freshness. The
[underlying counts and definitions](2026-12-12-review-evidence.md#what-the-saved-data-supports)
matter when comparing releases.

## How it works and what to keep

1. [Discovery](../../apps/discovery/url_pipeline.py) resolves Overture places to sites, menu
   URLs and locations. [Bronze](../../apps/menu_pipeline/page_bronze.py) records each fetch
   outcome and stores replayable bundles. Separate URL discovery, successful reads and menu yield.
2. [Extraction](../../apps/menu_pipeline/extraction.py) reads structured menu data and interprets
   saved model answers. Versioned keys allow many parser changes to run offline. Preserve those
   keys and the original captures so fixes can be compared against identical inputs.
3. [Menu](../../packages/helios_core/domains/menu/selection.py) retains evidence and revisions.
   [Gold](../../apps/gold/refresh.py) materializes current menus, eligible placements, price
   summaries and venue categories together. Shared URLs are deliberately excluded when they
   cannot be attributed to one location. Preserve that rule and the one-vote-per-venue median.
4. The [API](../../apps/api/routes/venues.py) provides venue, menu, history, facet and map
   queries. The [monthly loop](../../apps/menu_pipeline/batch_loop.py) prepares a candidate
   and review packet. A human reviews the public replacement. Keep that separation and extend
   the existing CLI, Postgres, systemd and CI paths. The measurements below show where a
   small change within this design can remove repeated work.

## Findings in order of consequence

P0 means a risk of losing the last usable copy or publishing the wrong candidate. P1 denotes
a material correctness or recovery gap. P2 denotes efficiency, product or maintenance work.
The tests below give each proposed change a concrete completion condition.

### P0 · Recovery and publication

These failures were exercised with logging stand-ins for Docker and HTTP. They establish
what the scripts requested, with **no evidence of an actual production loss**.
[Fault cases and test inputs](2026-12-12-review-evidence.md#recovery-and-publication-tests)

| ID | Finding | Change and proof required |
| --- | --- | --- |
| R1 | [restore.sh](../../infra/pipeline-host/restore.sh#L9) requested replacement of the non-public database after the input checksum failed. The master can hold a month's unpublished work. | Preflight file, trusted digest, archive and space. Restore to a fresh staging name, fail on errors, reset the admission fence, check revision, facts and a disposable write. Preserve the existing target until verification succeeds. Missing, truncated and wrong-version inputs must leave sentinel rows intact. |
| R2 | [recover.sh](../../infra/pipeline-host/recover.sh#L31) treated failed database existence queries as absence and requested the public drop. A present master can also be replaced during recovery. | Require explicit proof of an empty or absent destination on both checks. Abort on an error or ambiguous result, inventory any existing master and stage both dumps before promotion. Exercise connection failure at each check and prove no database or marker changed. |
| R3 | [swap.sh](../../infra/pipeline-host/swap.sh#L91) accepted a string `"false"`. A reason let invalid JSON through. Matching schema versions alone cannot bind a dump to its review. Separate rename commands and API startup can fail before rollback runs. | Validate a typed verdict, run, approved revision, public baseline and exact candidate. Gate the restored candidate or attest its digest and contents. Reserve owner override for a genuine policy stop. Track every rename and startup step durably. Interrupt each step and verify recovery to a known serving database, correct marker and health checks. |

Until these are covered, keep a separately verified, restorable copy of **both** databases and
the corresponding archive before any replacement. Treat unknown database state or a missing,
malformed or mismatched gate as a stop. Keep the previous working copy available through a
successful content check and rollback drill. A reason string cannot establish data integrity.

### P1 · Candidate quality and operations

| ID | What can go wrong | Proposed change and acceptance test |
| --- | --- | --- |
| R4 | The [gate](../../apps/menu_pipeline/swap_gate.py#L118) can approve complete index loss when menu counts hold. A correction drill left three retired IDs counted as visible. The [loop](../../apps/menu_pipeline/batch_loop.py#L465) also accepts gate exit 1 with no JSON. | Preserve existing 5% and unclassified-loss checks. Require a valid artifact and distinguish a policy stop from a failed process. Reconcile current API IDs, placements, city, both grids, course groups and category losses. Block incoherent or empty projections on an established baseline. Review gross losses even when gains offset them. |
| R5 | The [end steps](../../apps/menu_pipeline/batch_loop.py#L465) skip the [owner-run course labeller](../../apps/menu_pipeline/label_courses.py#L1). A parser replay can replace labelled sections. [Typical sorting](../../packages/helios_core/gold/price_index_read.py#L452) groups unlabelled prices with food. | Run a dry check before Gold. Hold for the owner step if sections remain. With approval, insert only at the pinned version and require zero pending on a second pass. Track abstentions separately. Check ordering and index rows on a known replay. |
| R6 | [A JavaScript shell followed by a render timeout](../../apps/menu_pipeline/page_bronze.py#L401) withdrew an existing menu in a fixture. A successful unchanged redirect left the old freshness date. | Derive one final decision for the attempt. Defer an inconclusive read, preserve the prior price with its date, and retract on a confirmed rejection. Test both streams, same-target redirects and URL reassignment. |
| R7 | [Two in-flight identical inputs](../../apps/menu_pipeline/extraction.py#L591) produced four and two prices, then four and four on replay. A truncated bundle stopped extraction. | Share work for one extractor and text hash, read the winning saved answer and validate each page independently. Verify file hashes, isolate bad inputs, keep failed records due and block a damaged candidate. Test contention, restart and a failed producer. |
| R8 | [Image filenames](../../packages/helios_parsing/prices.py#L112) became high-confidence prices. The highest venue median was $468. Removing that venue left the city median unchanged. | Exclude image suffixes from the underscore rule. Retain legitimate underscore prices and high-value catering controls. The offline trial removed the two false spans from three historical/current bundles. Version the rule and compare both streams before release. |
| R9 | [The secondary backup](../../infra/backup/laptop-copy.sh#L23) can keep a manifest while discarding its matching dump after a partial retry. Manifest counts can also diverge from a moving master. | Retain complete tagged groups on both copies. Verify contents against the captured database snapshots and prove a fresh-host restore, including the separately replaced crawler key. |
| R10 | [An older robots cache entry](../../apps/discovery/web_client.py#L490) lost the challenge signal the working-tree policy requires. A mocked 404 produced different decisions with a fresh cache and an old one. | Version or invalidate incompatible robots entries as the edited policy rolls out. Run the same fixtures through HTTP and browser paths. Retain pacing, refusal and opt-out rules. |
| R11 | [Flattened PDF prices, non-price codes and irrelevant products](2026-12-12-review-evidence.md#other-price-and-scope-errors) passed validation. The replay retained the taco, a $473 wine-bin number and a $294.99 commercial blender. | Keep PDF coordinates, reject explicit inventory codes in the price reader, and screen equipment catalogs in discovery. Test each separately against real bottle prices, legitimate large orders and multi-size menus. |
| R12 | [Full evidence arrays](../../packages/helios_core/gold/price_index.py#L358) can differ for the same printed amount. Counting just the price span once per venue and source changed 35 venue medians by up to $4. | Show [both weighting results](2026-12-12-review-evidence.md#how-many-times-does-a-printed-price-count) in the review packet. Review translated names and choices, agree on the weighting unit and keep all browsable variants. |
| R13 | [Duplicate detection across menu pages](2026-12-12-review-evidence.md#when-both-copies-of-a-dish-disappear) let an unusable earlier price hide a valid later one. The trial added 36 priced entries and removed one duplicate. Five venues gained a browsable menu, all for the same shared dish. Indexed venue count held at 693. | Suppress only prices already represented by an eligible earlier page. Recheck unsectioned items, expired offers, JSON-LD precedence, alternate sizes, different lunch and dinner prices, mixed venue and organization pages and platform exclusions. |

See the [pipeline reproductions](2026-12-12-review-evidence.md#pipeline-failure-cases),
[identity drill](2026-12-12-review-evidence.md#identity-corrections-and-the-visibility-gap),
[backup experiment](2026-12-12-review-evidence.md#backups-and-bootstrapping) and
[price evidence](2026-12-12-review-evidence.md#archive-integrity-price-validity-and-age).
The render and concurrent-answer cases demonstrate possible failures. I found no evidence of
widespread occurrences in the restored data.

### Source and location decisions

The [original scope](../../ROADMAP.md#2-scope--v1-of-v2) emphasizes prices paid in the restaurant.
[Later discovery decisions](../adr/0010-website-and-menu-url-resolution.md#L378) admit some
platform links. The sample has no explicit channel on any price. **2,964 indexed prices at
81 venues** came from three large delivery-platform domain families. Omitting those sources
kept the $10.95 median but reduced the venue count to 644. The [cohort analysis](2026-12-12-review-evidence.md#where-the-prices-came-from)
cannot determine whether those individual prices include a premium.

Give each price a source link, observed date and explicit channel when supported. Label the
rest “channel unknown”. Compare source cohorts side by side before deciding which qualify for
an in-restaurant index. Validate branch identity on the menu page itself. The project's
[December 7 review](2026-12-07-p8-50-moved-websites.md#L19) found 18 wrong records among 146
on a later work database. Recheck those and the seven dead store links on the actual
candidate, alongside known-good branches. Keep identity merges and operating-status decisions
under review.

## What similar services do

I compared public interfaces and first-party documentation on December 12. These describe
product behavior. I did not test paid APIs, independently verify competitors' price accuracy,
or treat different coverage claims as a ranking.

| Service | What the visitor or analyst gets | What to adopt in Helios |
| --- | --- | --- |
| [CheapFoodMap in Austin](https://cheapfoodmap.com/austin) | A concrete $10 budget, named dishes, occasional offer hours and distinctions between posted and verified dates. | Let a diner set a budget and see portion, venue and date. Call automated rereads “last seen”. Reserve “verified” for a defined review. |
| [Numbeo Restaurant Prices](https://www.numbeo.com/api/restaurant-prices-api) | Comparable dish categories, typical restaurant prices and sample counts, with a 13-restaurant publication minimum for city prices. | Keep Helios's local five-venue flag. Show how many venues contributed and test a minimum for each comparison. Named-dish prices need stronger matching than a median across a whole menu. |
| [Fast Food Index](https://fastfoodindex.com/compare/) | Two locations of a chain, pickup prices, location-specific dates and a comparison over the menu overlap. | Require location, channel, size and overlapping items before showing a difference. Count one-sided items separately. Do not assign a shared chain page to every venue. |
| [MenuStat codebook](https://www.menustat.org/wp-content/uploads/public/variable-codebook-top-200.pdf#page=1) | Persistent item IDs across years and a separate identifier for customizable builds. | Keep accepted node history intact. Prototype an explicitly linked same-venue item history with reviewed breaks for portion or bundle changes. |
| [MarketPulse API](https://getmarketpulse.com/docs/api) | Separate observation history for an item ID and monthly analytics for a search term. Changes have stable event keys. | Separate recorded facts, proposed matches and aggregate trends. Deduplicate review events by the two observations and the matching rule version. |
| [Google Business Profile menu editor](https://support.google.com/business/answer/9455840?hl=en) | A photo or PDF can be transcribed, reviewed for accuracy and then published. | Use the existing offline PDF work to propose corrections with page, image region and text evidence for a reviewer. Keep the public API read-only. |

### First product experiment

Start with **“Which breakfast listings near me are $10 or less, and when was each price seen?”**
A budget alone returns 27,702 indexed entries, including 8,271 drinks or alcoholic beverages.
The passing breakfast label plus a 45-day observation window leaves 846 entries at 109 venues.
Among those, “taco” finds 133 at 42 venues. Treat these as listings until portions and extras
are checked. [Budget and search details](2026-12-12-review-evidence.md#literal-search-and-the-budget-question)

1. Add an opt-in word-start match while preserving the documented substring behavior.
   Searching for `latte` matched 193 platters, including 11 of the first 20 results in typical
   order. Compare exact, word-start and current matches on a labelled set. Keep section matches
   distinguishable from item matches.
2. After the [course API decision](../../README.md#L354), apply a price ceiling in minor units,
   supported course and recency filter on the server before paging. Keep the same predicate for
   item results, eligible venues and facets. Show the existing area-wide median with its scope
   or return a separately labelled filtered comparison. Include a thin-sample warning.
3. Check matched result precision, venues per useful query, fraction with a recent confirmation,
   wrong-location reports and first-page latency. Test null labels, amount equal to the cap,
   sizes, currencies, date boundaries, empty results and cursor restarts when a filter changes.

For a later price-history feature, the [two-capture experiment](2026-12-12-review-evidence.md#price-change-candidates)
found 600 candidate changes at 78 venues after controlling for parser changes, duplicate keys and
endpoint changes. Start with a private review report. A manual comparison of portions, source
continuity, effective dates and unchanged controls should precede any public trend or alert.

## Automation plan

These are proposed changes. The repository already defines [CI](../../.github/workflows/ci.yml),
a [monthly run](../../infra/pipeline-host/helios-pipeline-monthly.timer), a [nightly backup](../../infra/backup/helios-backup.timer)
and a [five-minute watcher](../../infra/ops/helios-watch.timer). Their presence in source does
not prove installation. Check deployment against the [operations plan](../plans/2026-12-adr0031-deploy.md).
Keep the human decision on publication, changes to the data source policy, training pins,
identity adjudications and new Overture releases.

| When | Extend the existing step | What the owner should receive or what stops |
| --- | --- | --- |
| Every PR | Add shell lint, stubbed restore/swap failures and a seeded host recovery drill. Smoke-test the worker under `--init` with local HTML, rendered, PDF and structured-menu fixtures. Check OpenAPI and version references. | A failure names the input, step and expected state. No live services or real credentials needed. Separate the quick checks from full archive replay. |
| On parser, classifier or model changes | Replay a frozen slice without network access, then the saved corpus on the work copy. Compare visible items, prices, distinct price locations, wrong-branch controls, label coverage and lost venues. | Report additions and losses by record with evidence, along with missing saved answers. Preserve the existing blind random sample. Add a separate targeted queue for changed reinterpretations, unusually large amounts and disagreement between readers. |
| Before batch 001 of a monthly full run | Wire the accepted [discovery step](../adr/0030-pipeline-host-runs.md#L868) into the loop. Honor the approved monthly retry, hub following and rendered discovery policy. Keep manual fetch and replay independent. | Record first menus **with prices**, net losses, deferrals and correctly located gains per worker-hour. On discovery failure log partial coverage and continue the freshness pass as specified. Keep source-release and correction approval separate. |
| Each batch | Validate the fetch and extract summaries against the run and batch. Bound repeated no-progress attempts. Record actual generated, retried, failed and reused chunks plus remaining work. | A malformed summary or stalled stage yields a failed step and retained diagnostics. A long discovery stage emits progress on completed venues. The [10.7-hour scan](2026-12-05-p8-47-december-discovery-scan.md#L8) exceeds the [eight-hour stall window](../../infra/ops/watch.sh#L70). |
| Before review | Rescore → confirm pinned labels → rebuild Gold → reconcile facts and evidence → gate → produce the review packet. Include source, model, parser, mapping, label and code versions. | A single run ID ties the candidate, public comparison, manifest, decision and marker together. The owner sees the largest venue changes first. A failed check retains the candidate for investigation. |
| After a reviewed promotion | Compare the expected release and city totals to actual API content. Check one real menu and its price trail, venue visibility and both grids. Keep lightweight content probes in the watcher. | Empty or inconsistent 200s fail the release check. Distinguish a delayed publication, a stale observation and an unavailable site. Confirm the rollback path before clearing the marker. |
| After a backup and before pruning | Check each tag's expected members, independently restore both databases on a disposable host, compare the manifest and verify the archive. Rehearse a blank-host recovery periodically. | Record last verified recovery point, time to serve data, and counts of missing files, references or captures. Stop pruning on an incomplete or unverified group. |

### How to cut model work without losing menu items

Test the existing [text toolkit](../../packages/helios_parsing/text_toolkit.py#L383) on new
and changed pages first. The project's [prior trial](2026-12-03-text-first-precision.md#L35)
sent 18.1% of chunks to the model path across 2,805 unlabelled texts. The regression sample
sent 31.5%, with item recall of 86.7%. These are routing measurements. Estimate actual time
saved after subtracting page and chunk cache hits, including review costs and Pi processing.
The full replay in this review needed no inference even on the current path.

Follow the [owner's decision](../adr/0013-phase5-menu-pipeline.md#L3754). Freeze v7 and the
0.25 threshold, draw about 35 fresh blind pages with a recorded seed, exclude development
and P8-38 venues, and require price accuracy ≥98% and item recall ≥85%. Use the same rule for
saved answers. Compare ten toolkit-only pages to full answers each run and report an added
price share above 8% for review. The new `text` source needs a separate reviewed migration
and an atomic withdrawal of the previous model result. Existing pages need a separate go-ahead.

Keep one master database. The owner wants a two-thirds laptop, one-third Pi split. The
[mechanism is still proposed](../adr/0030-pipeline-host-runs.md#L681). Measure remaining
uncached work first. Test duplicate assignment, a delayed worker, interrupted transfer and
conflicting answers against a single-worker replay before distributing inference.

### P2 · Performance and maintainability

[Paired trials and exact workloads](2026-12-12-review-evidence.md#measured-implementation-options)
show three worthwhile optimizations. Times are local medians. The prototypes ran outside the
repository's runtime code.

- **Start with query count.** One execution each of fetch planning, extraction planning and
  placement used 11,799 SQL calls. Bulk reads returned equal results in 11 calls. Use the
  existing evidence helper first, then the two queue planners. Assert query budgets at 1,
  50 and 1,000 records and test redirect, remap and tie cases.
- **Make area browsing faster.** Wide-area facet processing went from 931 to 205 ms by
  reading candidate coordinates once. Computing just the requested category reduced the
  wide-area aggregate from 607 to 436 ms. Keep precise boundary tests, all-filter counts and
  stable pagination. Check p95 and memory on the Pi at expected concurrency.
- **Reduce rebuild time.** One [full rebuild](2026-12-12-review-evidence.md#where-the-rebuild-spends-time)
  took almost 19 minutes and 1.31 million SQL calls, mostly in menu selection and writing.
  On 2,288 targets, reusing stream and page inputs reduced price
  selection and projection from 23.35 to 6.66 seconds. The trial matched 33 checked fields
  for all 99,635 replay rows. Limit reuse to one consistent read view and test ambiguous
  paths, alternate contexts, history and a complete rebuild.

## Suggested implementation order

1. **Before the next replacement**, address R1–R3 and R9 in separate reviewed changes. Require
   a restore, promotion and interrupted-rollback drill on copies before changing the live host.
2. **Before the next full run**, address R4–R7 and R10. Run R8 and R11–R13 fixtures
   through the old and candidate versions. Review all changed records, especially any that
   move a venue median, then resolve release blockers. Preserve the owner review point.
3. **Then expand discovery** using the accepted monthly plan, with the first run targeted
   for January 10, 2027 in the ADR. [Review the upstream category changes](2026-12-12-review-evidence.md#discovery-and-category-checks)
   and time the queue improvements. Use corrected, recently priced venues as the outcome.
4. **Pilot the budget query**, validate it with labelled results and compare the new and
   existing search behaviors. Decide separately on source eligibility, index weighting and
   cross-capture history. Revisit promotions only after reliable menu and location coverage.
