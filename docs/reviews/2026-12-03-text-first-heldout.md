# Text-first extraction: blind held-out, 2026-12-03 (P8-38)

Follow-up to [2026-12-02-text-first-benchmark.md](./2026-12-02-text-first-benchmark.md). The
owner ruled on 2026-12-02 that the blind held-out comes before any precision work. The
toolkit skips the sections a page titles as wine, measured on dev and frozen before the draw.
The LLM budget, the chunk threshold t, is open, and this held-out informs it.

> **Correction (P8-39, 2026-12-03).** This record's cascade figures were scored with a
> self-check that counted wine price blocks: `hoscore.py` loaded an older bench. Corrected,
> v6 at t = 0.25 gets 0.915 usable, 0.894 precision and 31.1 % of chunks (not 0.922, 0.888
> and 32.8 %). The toolkit-alone figures and the choice of t = 0.25 stand. See
> [2026-12-03-text-first-precision.md](./2026-12-03-text-first-precision.md#a-scoring-correction-to-the-p8-38-held-out-record).

**Answer, on 32 scorable held-out pages (1,369 gold prices), labelled blind, nothing tuned on
them:**

- **The toolkit alone, with no model calls, gets 0.871 usable prices; the LLM gets 0.907.**
  - That is 0.96 of the LLM, above the owner's 0.85 floor.
  - The paired difference, −0.036 [−0.090, +0.015], is inside the noise.
  - Its accepted-price precision is 0.901, against the LLM's 0.887.
- **The cascade matches or beats the LLM on a fraction of its chunks.**
  - t = 0.25: 0.922 usable, +0.015 over the LLM, at the LLM's precision, with 33 % of chunks.
    Without one outlier page the share is 21 %.
  - t = 0.5: 0.898 usable, −0.008, with 25 % of chunks; 10 % without the outlier.
  - Any unclaimed block: 0.928 usable, +0.021, with 44 % of chunks.
- **No route differs from the LLM at 95 % on usable prices.** With 32 pages the choice of t is
  a cost decision, not an accuracy one. The ranking is the same as on dev.

**Decision for the owner: t.** The recommendation is **t = 0.25**, re-checked after the
precision work. See [The decision on t](#the-decision-on-t).

## What was frozen, in order

| Step | What | Record |
|---|---|---|
| 1 | text-toolkit-v6, measured on dev, then frozen | commit `680d1c5`, `text_toolkit.py` sha256 `2cf9ef0d…dd75d` |
| 2 | Pool: 669 page texts on 342 hosts | `pool.json` sha256 `a23e720c…8437e` |
| 3 | Draw: 50 pages, seed 20261202, at most one page per host | `draw.json` sha256 `2db302da…3e8751` |
| 4 | Blind labels: 10 labellers, 1 correction, then frozen | manifest sha256 `82d13ef0…a8618b` |
| 5 | Scoring: toolkit v6, LLM, cascade sweep | `score.jsonl`, `report.txt` |

`hoscore.py` asserts the toolkit's file sha256 and every label's sha256 before scoring. All
artifacts are in the main checkout's gitignored `var/text-first/p8-38/`: the scripts,
`heldout/set/` (draw, pages, blocks, saved answers, frozen labels), `label/` (the labellers'
folders) and the reports.

## Step 1: text-toolkit-v6 (wine sections out of scope)

The labels don't score items under a section heading that `output.wine_section` calls wine
(ADR-0013 Amendment 15), and the model prompt skips wine lists. v5 accepted 624 priced rows
on such label items on dev; the LLM accepted 305. They count as rows matching no label.

v6 follows the nearest heading above each row's name, as the labels' `section` does.

- **What counts as a heading:**
  - an h1–h6 line;
  - or, as in `page_template.under_wine`, a short unpriced line (at most 4 words) that no
    proposal names and that is not a comma list. A comma list is an ingredient line such as
    "aperol, la marca prosecco".
- **Opening and closing a wine section:**
  - A wine heading opens a wine section. An h1 never opens one, since it titles the page
    ("wink wine bar").
  - An hN wine heading closes at the next h1–hN line, including one in chrome.
  - Any other wine heading closes at the next heading of any kind.
- **What happens to the rows:**
  - Rows named inside the section are emitted under the wine heading, as the model does.
  - `rows_of` drops them, and [5d] adds nothing below them, because `raw_sections` sees them.
    Dropping the rows outright instead left the template adding the wine list back.
  - The section's price blocks leave the self-check's denominator (`Scan.out_of_scope`), so
    skipped wine never sends a chunk to the LLM.

There are no per-site rules. Two unit tests were added (9 in total). `make ci` passes; the
database tests were skipped because no local PostgreSQL was available.

**v5 → v6 on dev** (330 scorable pages, the same harness as the 12-02 record):

| | v5 | v6 |
|---|---:|---:|
| Toolkit usable | 0.819 | 0.817 |
| Toolkit kept-item precision | 0.875 | 0.889 |
| Toolkit accepted-price precision | 0.856 | **0.875** |
| Toolkit rows on label-wine items | 624 | 165 |
| Matched (scored) toolkit rows | 20,467 | 20,419 |
| Cascade, any unclaimed block: usable / precision / chunks | 0.853 / 0.840 / 42.1 % | 0.851 / 0.858 / 40.5 % |
| Cascade, t = 0.5 | 0.840 / 0.851 / 11.2 % | 0.838 / 0.871 / 10.5 % |
| Cascade, t = 0.25 | 0.848 / 0.846 / 22.8 % | 0.846 / 0.865 / 21.7 % |

Two rounds were tried before v6:

- **Close only on a heading with the opener's tag and classes:** lost 283 scored rows. Menu tab
  lists ("DRAFTS / … / RED WINE") never closed.
- **Close on any heading:** left wine lists open whenever a region line ("Chianti Classico")
  closed them.

The 165 left are mostly card pages where the toolkit takes the section title as an item name
(a precision bug, not a wine one), plus varietal sub-headings the labels treat as sections.

## Step 2: the pool

Distinct texts of every stored `var/replay/menu-page` bundle, from disk only. There were no
database reads, fetches or model calls.

| Step | Texts |
|---|---:|
| Stored bundles: 4,418 files, 2,891 distinct texts | 2,891 |
| With saved answers (extractor `da2402072457a291`), one per chunk | 2,805 |
| Minus the 434 dev pages' text hashes | 2,384 |
| Minus `seen-hashes.txt` (9,311 texts labelled before P8-21) | 1,780 |
| Minus P8-12's labelled and traced text hashes | 1,780 |
| Minus earlier-draw hosts: P8-21 exclusions, P8-21 and P8-12 draw hosts, P8-12 audited URLs (213 hosts) | 1,016 |
| Minus every host with a dev page (402 hosts; stricter than P8-21) | **669 (342 hosts)** |

The last step excludes the venues whose pages the toolkit was tuned on. A stricter variant,
which dropped every host with any seen page, left 182 pages on 80 hosts and was not used.

## Step 3: the draw

Seed 20261202, date-based like P8-21's 20261101. The pool was sorted by text hash, shuffled,
and the first page of each new host taken, 50 pages in all. `hodraw.py` checks that every
page re-segments to its stored blocks and refuses to redraw.

## Step 4: blind labels

There were ten sonnet labellers, L01–L10, balanced at about 1,120–1,680 blocks each.

- Each got the P8-21 brief unchanged (sha256 `6d18ea5f…`, checked in every folder), only its
  own `blocks/`, and an empty `labels/`.
- None saw toolkit or LLM output. Scoring ran only after the freeze.
- Two labellers (L01, L09) left their generator scripts in `/tmp`, outside their folders.
  Nothing else was written outside the label folders, and the folders hold only the brief,
  the blocks and the labels.

**`holabelcheck`** compares, from page text only, the price tokens a page prints with the
prices labelled. It flagged 7 pages, and each was read:

| Page | Flag | Finding |
|---|---|---|
| 8d1d7b8855ca (Pluckers) | 682 tokens, 49 prices | Per-location specials repeat about 35 times; labelled once as promos. The page has 49 menu price lines, all labelled. |
| 34eb6afcd018 | 21 tokens, 0 prices | The 21 "prices" are street addresses. |
| 3ef476bb8060 | 30 tokens, 0 prices | Nutrition figures. |
| 2132c027c095 | 10 tokens, 0 prices | All add-on lines (rule (c)). |
| 81adcdfb75ef | 43 tokens, 21 prices | "+$" size upcharges are add-ons. |
| 2f2d2fccd30b | 72 tokens, 35 prices | Every price prints twice. |
| 096b0dc522c6 | 1 token, 0 prices | **Corrected.** See below. |

**The correction.** "Kid Beverages are now $2.00 … Choices are: apple juice, …" was labelled
as a pricing note. The brief prices a whole group, and makes a "choices are" list one item,
so the item "Kid Beverages" at 2.00 was added. This used page text only, before the freeze.
It is recorded in `corrections.txt`.

The 50 labels are 48 menu and 2 not_menu pages. 32 menu pages print prices and are scorable.

## Step 5: results (32 scorable pages, 238 chunks, 1,369 gold prices)

The counters are the same as `agg.py`'s (`evaluation.score_verdicts`). Intervals are
page-clustered 95 % (`evaluation.page_clustered`, 4,000 resamples).

| Route | Usable | Kept-item precision | Accepted-price precision | Price accuracy | Chunks sent |
|---|---|---|---|---|---|
| Toolkit v6 alone | 0.871 [0.788, 0.940] | 0.878 [0.788, 0.945] | 0.901 [0.835, 0.955] | 0.994 | 0 % |
| LLM, every chunk | 0.907 [0.856, 0.951] | 0.672 [0.474, 0.859] | 0.887 [0.836, 0.933] | 0.990 | 100 % |
| Cascade, t = 0 (any unclaimed block) | 0.928 [0.878, 0.967] | 0.677 | 0.877 [0.819, 0.929] | 0.990 | 44.1 % [29.2, 53.0] |
| Cascade, t = 0.25 | 0.922 [0.873, 0.962] | 0.687 | 0.888 [0.834, 0.934] | 0.991 | 32.8 % [14.9, 45.4] |
| Cascade, t = 0.5 | 0.898 [0.841, 0.949] | 0.692 | 0.898 [0.841, 0.945] | 0.993 | 24.8 % [6.0, 40.8] |
| Cascade, t = 0.75 | 0.880 [0.798, 0.945] | 0.705 | 0.902 [0.843, 0.947] | 0.993 | 21.8 % [3.1, 38.8] |
| Cascade, t = 1.0 | 0.877 [0.796, 0.943] | 0.844 | 0.901 [0.834, 0.953] | 0.994 | 5.9 % [1.9, 8.6] |

**Paired change against the LLM** (the same pages on both sides, page-clustered):

| Route | Usable | Accepted-price precision | Usable as a share of the LLM's |
|---|---|---|---:|
| Toolkit v6 | −0.036 [−0.090, +0.015] | +0.015 [−0.023, +0.046] | 0.961 |
| t = 0 (any) | +0.021 [−0.005, +0.049] | −0.010 [−0.031, +0.009] | 1.023 |
| t = 0.25 | +0.015 [−0.013, +0.044] | +0.001 [−0.024, +0.023] | 1.017 |
| t = 0.5 | −0.008 [−0.039, +0.028] | +0.011 [−0.020, +0.040] | 0.991 |
| t = 0.75 | −0.026 [−0.082, +0.022] | +0.015 [−0.017, +0.042] | 0.971 |
| t = 1.0 | −0.029 [−0.085, +0.020] | +0.014 [−0.023, +0.045] | 0.968 |

On dev (tuned) the same comparison gives:

- t = 0.25: +0.020 [+0.004, +0.036];
- t = 0.5: +0.012 [−0.005, +0.030];
- any: +0.025 [+0.008, +0.040].

### One page dominates chunks and the LLM's kept-item precision

Pluckers (8d1d7b8855ca, html_cards) holds 72 of the 238 chunks.

- **Why it sends so many chunks:** its location specials print about 35 times, and no menu row
  claims those price blocks. Its claimed share is 0.17, so 43 of its chunks go to the LLM at
  every t ≤ 0.75. Yet the toolkit alone gets 0.980 of its prices, against the LLM's 0.694.
- **Why it drags the LLM's precision:** the LLM keeps 359 rows there that match no label.

Leaving that one page out (31 pages) as a sensitivity check:

| Route | Usable | Paired vs the LLM | Accepted-price precision | Chunks |
|---|---:|---|---:|---:|
| Toolkit v6 | 0.867 | −0.048 [−0.100, −0.003] | 0.923 | 0 % |
| LLM | 0.914 | | 0.898 | 100 % |
| t = 0 (any) | 0.926 | +0.011 [−0.009, +0.028] | 0.890 | 37.3 % |
| **t = 0.25** | **0.920** | **+0.005 [−0.017, +0.025]** | **0.901** | **21.1 %** |
| t = 0.5 | 0.895 | −0.019 [−0.044, +0.007] | 0.913 | 9.6 % |
| t = 1.0 | 0.873 | −0.041 [−0.093, +0.001] | 0.922 | 3.6 % |

Without that page, chunk shares fall back to dev's (t = 0.5: 9.6 % against 10.5 % on dev),
and the LLM's kept-item precision goes from 0.672 to 0.811. The toolkit's ratio to the LLM is
0.948 and its gap becomes just significant. Repeated non-menu price blocks are a self-check
cost to fix in the precision work: they send chunks on a page the toolkit already handles.

### B3: the claimed-share self-check

| Claimed share | Pages | Gold prices | Toolkit | LLM | Cascade (any) | Cascade t = 0.5 | Chunks sent (any) |
|---|---:|---:|---:|---:|---:|---:|---:|
| < 0.30 | 1 | 49 | 0.980 | 0.694 | 0.980 | 0.980 | 59.7 % |
| 0.30–0.50 | 1 | 23 | 0.957 | 1.000 | 1.000 | 1.000 | 100 % |
| 0.50–0.70 | 4 | 139 | 0.619 | 0.842 | 0.863 | 0.770 | 83.3 % |
| 0.70–0.85 | 5 | 432 | 0.847 | 0.919 | 0.935 | 0.884 | 47.8 % |
| 0.85–0.95 | 8 | 345 | 0.919 | 0.942 | 0.928 | 0.919 | 43.9 % |
| ≥ 0.95 | 13 | 381 | 0.927 | 0.906 | 0.932 | 0.927 | 6.9 % |

The share still predicts the toolkit's recall from 0.5 upwards: 0.62, then 0.85, 0.92 and
0.93. On fully claimed pages the toolkit beats the LLM again (0.927 against 0.906). The two
pages below 0.5 are a share computed on non-menu prices (Pluckers) and a doubled-price page.

### B2: pages where the toolkit alone is weak (page usable < 0.5)

There are 2 pages with 96 gold prices.

| Route | Usable |
|---|---:|
| Toolkit | 0.260 |
| LLM | 0.573 |
| Cascade, any | 0.594 |
| Cascade, t = 0.25 | 0.594 |
| Cascade, t = 0.5 | 0.469 |
| Cascade, t ≥ 0.75 | 0.260 |

- **1940b47c8d56** (html_list, 76 gold prices, share 0.59): toolkit 0.329, LLM 0.724,
  cascade (any) 0.750. Above t = 0.5 the cascade gives up most of the LLM's gain.
- **dc344a02e7e3** (html_inline, 20 gold prices): bare inline numbers ("Guacamole & Chips 9")
  that the price reader mostly doesn't read. Every route gets 0.

On dev, the cascade lost part of the LLM's gain on weak pages (0.421 against 0.494). Here it
didn't (0.594 against 0.573), but with 2 pages that is no evidence either way.

**By format** (usable: toolkit / LLM / cascade any / cascade t = 0.5):

| Format | Pages | Toolkit | LLM | Cascade (any) | Cascade t = 0.5 |
|---|---:|---:|---:|---:|---:|
| html_list | 19 | 0.852 | 0.913 | 0.925 | 0.891 |
| html_cards | 11 | 0.930 | 0.928 | 0.964 | 0.944 |
| price_list | 1 | 0.929 | 1.000 | 1.000 | 0.929 |
| html_inline | 1 | 0 | 0 | 0 | 0 |

## The decision on t

The owner's frame is to beat the LLM, with 0.85 of it acceptable for the speed gain.

| Budget | Dev: usable vs the LLM, chunks | Held-out: usable vs the LLM, chunks (without Pluckers) |
|---|---|---|
| Toolkit only | 0.989, 0 % | 0.961, 0 % (0.948) |
| t = 1.0 | 0.997, 3.2 % | 0.968, 5.9 % (3.6 %) |
| t = 0.5 | 1.015, 10.5 % | 0.991, 24.8 % (9.6 %) |
| **t = 0.25** | **1.024, 21.7 %** | **1.017, 32.8 % (21.1 %)** |
| any | 1.030, 40.5 % | 1.023, 44.1 % (37.3 %) |

**Recommendation: t = 0.25.**

- **It beats the LLM.** It is the smallest budget that beats the LLM on both sets and costs no
  accepted-price precision (held-out +0.001). It uses about a fifth of the LLM's chunks,
  roughly 5× fewer model calls.
- **The cost of going cheaper:** t = 0.5 halves the chunks again but falls slightly below the
  LLM on the held-out (0.991; 0.979 without Pluckers).
- **The cost of going wider:** "any" adds only about 0.006 for roughly twice the chunks.
- **What doesn't depend on t:** the toolkit alone clears the 0.85 floor at 0.95–0.96 of the
  LLM. A no-GPU mode is viable, but not at the LLM's recall.
- **Caveats:**
  - None of the held-out differences against the LLM is significant at 95 %. With 32 pages,
    t is a cost choice.
  - The precision work changes which blocks are claimed, so re-check t after it, on dev and on
    this frozen draw (now spent as a test set, so only as a regression check).

**Question for the owner:** which LLM budget should the cascade aim at?

- t = 0.25 is recommended: beats the LLM at about 21 % of chunks.
- t = 0.5: about the LLM's recall at about 10 %.
- Any unclaimed block: best recall at about 40 %.

### Owner answer (2026-12-03)

**t = 0.25, as recommended.** The cascade sends a chunk to the LLM when at least a quarter of
its in-scope price blocks are unclaimed by the toolkit. It is re-checked on dev after the
precision work, and on this draw only as a regression check.

## Next steps (unchanged order)

1. **Precision work on dev** (the held-out is spent). Two items:
   - The wrong-name claims that hide chunks from the LLM (dev B2, and 1940b47c8d56 here).
   - Price blocks a page repeats (Pluckers' location specials), which wreck the self-check
     without being menu prices.
2. **Choose t** with the owner's answer, re-checked after step 1.
3. **ADR-0013 amendment** (stop for review): toolkit-first extraction on new pages, the chunk
   rule with the chosen t, the LLM spot-check sample, and how saved answers and chunk reuse
   (Amendment 37) carry over.

## Reproduction

From this branch, against the main checkout's corpora. The scripts are in the main checkout's
`var/text-first/p8-38/`; run them from a worktree with the frozen toolkit, after copying them
to `var/p8-38/`.

```bash
export PYTHONPATH=$PWD
uv run python var/p8-38/bench.py > var/p8-38/out/bench-v6.jsonl          # dev, v6 self-check
uv run python var/p8-38/agg.py var/p8-38/out/bench-v6.jsonl [--extra]
uv run python var/p8-38/winecheck.py                                     # rows on label-wine items
uv run python var/p8-38/heldout/hopool.py                                # 669 pages, sha a23e720c
uv run python var/p8-38/heldout/hodraw.py                                # refuses: frozen
uv run python var/p8-38/heldout/holabelcheck.py                          # text-only completeness
uv run python var/p8-38/heldout/hoscore.py > var/p8-38/heldout/score.jsonl
uv run python var/p8-38/heldout/hoagg.py var/p8-38/heldout/score.jsonl
```
