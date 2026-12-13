# First Helios review evidence, 12 December 2026

[Findings and priorities](2026-12-12-repository-review.md) · [SQL checks](sql/2026-12-12-price-audit.sql) · [Archive check](check_price_evidence.py)

[Scope](#scope-and-reproducibility) · [Recovery](#recovery-and-publication-tests) ·
[Data and rerun commands](#what-the-saved-data-supports) · [Price interpretation](#other-price-and-scope-errors) ·
[Weighting](#how-many-times-does-a-printed-price-count) · [Pipeline faults](#pipeline-failure-cases) ·
[Discovery](#discovery-and-category-checks) · [Identity](#identity-corrections-and-the-visibility-gap) ·
[Search and history](#search-and-history-experiments) · [HTTP and performance](#http-checks-and-performance) ·
[Full replay](#full-replay-and-release-gate) · [Follow-up integration](#follow-up-integration-check)

## Scope and reproducibility

The reference is `4662cdfc09b5e85ba2a4eacfb689aa34f60aacfd` plus the seven existing edits to
`web_client.py`, `render.py`, ADR-0010, `bot.md` and the three tests for web, render and evidence.
The tests include the stricter robots decisions in that working tree. I copied tracked files into
a scratch checkout for tools that can rewrite files. Counts below precede these review artifacts.

| Area | Tracked files | Lines | How I checked it |
| --- | ---: | ---: | --- |
| Root, CI and tooling | 22 | 6,233 | Lock, hooks, types, workflows, build context, project guidance |
| Discovery | 26 | 12,517 | Release and identity rules, URL decisions, providers, network policy and tests |
| Menu pipeline | 36 | 9,413 | Fetch, extraction, retraction, replay, evaluation, gate and run reporting |
| API and Gold entry points | 20 | 5,577 | Route contracts, real HTTP on disposable data, cursor walks and timings |
| Packages and package initializers including `apps/__init__.py` | 59 | 17,214 | Provenance, identity, menu commands, selection, price aggregates, parsing |
| Alembic | 24 | 5,614 | Fresh upgrade, model comparison and seeded migration tests |
| Configuration | 10 | 5,736 | Pins, model and classifier metadata, source and category policy |
| Infrastructure | 36 | 2,124 | Shell and unit checks, Compose expansion, container builds, simulated recovery |
| Experiments | 16 | 1,775 | Inventory, replay and measurement conventions |
| Tests | 138 | 44,431 | Full strict database suite plus disposable fault cases |
| Documentation | 179 | 65,442 | Inventory, roadmap, ADRs, operator instructions and prior measurement reports |

This was a repository-wide inventory with targeted deeper review of executable paths and evidence.
The scope excludes the separate frontend checkout, personal configuration, live Pi state, DNS,
Cloudflare, R2, paid peer features and real crawls. All simulated outages and changes used scratch
files, containers, test fixtures or disposable databases. No production script was pointed at a
live service.

### Baseline checks

- In a clean copy with a fresh PostGIS database, `HELIOS_STRICT_DB_TESTS=1` and
  `PYTEST_ADDOPTS="--cov-fail-under=88 -ra --durations=12"`, `make ci` passed. Python 3.12.3,
  PostgreSQL 16.4, PostGIS 3.4. 2,422 passed in 719 seconds, 88.94% statement coverage against
  the 88% CI floor. The one warning was Starlette's TestClient deprecation for httpx.
  `uv run alembic upgrade head` and `uv run alembic check` passed. No model drift detected.
  I repeated strict CI with the new Python diagnostic included. All 2,422 tests passed in
  747 seconds with the same coverage and warning. The migration check passed again.
- Coverage by counted statements was 98.0% API, 97.4% core, 96.6% parsing, 84.7% discovery
  and 79.1% menu pipeline. The fetch CLI and coverage replay entry point were at 0%, extract CLI
  at 33% and leads CLI at 0%. Library tests do cover underlying behavior. The coverage report
  does not measure shell scripts, individual migration revisions or historical scripts.
- Native Linux amd64 runtime and worker images built. On an empty migrated database, health,
  readiness, venues, facets, cells, point index and OpenAPI all answered 200. The worker with
  `--init` and Xvfb ran an offline JavaScript fixture in headed Chromium and verified the
  potion model. The offline model verifier also checked both the pinned Qwen3 and potion
  artifacts. Running Xvfb directly as PID 1 hung as anticipated in the Compose comment.
  Keep `init: true`. This machine did not verify ARM64, GPU inference or actual Pi deployment.
- All 20 tracked shell scripts parsed with `bash -n`. ShellCheck 0.9.0 with Bash selected and
  warning severity flagged `infra/ops/watch.sh` lines 18 and 39. Guard the directory change and
  write the empty local explicitly. The latter currently works in Bash. The six service/timer
  files passed static `systemd-analyze verify` with a temporary placeholder for this host's
  missing `docker.service`. No units were installed or started.
- All 304 tracked Python files parsed. The initial scan also parsed 17 JSON, nine YAML, two
  TOML files and the lock file, and found no missing targets among 932 relative inline links
  in 144 Markdown files. This checks simple local paths only. I checked the generated OpenAPI
  document against its committed snapshot (11 paths, equal). Of 34 CLI help probes, 32 ran in
  the worker. The two training modules require scikit-learn, as documented. Both worked with
  scikit-learn 1.9.1 in a temporary environment. No runtime dependency change was needed.

**Documentation drift.** [The status overview](../../README.md#L86) says the course dimension
is pending. [The later entry](../../README.md#L354) correctly separates built Gold from the
pending public filter. [The parser summary](../../README.md#L205) cites v12 while the
[validator](../../packages/helios_parsing/validator.py#L97) is v14. The
[discovery CLI guide](../../apps/discovery/resolve_urls.py#L18) cites v2 and a pending Pi
rendering measurement. The [live verifier](../../apps/menu_pipeline/classifier.py#L50) combines
v2 and v3, and the [December scan](2026-12-05-p8-47-december-discovery-scan.md#L90) records Pi
render timings. [Menu browsing](../adr/0023-menu-browsing-and-http-validation.md) and
[render state exploration](../adr/0023-render-state-exploration.md) both use ADR-0023.
Use their titles in cross-references
and check for new numbering collisions without breaking existing links. Keep measured dates
and deployed commit IDs separate from features available in source.

## Recovery and publication tests

**Do not run the failure cases on a real host.** In a copy of `infra/pipeline-host`, I put
logging stand-ins for Docker and curl first on PATH, checked their resolution and kept all files,
locks and markers in a temporary directory. The stand-ins never connected to Docker or a server.
The mock invocation log is the evidence of the requested actions. It does not establish that a
particular live host has lost any data.

| Case | Observation | Regression test to add |
| --- | --- | --- |
| [Restore](../../infra/pipeline-host/restore.sh#L9) with an absent leaf under an existing directory | The checksum failed inside the log command. The stub still received DROP and CREATE for the non-public destination before input redirection failed. A bad but readable dump gets further. | Missing, unreadable, empty, truncated and wrong-revision inputs preserve the original sentinel rows. A successful staged restore also passes the admission-fence write test. |
| [Recovery](../../infra/pipeline-host/recover.sh#L31) with two dummy input files, a valid marker and both existence queries exiting 6 | The empty command output tested as false. Both checks let the script proceed. The mock saw the public DROP and rename and the script exited 0. | Distinguish query failure, zero and one. Reject unknown results on either check. No public DROP, stop or marker advance on a query error. |
| [Swap](../../infra/pipeline-host/swap.sh#L91) with `{"passed":"false"}` and equal stub revisions | The nonempty string passed. In a separate trial invalid JSON plus an override reason also reached the rename. A failure starting the API after the rename returned 7 without running rollback. | Require a schema-valid, matching gate artifact, including run ID, public baseline and candidate digest. Only a valid stopped decision may be overridden. Test restart failure and interruptions between renames. |
| [Gate](../../apps/menu_pipeline/swap_gate.py#L118) with snapshot Gold facts | Replaced only `price_index_rows` with zero and `median_minor`, `priced_count`, `index_venue_count` with nulls. `verdict(public, candidate, {})` returned `(True, [])`. A 200 response can still carry an empty index. | Reject absent or incoherent city rows when there is an established index. Check both grid rollups and visibility. Handle an explicitly empty first build separately. |
| [Loop](../../apps/menu_pipeline/batch_loop.py#L465) with `FakeHost([1], end_status={GATE: 1})` | A gate exit of 1 with no JSON returned loop exit 0 and wrote `gate_exit=1`, `failed_step=None`. A valid policy stop is intentionally reviewable. An exception can give the same process status. | Require a parseable gate with matching status and run identity. Keep a review marker on errors, record the failure and return a distinct failure status to the monthly monitor. |

[The existing gate](../../apps/menu_pipeline/swap_gate.py#L50) stops at a 5% net fall in menu rows
or menu-bearing venues, or an unclassified lost venue. Preserve those checks. An addition elsewhere
can offset a loss. Track gross losses separately, including lost indexed venues, districts and
courses, and show the affected venue IDs to the operator. `gold_facts()` and
[`observed_at()`](../../apps/menu_pipeline/run_report.py#L279) apply `_has_menu()` to all
establishments. The API also applies [currentness, open status and validity](../../apps/api/routes/venues.py#L168).
They agreed on this snapshot. Test a retired establishment with residual Gold and share the full
selection across gate, manifest and reporting.

### Backups and bootstrapping

- **Retention reproduced.** I used the project's checksum-pinned restic 0.19.1 in a fresh local
  repository. I generated complete groups on Nov 30 at 01:00 and Dec 1 at 01:00 UTC, each with
  four paths, then only `helios.dump` in a Dec 1 retry at 02:00. The dry run of the
  [laptop's 7/5/12 policy](../../infra/backup/laptop-copy.sh#L23) selected the 01:00 public
  dump for removal but kept its manifest, files and master dump. The
  [manifest policy](../../infra/backup/backup.sh#L81) kept both complete tags. The laptop is
  exposed when an incomplete group is copied. This does not establish that the actual backup
  store contains such a group. Use whole-tag retention on both copies, verify all expected paths
  for every retained manifest and prove both dumps restore before pruning.
- **Consistency risk.** [Manifest generation precedes both dumps](../../infra/backup/backup.sh#L62).
  The host lock coordinates swaps and recovery. A master refresh can commit between observation
  and dump. Align per-database facts with the dump snapshot or derive them from a test restore.
  Include indexed counts and missing bundle references alongside rows, schema and timestamp.
  Avoid holding a writer lock across a long remote upload.
- **Recovery runbook gap.** Both services in the expanded [Pi overlay](../../infra/docker-compose.pi.yml#L9)
  require a local key file with `create_host_path: false`.
  [ADR-0035](../adr/0035-declared-crawler-identity.md#L222) intentionally excludes that key from
  backup. [Fresh-host recovery](../../infra/backup/README.md#L140) needs an explicit replacement
  and ownership/readability check before startup. Include the registration follow-up and keep
  signing disabled pending confirmation. Drill against a clean host without copying the old key.

## What the saved data supports

I restored the local Dec 2 `helios_work-pr213.dump` in a network-isolated PostGIS instance
and made the reference database read-only. Its Gold instant is **2026-12-02 06:03:17 UTC**.
The newest qualifying fetch behind the venue freshness report was on Nov 23. A Dec 2
projection timestamp alone does not mean a venue was checked that day. Later December reports
in this repository describe a different master. These numbers are neither current site counts
nor an assertion that the December swap happened.

To repeat the checks, use a restored copy with its matching `var/replay/menu-page` archive.
In a fresh client session set standard PostgreSQL connection variables for psql and set
`DATABASE_URL` for the Python command to that same copy. Run from the repository root in
the locked Python 3.12 environment. The archive reader expects a trusted local backup.

```sh
psql -X -v ON_ERROR_STOP=1 -f docs/reviews/sql/2026-12-12-price-audit.sql
uv run --frozen python -m docs.reviews.check_price_evidence --base-dir .
```

The SQL is a diagnostic report in a read-only transaction. Inspect empty tables, different
refresh times, `check_visibility`, `flag_errors`, conflicting spans and `check_city`. A successful
SQL exit means the statements ran. The final sensitivity query uses the current pipeline's
observation-key format. If `unmatched_or_ambiguous` or `conflicts` is nonzero, inspect those
records before using its medians. The Python reader exits 1 for broken references, missing
files, bad hashes or unreadable evidence. Its candidate list needs human interpretation.
An empty input can have zero inconsistencies, so check the denominators too.

### Venue coverage, placement and the price distribution

- 9,996 current venues. A cursor walk of `/v1/venues?has_menu=true` returned 1,233 distinct
  venues (12.34%). The 99,550 current Gold rows all carried USD prices. There were 91,813 items
  and 7,737 variants. The index placed prices at 693 venues (6.93% of current venues, 56.2%
  of menu venues). The remaining 540 menu venues are still useful for browsing.
- [Placement](../../packages/helios_core/gold/price_index.py#L252) considered 1,815
  scope/record families. Of 1,014 kept, 535 were organization placements. There were 369
  distinct venues with establishment placements and 535 with organization placements,
  including 211 with both. The 801 skipped families all shared an organization menu URL
  across venues. No family was lost to absent evidence or lack of a single location in
  this run. Counting one shared price for every branch would distort the index.
- The 58,391 placed priced rows yielded quartiles **$7.50, $10.95 and $14.00**. The
  [aggregation](../../packages/helios_core/gold/price_index.py#L320) collapses identical
  price-evidence arrays per source record within a venue, takes the lower discrete median
  for each venue, then takes discrete percentiles across venues. The SQL reproduced the
  stored counts, median and extremes with zero conflicting amounts per span group.
  A venue counts once even when it has hundreds of listings. The result describes a
  typical listed price at a typical included venue. A drink, side and entrée can all count.

| Group | Priced rows | Venues | Median | 0.01° cells with ≥5 venues | 0.05° cells with ≥5 venues |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 58,391 | 693 | $10.95 | 23 / 332 | 35 / 88 |
| Drink | 6,364 | 391 | $4.00 | 10 / 228 | 23 / 76 |
| Breakfast | 2,084 | 153 | $9.95 | 1 / 118 | 10 / 49 |
| Alcohol | 4,822 | 195 | $10.00 | 4 / 122 | 10 / 53 |

Denominators are populated cells. The finer grid put **490 of 693 venues** in cells below
the five-venue floor. The coarser one put **106 of 693** there. Keep the low-sample flag and
the selected boundary visible. Offer the wider comparison separately. The course rows above
are in Gold. [The public category type](../../apps/api/schemas.py#L213) allows only `all`.
`GET /v1/price-index/cells?area_kind=all&category_kind=course` returned 422 by design.
A section's course label and an aggregate's public availability are separate decisions.

**Budget example.** Of the placed prices, 27,702 across 655 venues were at most 1,000 cents.
Of these, 8,271 were labelled drink or alcohol and 6,493 had no course label.
Filtering to the pinned breakfast course yielded 1,067 prices at 134 venues. Requiring
`price_observed_at >= effective_instant - interval '45 days'` left 846 at 109 venues.
A breakfast listing can still be a side or a size option. These counts do not establish
full meals or promotional deals.

### Where the prices came from

All rows had [channel `unspecified`](../../apps/menu_pipeline/menu_writes.py#L672).
I joined each price page through its source record version and capture to the final endpoint,
then compared host families against the [ordering list](../../apps/discovery/menu_url.py#L162).
These are source cohorts. A host is insufficient to establish whether the customer selected
delivery, pickup or dine-in.

| Final endpoint family | All Gold rows | Indexed rows | Indexed venues with this source |
| --- | ---: | ---: | ---: |
| DoorDash, Uber Eats, Grubhub and their subdomains | 3,766 | 2,964 | 81 |
| Listed Toast, Square and Clover domains and aliases | 18,111 | 14,826 | 133 |
| Remaining endpoints | 77,673 | 40,601 | 567 |

Venues overlap. Holding placements fixed and recomputing the two medians after omitting the
first group left **55,427 prices, 644 venues, $10.95** and a lower quartile of $7.00.
Omitting both named groups left **40,601 prices, 567 venues, $11.00**. Neither exercise
proves a markup. The unclassified remainder may also contain ordering or catering menus.
A URL substring screen for `cater` flagged 326 indexed rows at 13 venues for inspection.
Reconcile [roadmap scope](../../ROADMAP.md#L65) and [the source decision](../rfc/0001-menu-pricing-first.md#L74)
with [the later platform decision](../adr/0010-website-and-menu-url-resolution.md#L378)
before choosing which cohorts to promote. Preserve historical evidence and show provenance.

### Archive integrity, price validity and age

All 4,418 distinct referenced menu-page files decoded and their uncompressed bytes matched the
SHA-256 filenames. All 7,831 capture references with files matched the stored capture hash,
including 6,972 original bodies and 859 rendered documents. There were zero successful menu
captures without a file. The 193,370 distinct capture-evidence IDs behind priced rows resolved to
1,252 files. Their locator versions, blocks, ranges and excerpt hashes matched. This checks
that the cited strings are present. It cannot establish that a number is a price.
The diagnostic returned 0 on the trusted restore. On isolated fixtures, it returned 1 for a
missing or truncated file, wrong file or capture hash, an out-of-root symlink, a missing
reference or price evidence array, and invalid locators, ranges, block IDs or versions.

**Confirmed price error.** The snapshot API for venue `21105`, source record `21306`,
page `33722`, returned two `IMG_` variants for $471 and $468 with confidence 0.98.
Evidence `154550` and `154552` selected `0471` and `0468` in `IMG_0471.JPG.jpg` and
`IMG_0468.JPG.jpg`, at `b0057[4:8]` and `b0069[4:8]`. The affected venue supplied the
highest venue median, $468. Omitting it left the city median at $10.95 and the next highest
venue median at $450. A citywide change threshold alone would miss this.

[Segmentation](../../packages/helios_parsing/segment.py#L105) deliberately keeps image alt text.
[The underscore rule](../../packages/helios_parsing/prices.py#L112) accepts the digits.
[Validation](../../packages/helios_parsing/validator.py#L800) can then ground a candidate in
that nearby block. Confidence is assigned by [the acceptance path](../../apps/menu_pipeline/menu_writes.py#L108).
In a process-local experiment I excluded an immediately following image extension from just
the underscore rule, case-insensitively. The 4,418 files included 279 with an image extension
in a block. The change removed 43 tokens in 25 files. Reinterpreting saved answers and JSON-LD
for those files changed the resulting price spans in three files, one behind current prices.
All three lost only the same two spurious spans. Positive controls included `Patacones_12`,
`Shrimp_6.50` and a dollar-marked $500 example. A real $500 bulk listing at venue `4806`
also illustrates why an automatic high-price cut would be risky. Before adoption rerun the
frozen sets, bump the validator version, reprocess both streams and inspect additions and
losses by venue. Preserve the original blocks and evidence.

| Age test at the Gold instant, 45 days | Current rows passing | Venues with any passing price | Venues with all prices passing |
| --- | ---: | ---: | ---: |
| Original price observation | 72,814 / 99,550 | 943 / 1,233 | 749 / 1,233 |
| Byte-identical bundle seen successfully | 76,963 / 99,550 | 982 / 1,233 | 796 / 1,233 |
| Same final URL, segmenter and segmented text hash | 98,829 / 99,550 | 1,214 / 1,233 | 1,213 / 1,233 |
| All cited spans match on one recent successful read of that URL and segmenter | 98,829 / 99,550 | 1,214 / 1,233 | 1,213 / 1,233 |

I grouped successfully read bundles by final URL and segmenter and checked each current row's
price and supporting spans together against the newer blocks. Markup can change with identical
menu text. Text equality alone cannot attest to unchanged JSON-LD, scope or all price contexts.
Among placed prices, 57,758 of 58,391 passed the span check, across 681 of 693 venues.
The existing [venue metric](../../apps/menu_pipeline/run_report.py#L254) also returned 1,214
of 1,233 (98.46%), above the 80% target. It uses the newest successful capture at an endpoint
of any historical version behind a venue. It is a different measure. Expose original observation
and latest matching confirmation separately and track failures independently.

### Other price and scope errors

I traced the largest venue medians back through Gold and Bronze. The two filename prices,
the taco, wine-bin code and equipment price persisted in the current-code replay. The last
case below needs more evidence. This targeted review cannot estimate an overall error rate.

| Venue / reference page | What was present | What would catch it |
| --- | --- | --- |
| 27171 / 32715 | Evidence `564397` at `b0003[18:21]` is `450`. I rendered the source PDF's first page and confirmed that the taco prints 4 with a smaller raised 50, **$4.50**. Gold returned **$450**. The nearby taco uses 7 and raised 25. | [Plain reading](../../packages/helios_parsing/pdf.py#L72) flattens the runs. Preserve geometry for adjacent dollars and two raised digits. Check repeated font and alignment patterns, capture a regression fixture, bump the PDF reader version and re-read the original bytes. |
| 8109 / 31470 | Evidence `229627` at `b0721[20:23]` is 473 after the label `BIN` on a wine list. Adjacent bottles follow the same convention. Gold returned **$473**. | Treat an explicit bin identifier like other non-price numbers. Positive controls should retain a separate, marked bottle price. |
| 29694 / 32828 | Evidence `211257` at `b0049[0:7]` is a real **$294.99** price for a countertop blender on a restaurant equipment catalog. It was the only indexed price at that venue. | Include the page in wrong-business and product-catalog controls. Look for agreement between venue type, page, product and section. A legitimate price does not establish menu eligibility. |
| 17199 / 33809 | Six prices from $200 to $440, including bacon at $440. The path names Hiroo Terrace and the page includes both Tokyo and Austin addresses. | Review location and currency together. A shared footer is weak evidence of which branch a menu describes. I could not establish a correct replacement currency or amount. |

The checker returned two image, one BIN and twelve PDF span candidates. The last group
included eleven spans from a different wine list. I inspected the 42 PDFs behind 934 current
price rows using Poppler word boxes through page 40, stripping invalid XML control bytes on
this diagnostic path only. In a screening rule, the second box had to be two digits at
35–85% of the first number's height, with its left edge within −10% to +28% of the first
height from the first box's right edge, aligned at the top and ending above its baseline.
One file contained 48 such pairs. Only one matched a current bare integer price span in
that file. This is a candidate generator. Do not divide every three-digit PDF price by 100.
See the existing [offline geometry reader](../../apps/menu_pipeline/pdf_layout.py#L109).

Another quick review signal is a numeric menu name equal to its price. Comparing the item
name trimmed of dollar signs and spaces to the whole-dollar price found 40 rows across nine
records, including ten placed rows at seven venues. Sample these for shifted section, item
and price columns. Numbered dishes can be legitimate.

### How many times does a printed price count?

[ADR-0007 Amendment 4](../adr/0007-gold-price-index-projection.md#L785) defines a printed
price by the complete evidence array. The [writer](../../apps/menu_pipeline/menu_writes.py#L551)
stores the precise price locator in its observation key, while the evidence array can also
include name evidence. Two different names can therefore refer to the same printed number
but receive two votes. The implementation follows the specified grouping. The proxy for a
printed price needs review.

I compared two methods. First I independently tokenized the blocks and matched each cited
span by segmenter, block, start, end and amount. Every served price had exactly one matching
price token on both runs. The final SQL query instead resolves the observation-key suffix
through the cited evidence for the same page, currency and amount. Results agreed for all
placed rows, with zero unresolved, ambiguous or conflicting groups.

| Placed USD prices | Dec 2 reference | Current-code replay |
| --- | ---: | ---: |
| Menu rows | 58,391 | 58,476 |
| Distinct complete arrays within venue and record | 58,356 | 58,441 |
| Distinct price evidence IDs within venue and record | 57,495 | 57,526 |
| Price IDs with multiple supporting arrays | 515 | 569 |
| Of these, IDs cited in both model and JSON-LD rows | 347 | 401 |
| Venue medians changed by alternate weighting | 35 of 693 | 35 of 693 |

For the reference, grouping on the price ID alone within the same venue, currency and record
changed the median at venue 7569 from $12 to $16. The city median held at $10.95. Eighteen of
332 fine cells and six of 88 wider cells changed their medians by up to $2. Two fine and one
wider affected cell had at least five venues. Keep choices and translations visible. Before
any weighting change, review shared spans where several items genuinely share one printed
price, ambiguous bindings and mixed-language names. Compare all areas and courses, preserve
the row count contract and agree on the weighting unit in ADR-0007.

## Pipeline failure cases

The following are small fault injections in the repository's existing test fixtures on a
separate test database. They demonstrate reachable behavior. They do not estimate incidence.
The [archived run](#what-the-saved-data-supports) predates the new robots policy.

| Scenario and reproduction | Observed result | Expected regression assertion |
| --- | --- | --- |
| [Render timeout](../../apps/menu_pipeline/page_bronze.py#L401). Use the `venues` fixture, a static shell and a successful rendered `_MENU`. Extract once. After the refetch window, return the same shell, then a `failed/render_timeout` two seconds later and extract again. | The first attempt logged `js_only` then success. The next logged `js_only` then timeout. [The verdict query](../../apps/menu_pipeline/menu_writes.py#L215) ignores the timeout and keeps the provisional rejection. The stream advanced from initial to withdrawal, reason `fetch_rejected`. | Make the attempt's final outcome explicit. A transient failure after an inconclusive shell should defer and mark stale. A completed rendered rejection should still retract. Cover both streams, no renderer, challenge, timeout, crash, redirects and later restoration. |
| [Unchanged redirect](../../apps/menu_pipeline/page_bronze.py#L547). Save a URL, return identical HTML twice with the same final endpoint different from the target. Extract and rebuild after the first read. | The second read counted one successful unchanged capture. `observed_at()` still returned the first time. A new version records the final URL. An unchanged capture records the requested URL and has no new version. | Count a confirmed unchanged reread of the same record under either endpoint. Do not refresh a previous venue just because an endpoint was repurposed. Test a URL switch, failed read, shared URL and changed scope. |
| [Truncated archive](../../apps/menu_pipeline/bundle.py#L107). In the fixture remove eight bytes from the end of one gzip file. | `EOFError` escaped [extraction](../../apps/menu_pipeline/extraction.py#L591). [Rescore](../../apps/menu_pipeline/rescore.py#L92) has the same narrow catch. A text hash by itself cannot verify HTML used for JSON-LD or section layout. | Validate file digest, format and required fields. Record a per-page failure and skip only that input. Stop publication on unresolved evidence damage and leave the immutable file for restoration. |
| [Concurrent identical inputs](../../apps/menu_pipeline/extraction.py#L591). Two source records with identical `_MENU` enter the lookahead window. A scripted responder returns both sections for the first request and only the first section for the second. Change only the scorer's version name and replay. | Two calls, one page-answer file, four and two prices initially. Replay made no calls and wrote four and four. [The writer](../../apps/menu_pipeline/extraction.py#L362) keeps the first answer. [The consumer](../../apps/menu_pipeline/extraction.py#L671) returns its local records even when it did not publish them. | Coalesce in-flight work per extractor and content key. Re-read the winning record after contention. Keep page-specific validation, URL, DOM, scope and evidence separate. Assert identical results before and after restart and correct retry after a failed producer. |
| [Model workload](../../apps/menu_pipeline/run_report.py#L164). Remove only a synthetic page's answer from its temporary fixture, leave every exact chunk answer, change the scorer version and use `NoModel`. | One extraction, one reused chunk, zero generated chunks, zero refused calls, yet the report counted one model page. `due` also sums queue snapshots across retries. | Count actual submitted, answered, retried, failed and reused chunks. Count a model page only if work was sent. Report outstanding records separately from attempts. |
| [Malformed summary](../../apps/menu_pipeline/batch_loop.py#L212). Let a fake fetch exit 0 with no recognizable JSON, three times with `stop_every=3`. | Three fetch/extract pairs ran, the wrap reached the gate and exited 0. With the monthly `stop_every=0`, persistent missing summaries would never satisfy `fetch_done`. | Require exactly a usable object and a nonnegative integer count within the batch. Record a failed step on missing, mismatched or corrupt output. Add a bounded no-progress check. |
| [Legacy robots cache](../../apps/discovery/web_client.py#L490). Against an HTTP mock, let the base commit cache a 404 response marked as a challenge. Use the edited fetcher with that cache, then with a new cache. | The edited version deferred a fresh challenge but accepted the old cache entry. [Cached responses](../../apps/discovery/web_client.py#L519) lack the challenge flag. New live reads implement the stricter policy. | Version the robots cache or expire entries without the necessary policy metadata on upgrade. Check 404/410 without a challenge, refused, HTML and oversized responses, and browser parity. Preserve pacing, disallow decisions and provenance. |

Two qualifications matter. [ADR-0013](../adr/0013-phase5-menu-pipeline.md#L1971) lists
`js_only` as a classifier rejection, while its [render rule](../adr/0013-phase5-menu-pipeline.md#L509)
excludes timeouts from withdrawal. Resolve the combined event explicitly. There were no
`render_timeout` captures in the Dec 2 snapshot. The redirect test establishes a failure mode,
with no confirmed missed later target read in that snapshot. For identical inputs, 233 groups
of current price-bearing LLM pages shared method, text hash and exact file, covering 789 page
IDs. None had different price counts or amount multisets within a group. The scripted mismatch
warrants a regression test. Its historical frequency is unknown.

### When both copies of a dish disappear

[ADR-0022](../adr/0022-several-menu-pages-per-venue.md#L151) permits skipping a later dish
at the same prices when an earlier page has already supplied it. The
[earlier price set](../../packages/helios_core/domains/menu/enumeration.py#L152) includes
observations that lack a stable target path. The [later page](../../packages/helios_core/domains/menu/enumeration.py#L284)
can then skip a price even though the first page could never supply it.

1. With [the catalog fixture](../../test/test_gold_catalog.py#L1021), I saved an $11 burger on
   a primary page with `native=False` and the same burger plus a $6 soup on `|/lunch`.
   The first page supplied nothing and lunch supplied only soup. A third copy of the burger
   on a platform page was retained, as intended.
2. In the reference, record `21437` (page `34268`) has Double Smash Burger for $15 and
   Fries for $3.50 under Unsectioned. Both lack stable keys. Record `27825` (page `34269`)
   has both prices with keys under Burgers and Sides at venue 3138. Neither copy of either
   item reached Gold. The unkeyed $12 spinach on `21182` illustrates the opposite effect.
   It makes an earlier $13 lunch price set look different from a later $13 set on `27561`.
3. In a separate process I required a canonical path when assembling each family's duplicate
   comparison set. I checked the 1,592 own-site records in 685 groups with multiple keys.
   The unmodified enumerator exactly matched all 45,358 stored requests in scope in each
   database. On **both** databases the trial added 36 priced targets from 17 records in 16
   groups and removed the repeated $13 spinach. I selected each changed target separately.
   Some additions were extras such as bacon. A group gaining its first own-site price can
   already have a platform menu.

I tested the effect in a rolled-back transaction on the labelled replay. I reselected all
1,397 requests for the 17 affected subjects, including unaffected families, with the
[bounded rebuild](../../packages/helios_core/gold/refresh.py#L178), then rebuilt the entire
price index. The burger and fries appeared under the proper sections. Current menu rows
rose from 99,635 to 99,670. The API's menu predicate went from 1,233 venues to 1,238,
with no lost venue. All five gains were the same $13.95 Iron Omelet on shared organization
menus. Shared-URL exclusions rose from 801 to 806 as intended. Placed prices rose from
58,476 to 58,501. The indexed venue set stayed at 693 and no stored city or grid median
changed. The rollback restored the original counts, venue sets and aggregate values.

The trial tests one necessary condition. For a permanent fix, build the duplicate set
from eligible results, accounting for the effective time and structured-data precedence.
Keep the shared-location rule and review the recovered entries before treating them as
independent coverage gains.

## Discovery and category checks

The [Dec 6 investigation](2026-12-06-p8-49-december-discovery-finish.md#L255) left open
whether alternate categories were dropped by the reader. I examined the available local
`overture-2026-11-18.0-austin-food.parquet` slice with DuckDB, then used the repository's
[`_select_sql` and `_to_poi`](../../apps/discovery/overture.py#L128) offline on the same file.

| Check | Result |
| --- | --- |
| Distinct source IDs | 12,295 |
| Nonempty `taxonomy.alternates` before and after parsing | 76 records, 129 tags both ways |
| Source records with no exact primary or alternate match in [mapping v2](../../packages/helios_core/gold/categories.py#L22) | 2,458 of 12,295 |
| Largest unmapped primary categories by those records | 190 cocktail bars, 142 doughnut shops, 133 sports bars, 123 dessert shops, 95 steakhouses |

This file had no permanently closed records. The Pi review counted **12,985 versions**,
so the check settles the reader question on the supplied slice only. The aliases for food
trucks, southern American restaurants and ramen are already in the current mapping.

**Sensitivity check.** I held the Dec 2 index membership fixed and joined its 693 venues'
resolved Overture IDs to this file. Of 673 venues with a hit, 671 had exactly one hit.
Applying the current exact mapping to these records yielded 969 category assignments versus
1,596 stored with mapping v1. 428 venues lost at least one filter in this calculation, 87
lost all filters and 31 gained at least one. These sets can overlap.

To separate a mapping change from a source change I held each input fixed in turn.

| Inputs for the same 671 venues | Assignments | Lost any filter vs stored | Lost all filters vs stored |
| --- | ---: | ---: | ---: |
| Original data with stored v1 mapping | 1,596 | 0 | 0 |
| Local November slice with v1 mapping | 942 | 435 | 109 |
| Same November slice with v2 mapping | 969 | 428 | 87 |

On the November slice, v2 restored some coverage at 22 previously unmapped venues in
the matched group. It added 17 food-truck tags and five each for Southern and restaurant.
Across all 12,295 source IDs, the three new aliases gave 518 previously unmapped records
a filter and removed none. I loaded v1 from the parent of `65e55fe`. On the original data
the full v2 rebuild still had the identical set of 21,467 venue, group and key assignments
across 9,723 venues. The main loss in the scenario came from the source input. This exercise
omits release-specific lifecycle and deduplication decisions. Run the same comparison before
and after a candidate source import, holding the set of eligible venues fixed as a control.

The [moved-site review](2026-12-07-p8-50-moved-websites.md#L14) on the later Pi master
reported 18 wrong records among 146, plus seven pointing to stores that now led to 404s.
[The guard](../../apps/discovery/url_pipeline.py#L791) still allows a homepage to satisfy
an address or name check for a separate page. Recheck the documented examples in the
candidate build. Distinguish page proof, homepage proof, same-domain evidence and site-wide
catalogs. Add negative controls for unrelated locations, name collisions, brand pages and
soft 404s. Keep known good branch pages. The old snapshot cannot tell whether those records
subsequently reached public Gold.

The [blocked-site review](2026-12-07-p8-51-blocked-websites.md#L13) counted 1,527 venues
holding a URL with no Gold, including 656 with a readable page. Unchanged discovery recovered
one of 97 sampled. Revisit that cohort when a resolver, page reader or location rule changes.
Track additional correctly priced venues per 100 attempts and per worker-hour alongside URLs.

### Identity corrections and the visibility gap

I compared the [reviewed merge file](../../config/identity_corrections.yaml) against current
Overture resolutions. All 23 configured pairs still resolved to distinct current establishments.
Five pairs had at least one browsable menu. D09 had two. D15 and D40 each had one indexed
venue. No pair had two indexed venues. The [pending entries in the correction plan](2026-09-28-location-correction-plan.md)
also warrant another look. All 18 subject IDs in those 11 decisions had a single resolved
Overture ID in the restored data. Use the read-only [`--show-gers` lookup](../../apps/discovery/corrections.py#L528)
on the candidate master and verify each name, location, lifecycle and evidence before approving a
correction. IDs from a historical restore can help check the lookup. They cannot authorize a merge.

In a separate disposable restore the corrections CLI dry run reported 23 merges, 57 record
remaps and 46 parent merges with no skips. I also called
[`apply_corrections`](../../apps/discovery/corrections.py#L506) twice in one test transaction.
The second pass reported 23 satisfied, zero new merges. **Before a Gold rebuild**, the API's
selection went from 9,996 current venues with 1,233 menus to 9,973 with 1,230. Gate and
run report still counted 1,233 and the gate passed. The three extra IDs were 12018, 16521
and 16548. The placement table still included 16521. Rolling back restored the baseline.
This models an interrupted handoff between identity and projection. A completed refresh is
designed to remove retired scopes. Include a post-refresh check for the remapped prices and
reconcile every visible and placed ID before publication.

## Search and history experiments

### Literal search and the budget question

The [name predicate](../../packages/helios_core/gold/price_index_read.py#L496) intentionally
uses an escaped, case-insensitive substring of the item or variant. The table compares that
behavior with fixed, case-insensitive word starts and whole terms allowing a trailing “s”.
Section-only counts exclude name hits. The SQL report includes the diagnostic.

| Term | Name matches | Venues | Word starts | Whole term or plural | Additional section-only hits |
| --- | ---: | ---: | ---: | ---: | ---: |
| latte | 591 | 154 | 394 | 389 | 209 |
| tea | 1,630 | 389 | 886 | 873 | 521 |
| rice | 1,241 | 234 | 1,218 | 1,217 | 531 |
| taco | 1,170 | 175 | 1,167 | 1,166 | 625 |
| breakfast taco | 62 | 48 | 62 | 62 | 272 |

The broad-boundary API walks reproduced the latte, taco and breakfast taco counts under both
sorts and the same venue sets with `indexed_only=true`. Removing “platter” and “platters”
from the labels eliminated the sole occurrence of “latte” on 193 rows. Under `sort=typical`
11 of the first 20 and 19 of the first 50 were platters. Under `sort=price` the counts
were zero and one. A strict whole-word rule also drops `Latte5` and `Frolatte`. Word starts
preserve the former. Section matches can include sides, toppings or unrelated prices.

For “breakfast taco”, 36 name hits at 27 venues cost at most $10 and were observed within 45
days. Of those, 30 hits at 22 venues also had the breakfast label. Searching for “taco” and
applying that label, age and budget found **133 listings at 42 venues**. This supports a
labelled filter experiment. It does not measure precision. Use a blind sample of both retained
and excluded results including multilingual names, plurals, compounds and punctuation.
Keep item results, venue counts, category facets and cursor continuation on the same predicate.

### Price-change candidates

The [history endpoint](../../apps/api/routes/items.py#L80) follows one accepted node.
[Native keys](../../apps/menu_pipeline/menu_writes.py#L440) are local to a version. Corrections to
a model answer can produce multiple revisions for a single observation. A later absence can
reflect a new version. For a separate test of cross-capture matching I used these steps.

1. Start at distinct price pages of placed items and variants in the Dec 2 Gold data. Within
   each subject, root, source record and source kind take the nearest earlier observation
   on a different source version with a lower stream revision. Order by time then revision
   descending. Require that predecessor to be published. This gave 560 pairs at 376 venues.
2. In each pair require a unique match on trimmed, lowercased item, section and variant names,
   preserving currency, channel, service period and validity. In this cohort the prices
   were USD with unspecified channel and no other context. Keeping structural sections
   gave 27,597 matched keys and 760 changes at 83 venues.
3. All compared pairs had different interpretation versions. I therefore replayed **both**
   sides using the current verifier, reader, validator and shape functions. All 1,120 pages
   were usable. The 948 model pages had matching extractor keys and saved answers, and
   172 pages used JSON-LD. All 760 changed pairs reproduced both amounts, and all 26,837
   unchanged pairs retained their amounts.
4. Exclude the “Unsectioned” group and require the current key to match one served price on
   that page. This set aside 1,085 ambiguous keys and left 24,645 one-to-one matches at 352
   venues. Of these, 626 at 80 venues changed (568 model and 58 JSON-LD), with 521 increases
   and 105 decreases. Ninety-four differed by over 25% of the earlier amount.
5. Require identical requested menu URL and final endpoint. This leaves 24,155 matches with
   621 differences. All five excluded changes had a different target and exceeded 25%.
   Also exclude keys repeated within a venue across the matched set. Of 23,718 comparable
   pairs, **600 changes at 78 venues** survive. Observations in this final set were 21–51
   whole days apart.

I verified both price-token locations for each of these 600 changes. Masking the amount left
the same block text on 566 pairs. On 446 pairs the block contained only the price. Requiring
an exact match of the masked block **and** its immediately preceding and following blocks
left 411 changes across 59 venues. All 600 lacked item descriptions on both sides. The five
venues with the most changes accounted for 208 of 600, while the median affected venue had
two. Group the review by venue and sample unchanged items from the same source alongside the
changes. Treat a matching text window as supporting evidence only.

This test compares two source readings and checks the current selection. It does not reconstruct
the prior public release. A portion, included extras, discount or channel can change under an
identical name. Review pairs with both excerpts and source dates, count unmatched and ambiguous
items, and report the interval between observations. Do not infer a transaction price, precise
change date or city inflation rate.

## HTTP checks and performance

I served the restored reference through the built API with loopback HTTP in its isolated
network. A limit of 200 across the venue walks yielded 105 pages total. Current (9,996),
menu (1,233), no-menu (8,763) and broad indexed (693) sets agreed with separate database reads.
There were no cursor duplicates. Counts from the city and both grid walks agreed.

- All 1,233 menus returned 200. I decoded the item IDs and compared the multiset of source
  record, amount, currency and state with Gold. All 99,550 priced nodes had distinct IDs and
  there were zero missing or extra tuples. This comparison does not check every displayed name.
- A seeded sample (4662) included 48 venues without menus and 100 node histories. All 48
  returned empty menus and all 100 trails contained the expected current price. For the
  full menu walk and these samples all 1,381 conditional requests returned empty 304s.
  [Validation](../../apps/api/cache_validation.py#L52) runs after reading the response. It saves
  transfer. Follow the [client agreement](../adr/0023-menu-browsing-and-http-validation.md#L47)
  and compute elapsed age from the observation timestamp on a cache hit.
- For `/v1/price-index/area/items`, walks of both sorts at limit 200 returned 58,391
  distinct IDs across 693 venues in the wide rectangle. Elapsed time was 20.2 seconds in
  price order and 84.0 in typical order. The small rectangle returned 8,426 distinct IDs at
  138 venues in 1.1 and 2.7 seconds respectively. Each total matched its area aggregate.

The wide rectangle was `29.9,-98.3;29.9,-97.2;31,-97.2;31,-98.3` and the small one was
`30.25,-97.75;30.25,-97.70;30.30,-97.70;30.30,-97.75`. The following is a separate
latency sample, one warm-up then 20 round-robin serial GETs with an httpx keep-alive client.
Times are client milliseconds through receipt of the body, with nearest-rank p95. Local
amd64 and other test activity limit comparisons to a live Pi. This measured neither network
latency to Austin users nor peak concurrency.

| GET under `/v1` | Median ms | p95 ms |
| --- | ---: | ---: |
| `venues?has_menu=true&limit=50` | 63.3 | 70.8 |
| `price-index/cells`, 0.05°, limit 200 | 9.2 | 11.3 |
| `venues/21105/menu` | 12.1 | 14.7 |
| First variant history at that venue | 118.7 | 133.5 |
| `venues/category-facets`, unrestricted | 86.8 | 106.3 |
| Same query, wide boundary | 520.0 | 583.4 |
| `venues`, wide, indexed only, `q=taco`, limit 50 | 91.9 | 132.4 |
| `price-index/area`, wide | 491.8 | 511.7 |
| `price-index/area/items`, wide, price | 72.8 | 85.1 |
| Same, typical, first page | 785.3 | 828.7 |
| Same, typical, second page | 297.6 | 320.4 |
| Same, typical, small, first page | 113.6 | 122.4 |

### Measured implementation options

I substituted alternative reads within separate Python processes, held the source data fixed
and compared full return values. These are **experiments only**. SQL counts use SQLAlchemy
`before_cursor_execute`. The medians below include Python work and database calls and exclude
HTTP. Other work including the replay ran concurrently. Use each pair together, separately
from the HTTP measurements.

| Operation | SQL calls before → trial | Median ms before → trial | What changed |
| --- | ---: | ---: | --- |
| [Fetch planning](../../apps/menu_pipeline/page_bronze.py#L294) | 4,922 → 4 | 4,275 → 209 | Latest page per record and newest capture per URL in two set reads |
| [Extraction planning](../../apps/menu_pipeline/menu_writes.py#L379) | 2,867 → 4 | 1,403 → 304 | One read of latest LLM stream heads |
| [Placement](../../packages/helios_core/gold/price_index.py#L252) | 4,010 → 3 | 1,226 → 132 | Resolve the needed evidence IDs with the existing [bulk helper](../../packages/helios_core/provenance/contracts.py#L489) |
| [Selection and projected fields](../../packages/helios_core/gold/refresh.py#L208), sample of 2,288 | 24,109 → 10,496 | 23,348 → 6,663 | Reuse page inputs and index candidates by path and target per read transaction |
| [Wide facets](../../apps/api/routes/venues.py#L412) | 13 → 4 | 931 → 205 | Stream coordinates once, preserve polygon checks, pass confirmed IDs as a bound array |
| Small facets | 5 → 4 | 92 → 39 | Same |
| [Wide aggregate](../../packages/helios_core/gold/price_index_read.py#L280) | 2 → 2 | 607 → 436 | For the explicit `all` category, skip the SQL branch computing course groups |
| Small aggregate | 2 → 2 | 75 → 54 | Same |

**Queue and placement checks.** Three repetitions per method, alternating order. The first
three rows sum to 11,799 → 11 calls for one invocation of each. They run at different
frequencies. The fetch planner considered 3,122 records and 1,798 targets with four due.
Keep newest observation and version descending, first evidence ID ascending and every capture
outcome in the per-URL maximum. Results also agreed 60 days later with all targets due.
For LLM heads use highest stream revision per record and kind for the required root. Results
agreed with both 2,863 reinterpretations and 2,863 up to date. Placement matched all families
and skip counts. Test missing evidence, ties, remaps, withdrawals and changes between batches.
Keep the last check at write time and bound in-memory maps to each plan.

**Selection check.** I ranked families by row count descending, source record then subject,
taking the largest and every 50th. The 37 families had 2,090 items, 198 variants, 1,917
model and 371 JSON-LD prices. I reconstructed requests from the stored grain and compared
the full selection and row values including evidence and ancestor names, in fresh read-only
repeatable-read transactions, three alternating comparisons. The trial indexed
[canonical paths](../../packages/helios_core/domains/menu/selection.py#L348) with a distinct
ambiguous outcome, and [page price candidates](../../packages/helios_core/domains/menu/selection.py#L711)
by node, preserving order. It reused a few recent stream heads, current-scope results and
record versions. Enumeration, insertion and course projection are separate. Before using
this approach on a writer, establish one consistent read view and test context intersections,
pinned bases, ambiguous paths, changes of scope, corrections and concurrent writes. Keep the
historical selector independent and compare complete rebuilds.

I then ran the same prototype over **all 99,635** rows of the replay before the label step.
Given each stored request and refresh time, I ran the selector and compared all 33 fields
returned by `_row_values` to the stored row. There were **zero mismatches**. The excluded
fields were the row ID, course and labeller. This took 289 seconds and 454,833 SQL calls
in a separate read-only transaction. It checks existing requests. It cannot detect missed
requests or predict the time of a whole rebuild including enumeration, writes and rollups.

**Map checks.** Seven timed comparisons after warm-up, alternating order. The facet prototype
preserved the Decimal polygon rule, using a bounding box, `yield_per=1000` and
`unnest(bigint[])` for the confirmed set. The aggregate trial retained the original SQL
for the requested group. I checked equal results for both rectangles, a self-intersecting
polygon, an empty area, USD, and combinations of category, menu flag, indexed-only and name.
Keep counts over all eligible venues before pagination. For
[typical order](../../packages/helios_core/gold/price_index_read.py#L574) the first page
computes the pivot and the cursor retains it. Each page still ranks the full filtered set.
Compare full ordered walks, ties, cursor continuity and memory on ARM before changing it.

## Full replay and release gate

I restored another copy of the December 2 work database in the isolated cluster, reset its
admission fence per the runbook and used the pinned worker with a scratch copy of saved
answers. The archive and local model inputs were mounted read-only. No Pi, public database,
live fetch, external model request or real swap was involved. The gate's `public` argument
was the unmodified historical **work** snapshot.

- [No-model extraction](../../apps/menu_pipeline/extract.py#L98) saw 2,863 due records, every
  one due to reinterpretation. The interpretation key changed from
  `0706c600f863ec22a3531c12` to `c6eb06c846518eadbf9186fe`. All 2,863 completed with saved
  page answers, no failed pages, no refused model calls, 382 JSON-LD pages, 46 empty results
  and 568 flagged. The run took about 67 minutes. “Flagged” is a review signal.
- The existing [spot-check query](../../apps/menu_pipeline/spot_check.py#L53) returned zero
  candidates for that replay window. It selects the first published model page of a source
  version and intentionally excludes reinterpretations. Keep that unbiased sample intact.
  Produce a separate prioritized difference report even when the random packet is empty.
- A dry run of the [course step](../../apps/menu_pipeline/label_courses.py#L3) found 27,784
  current named sections pending. I ran a Gold rebuild before inserting any labels. I then
  inserted the 27,784 results on the disposable candidate only, including 9,883 abstentions.
  The next dry run reported zero. I used the same Gold business instant
  `2026-12-02T06:03:17.810456Z` for the builds. The new interpretations were accepted on
  December 12. A fixed effective instant controls eligibility under the current selector.
  It does not reconstruct the information known on December 2.

**Difference report.** Comparing the multiset of placed venue, source record, target kind,
section, item, variant, amount, currency, context and source kind across all served rows
yielded 144 additions and 59 removals. Zero venues gained or lost a menu. The entire net
gain of 85 rows came from records `20939` (124 → 186) and `21138` (116 → 139). The count
of distinct price evidence IDs in each record rose by 25 and 6 respectively. There were
54 more shared model/JSON-LD price locations. For example, both the English and Chinese
fries entries on record `20939` cited price evidence `529263` for $5.99 with different
name evidence. Review alternate display names and variants before equating more rows with
more coverage.

### What the release gate accepted

I ran the [gate CLI](../../apps/menu_pipeline/swap_gate.py#L1) against each completed build.
These were controlled runs of the component commands. The [monthly wrapper](../../apps/menu_pipeline/batch_loop.py#L465)
would go from rescore straight to the Gold rebuild. I exercised its orchestration separately
with stand-ins. The course step remains an owner decision.

| Measurement | Dec 2 reference | Replay without labels | Replay after labelling and rebuilding |
| --- | ---: | ---: | ---: |
| Current menu price rows | 99,550 | 99,635 | 99,635 |
| Rows with a pinned label decision | 99,550 | 0 | 99,635 |
| Rows with a specific course | 67,819 | 0 | 67,866 |
| Rows with a recorded abstention | 31,731 | 0 | 31,769 |
| Menu venues / indexed venues | 1,233 / 693 | 1,233 / 693 | 1,233 / 693 |
| Placed prices | 58,391 | 58,476 | 58,476 |
| City median | $10.95 | $10.95 | $10.95 |
| General index rows | 421 | 421 | 421 |
| Course index rows | 649 | **0** | 649 |
| Gate versus reference | Baseline | Pass | Pass |

**Checking for pending work alone is insufficient.** Of all 27,784 new section decisions,
15,402 named sections backed displayed prices. Between recording the decisions and finishing
the rebuild, the SQL found zero missing decisions and **99,635** prices whose projection did
not match the stored decision. After the rebuild those mismatches fell to zero. Compare
`missing_pin`, `prices_missing_pin` and `projection_errors` in the [SQL](sql/2026-12-12-price-audit.sql)
at the [applicable pin](../../config/course_pin.json). The query embeds the pin from this
checkout. Compare the count of eligible sections, abstentions, index groups and placed venues
with the previous release too. A completely empty slice can have zero mismatches.

**Order changed even with identical prices.** Sorted row digests matched across the two
candidates for the general index and the current menu, excluding generated IDs and refresh
timestamps and, for the menu, the two course fields. Using the [typical order](../../packages/helios_core/gold/price_index_read.py#L452)
over the wide rectangle and the same 1,095-cent pivot, both lists had the same 58,476 unique
amount and item keys. Without labels all rows fell into the first group. With labels 45,700
remained there, 4,591 were in drink, 3,512 in alcohol and 4,673 in extras. Drinks at
drink-led venues can stay in the first group. **12,776 changed group**. The first difference
was at position 19. The first 20 had 19 keys in common and the first 200 had 189. The public
course filter is still deferred, so this test matters even before that filter ships.

**Repeat check.** On the rebuilt copy, the archive checker verified 4,418 files, 7,831 capture
hashes and 193,479 spans. It found the same two image, one bin and twelve PDF review candidates.
Of 99,635 prices, 98,914 had a recent successful read with the same segmented text. Rerunning
`extract --no-model` and `rescore` found zero due and 2,863 up to date. Counts remained 37,883
menu pages, 83,546 section decisions, 1,414,490 price observations and 605,566 Bronze evidence
records. No withdrawal was requested by either pass.

### Where the rebuild spends time

One instrumented run of the second build took **1,131.61 seconds** on the local worker and
executed 1,306,327 SQL statements as counted by SQLAlchemy. No production performance estimate
is implied. Other work ran on the same machine. The stage times below exclude setup and commit.

| Stage | Seconds | SQL calls |
| --- | ---: | ---: |
| Enumerate eligible requests | 173.88 | 257,111 |
| Select, label and write current menu | 952.93 | 1,045,192 |
| Price index including placement | 2.87 | 4,018 |
| Venue categories | 1.65 | 5 |

The largest repeated reads included 239,138 version lookups, 223,733 node-path queries and
223,733 applicability reads. Each price can also require its ancestor names. The
[read-only prototype](#measured-implementation-options) gives a starting point for reducing
this work. Retain the existing deterministic order and failure atomicity. Benchmark whole
builds and compare complete output on the target hardware before estimating a new schedule.

## Follow-up integration check

This is a separate check of two draft changes to the [release process](../rfc/0002-reliable-menu-releases.md).
The historical measurements above use the original checkout. The review branch excludes
the seven local edits, so its test count differs from the 2,422 in the original scan.

I previewed [#269 at `9a89fc79`](https://github.com/First-Helios/First-Helios/pull/269)
with [#272 at `69e017b8`](https://github.com/First-Helios/First-Helios/pull/272)
using `git merge-tree`. The only content conflict was in `test/test_batch_loop.py`.
Both sides added a parameterized test at the same position. In a temporary copy I kept
both functions, each with its own `@pytest.mark.parametrize` decorator. That preserves
the checks for invalid gate reports and for failed course steps. I ran the following
suites with strict database tests on an isolated PostGIS test database.

```sh
python -m pytest -q -ra test/test_batch_loop.py test/test_gate_artifact.py \
  test/test_menu_section_course.py test/test_run_report.py test/test_swap_gate.py
```

All **91 tests passed** with one existing deprecation warning. No fix branch was changed.

I also called `swap_gate.verdict` with the [replay totals](#what-the-release-gate-accepted)
and synthetic, identical sets of 1,233 menu venues. I held the general index at 421 rows,
the indexed venue count at 693, the median at 1,095 cents and the candidate at 58,476
placed prices. The reference had 1,070 index rows. Only the last case below simulates
a new loss. These are verdict function tests, separate from the actual two database builds.

| Candidate | City / fine / wider course rows | Total index rows | Original gate | Proposed gate |
| --- | ---: | ---: | --- | --- |
| Labelled replay | 3 / 468 / 178 | 1,070 | Pass | Pass |
| Replay without labels | 0 / 0 / 0 | 421 | Pass | Stop |
| Breakfast missing, drink and alcohol retained | 2 / 350 / 129 | 902 | Pass | Pass |

At this revision #269 groups rows by `area_kind` and `category_kind`. All three
`course` groups still have rows without breakfast. The lost breakfast rows are one
city row, 118 fine cells and 49 wider cells. Add a fixture covering the loss of one
`category_key` while its siblings remain populated. Compare the keys within currency
and area type and handle an intentional pin change explicitly.
