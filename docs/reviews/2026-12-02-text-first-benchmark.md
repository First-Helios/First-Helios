# Text-first extraction benchmark, 2026-12-02

**Question (owner, 2026-12-02).** Today the LLM extracts first and the derived HTML stages
follow it. Can a fast, generic text toolkit extract new pages first, with the LLM collecting
what the toolkit misses and spot-checking the rest? The owner asked to benchmark the LLM on
low-match pages before any fork. The fallback runs on chunks only, and the benchmark sets the
thresholds. The goal is to beat the LLM, with 0.85 of its performance as the acceptable floor
for the speed gain.

**Answer, on dev (tuned, so optimistic).**

- **The toolkit alone, with no model calls, reaches 0.819 usable prices against the LLM's
  0.826.** That is 99 % of the LLM. Its kept-item precision is 0.875 against the LLM's 0.805.
  Its accepted-price precision is 0.856 against the LLM's 0.886.
- **The cascade beats the LLM.** The toolkit runs first, then the saved LLM answers for only
  the chunks the toolkit left unclaimed.
  - At t = 0.5, it reaches 0.840 usable with 11.2 % of the chunks.
  - Sending every chunk with any unclaimed price block, it reaches 0.853 with 42 %.
- **The self-check works.** The share of a page's price blocks the toolkit claims predicts
  when the toolkit fails, and that share is what decides which chunks the LLM sees.
- **At scale, the toolkit agrees with production.** On 2,805 stored production pages it finds
  84 % of the LLM's accepted prices, and 91 % on the median page. The cascade finds 87–92 %
  with 11–36 % of the chunks. The toolkit takes 0.2 s per page on one CPU core. The LLM takes
  about 4–5 s per chunk on the laptop GPU.

Nothing here is wired into production. The toolkit is an experimental module that proposes
rows. Changing the order of extraction is an ADR-0013 amendment (see
[Next steps](#owner-decisions-and-next-steps)).

## How extraction works today, and what the toolkit changes

Per page, production segments the HTML into blocks, then chunks them and sends each chunk to
Qwen3-4B. The model's rows then go through `page_template.llm_stream`:

1. repairs and stitching;
2. the validator (a row is accepted only if its name and price are found in the page's own
   text);
3. [5b] price resolution;
4. [5d] the page template, learned from the accepted rows;
5. duplicate removal;
6. [5c] sections.

JSON-LD is a separate deterministic stream. Before this work, the model was the only source of
items apart from JSON-LD. Everything after the model checks or extends the model's rows. The
one seedless route, `card_shadow`, proposed 14 of 3,273 expected prices.

`packages/helios_parsing/text_toolkit.py` proposes rows in the model's own output format
(`ExtractorOutput`). The proposals then go through the **same** `llm_stream`: the validator
judges them, and [5d] can learn templates from them. The cascade is
`llm_stream(blocks, [toolkit rows, *saved answers of the unclaimed chunks], html)`. It replays
exactly, with no new model calls.

### The toolkit (text-toolkit-v5, one universal set)

- **inline:** one block prints a name and then its price or prices ("Nachos .... $12").
  - Extra prices become variants.
  - A long prefix is cut at its first separator: "wink burger w/ brie, … 14" gives "wink
    burger".
  - A prefix that reads as a description takes its name from the block above. "Toasted bread
    … Regular 3.39 With Cheese 4.48" under "Garlic Bread" gives two variants.
- **next_price:** a run of price lines takes its name from the blocks before it, back to the
  previous price. Price lines are blocks printing only prices and short labels: "$6.50",
  "$6.00/cup", "Cup $3.24 | Large $10.24".
  - When several blocks could be the name, it takes the one sharing the page's dominant name
    signature (tag and classes), else the nearest. Class signature is the strongest signal in
    ADR-0021.
  - Labeled runs whose labels are not sizes are dishes ("Sausage & Egg $4.00" under a
    heading).
- **Filters:**
  - badges, meaning short texts the page repeats three or more times ("NEW");
  - names the page proposes in three or more places ("Preview", "From");
  - menu notes and add-on lines ("available for an additional", "Add avocado", "Happy Hour
    7am-10am");
  - addresses;
  - alt-text suffixes ("Ceviche photo");
  - text the price reader cut ("SAUSAGE(540 cal").

There are no per-site or per-platform rules and no manual entries. Seven unit tests are in
`test/test_parsing_text_toolkit.py`.

## Data

All runs were read-only: stored HTML and bundles, saved production answers and labels. There
was no database, no fetch and no model call. The scripts are in the main checkout's
gitignored `var/text-first/`.

- **Dev, labeled:** 434 distinct item-labeled menu pages on this machine, rebuilt from the
  evaluation corpora. Per page the newest label wins (labels-v10.2 > v10.1 > v10 > v9 >
  adjudicated > blind). 421 have saved production answers and 330 of those are scorable.
  - Groups: P5-5/8/10/12/14/16, spike, P5-26, and the P8-12 and P8-21 held-out draws.
  - The P8-17 "420 item-labeled pages" were rebuilt this way, because the original loader was
    deleted with its worktree. The Pi has the same answer store and no copy of the loader.
- **Answers:** `var/replay/menu-extract/da2402072457a291`, extractor
  `qwen3-4b-instruct-2507-q4_0@e0ba675d86ab;prompt-v2.4;chunk-v2.3;segment-v2`: 2,805 page
  records.
- **Production corpus, unlabeled:** every stored `menu-page` bundle with saved answers. That is
  2,805 distinct page texts, 2,082 of them with LLM-accepted prices.
- **Scoring:** the §8 counters of `evaluation.score_verdicts`.
  - Usable = gold prices delivered.
  - Accepted-price precision = exact accepted priced rows out of all accepted priced rows,
    counting rows that match no gold item.

## Results on dev (330 scorable pages)

The toolkit was tuned on these pages in five rounds. Each round fixed error classes read from
samples (`diag.py`, `fps.py`). So the figures are optimistic, like any dev figure.

| Toolkit | Usable | Kept-item precision | Accepted-price precision | Cascade usable (any) | Chunks sent |
|---|---:|---:|---:|---:|---:|
| v1: inline + name-then-price | 0.689 | 0.730 | 0.760 | 0.808 | 52.5 % |
| v2: price lines, badges, name signature | 0.760 | 0.815 | 0.788 | 0.831 | 38.3 % |
| v3: a lone "Nachos 12" is a dish, "Small 8" a size | 0.784 | 0.817 | 0.792 | 0.826 | 34.6 % |
| v4: notes, descriptions, cut text | 0.803 | 0.865 | 0.839 | 0.850 | 41.8 % |
| **v5: dish runs, prose, addresses** | **0.819** | **0.875** | **0.856** | **0.853** | 42.1 % |
| LLM (production) | 0.826 | 0.805 | 0.886 | n/a | 100 % |

Price accuracy (the amount is right when the item matches) is 0.986 for the toolkit and 0.991
for the LLM.

**By format** (v5, usable: toolkit / LLM / cascade):

| Format | Toolkit | LLM | Cascade |
|---|---:|---:|---:|
| html_list, 262 pages | 0.832 | 0.829 | 0.862 |
| html_cards, 51 pages | 0.762 | 0.828 | 0.815 |
| price_list, 11 pages | 0.895 | 0.887 | 0.947 |
| html_inline, 6 pages | 0.520 | 0.659 | 0.599 |

**Most recent held-out draws vs older sets** (v5):

| Pages | Toolkit usable (precision) | LLM | Cascade (any) | Chunks |
|---|---|---|---|---:|
| P8-12 + P8-21, 55 pages | 0.878 (0.889) | 0.850 (0.905) | 0.891 (0.867) | 37.5 % |
| Older sets, 275 pages | 0.809 (0.851) | 0.822 (0.883) | 0.847 (0.836) | 42.9 % |

These 55 pages are the least tuned on: four of the 39 pages read with `diag.py` came from
them, and the all-page `fps.py` sample included their rows. They are still not a clean
held-out set (see [Caveats](#caveats)).

### B3: which chunks the LLM sees

A chunk is sent when the share of its price blocks that the toolkit left unclaimed is at
least t:

| Rule | Usable | Accepted-price precision | Chunks sent |
|---|---:|---:|---:|
| toolkit only | 0.819 | 0.856 | 0 % |
| t = 1.0 (fully unclaimed chunks) | 0.825 | 0.856 | 3.4 % |
| t = 0.75 | 0.829 | 0.853 | 6.2 % |
| **t = 0.5** | **0.840** | **0.851** | **11.2 %** |
| t = 0.25 | 0.848 | 0.846 | 22.8 % |
| any unclaimed block | 0.853 | 0.840 | 42.1 % |
| LLM on every chunk | 0.826 | 0.886 | 100 % |

Two variants of the rule were also checked:

- **The LLM's rows first, or the toolkit's first:** identical results. Duplicate removal does
  not depend on order.
- **The full LLM, without toolkit rows, on low-claim pages:** at most +0.004 usable.

**The self-check is the page's claimed share** (v5, usable prices):

| Claimed share | Pages | Toolkit | LLM | Cascade |
|---|---:|---:|---:|---:|
| < 0.30 | 10 | 0.090 | 0.421 | 0.421 |
| 0.30–0.50 | 13 | 0.707 | 0.812 | 0.832 |
| 0.50–0.70 | 39 | 0.722 | 0.800 | 0.839 |
| 0.70–0.85 | 49 | 0.800 | 0.806 | 0.852 |
| 0.85–0.95 | 97 | 0.867 | 0.862 | 0.883 |
| ≥ 0.95 | 120 | 0.866 | 0.830 | 0.864 |

The share tracks the toolkit's real recall. On pages it claims almost entirely, the toolkit
beats the LLM.

### B2: the LLM on the pages where the toolkit fails

On the 46 pages where the toolkit alone is below 0.5 usable (2,534 gold prices: 29 list, 14
cards, 3 inline):

| Route | Usable |
|---|---:|
| Toolkit | 0.252 |
| LLM | 0.494 |
| Cascade | 0.421 |

The LLM still collects about twice what the toolkit does on unknown formats, which is the
owner's reason for keeping it. The cascade loses part of that gain: a toolkit row with a wrong
name marks its price block claimed, and that chunk never reaches the LLM. This is the
toolkit's precision gap showing up as a recall cost. It is the next thing to fix, before
choosing t.

## Results at scale (2,805 production pages, unlabeled)

These figures are agreement with the LLM, not accuracy. The LLM's own accepted-price precision
on dev is 0.886.

- The toolkit finds **0.842** of the LLM's 123,713 accepted prices.
  - Per page, the quartiles are 0.70, 0.91 and 0.98.
  - 18 % of the toolkit's rows are not the LLM's. How many of those are right was not
    measured; it needs a labeled sample.
- The cascade:
  - sending every chunk with any unclaimed block, it finds **0.922** of the LLM's prices with
    36 % of the chunks;
  - at t = 0.5, it finds **0.874** with 10.8 % of the chunks.
- **Speed:** 0.198 s per page median and 1.15 s at p95, on one core, including the whole
  interpretation. 2,805 pages took 950 core-seconds. The 2026-11-24 record measured the LLM on
  the laptop GPU at about 4–5 s per chunk.

**The process per page.** One process carries a page when it gives at least 80 % of the
page's accepted rows. A page is complete when it claims at least 0.95 of its price blocks.

| Page process | Pages | Toolkit finds, of the LLM's prices |
|---|---:|---:|
| next_price, complete | 599 | 0.939 |
| next_price, partial | 815 | 0.853 |
| inline, complete | 177 | 0.649 |
| inline, partial | 172 | 0.629 |
| mixed, complete | 89 | 0.857 |
| mixed, partial | 212 | 0.742 |
| LLM fallback (claimed < 0.5) | 295 | 0.489 |
| no price blocks | 446 | (3 pages hold 195 LLM prices) |

"Inline, complete" pages agree least while the toolkit claims every price. The two routes
name the same prices differently, and agreement is computed on exact normalized names. Dev's
inline-heavy price_list pages score the toolkit above the LLM, so this is mostly naming
disagreement. It still needs a labeled sample before anyone relies on it.

## External menu list (venue level)

The free AllMenus dump (`jdnvn/menu-items-allmenus` on Hugging Face) was saved to the main
checkout's `var/external/`. It is Apache-2.0, holds 308k items from 2024 or earlier, and has
names only, with no prices.

- 327 Austin restaurant names; 211 match a Helios venue and 50 a venue with a menu.
- On those 50, Helios has 0.37 of AllMenus' item names.
- Most low-match venues are wrong-page or wrong-place problems in discovery, not extraction:
  - Taco Bell uses a promo page;
  - RA Sushi uses a blog post;
  - Subway uses a nutrition page;
  - Dairy Queen's menu is a DoorDash store in Lebanon.

The list scores the whole collection process. The 161 matched venues that have no menu are
leads for menu-page discovery. It is not precise enough to score item extraction; labels and
the LLM are.

## Caveats

- **Dev only.** Every dev figure was tuned on these pages, so there is no §8 claim. A held-out
  draw scored blind is needed before any decision. The P8-12 and P8-21 rows above are an
  indication, not that test.
- **Wine lists are out of scope in labels, and the LLM prompt skips them.** At least 313 of
  the toolkit's 2,139 toolkit-only accepted rows that match no gold item sit in wine sections
  or carry glass/bottle variants; producer-only lines don't match the check. No wine rule was
  designed, because the owner asked to be consulted first (question 3).
- **Bilingual names.** Chinese-only names ("11.四川凉面") are proposed as they print, while the
  labels take the English name. A small known gap.
- **Toolkit-only rows matching no gold item:** about 2,100 on dev, against about 950 the LLM
  also accepts. `var/text-first/fps.py` samples them. The remaining classes are wine,
  descriptions on card pages, section headings with a price, and add-ons the labels call
  modifiers.

## Owner decisions and next steps

Recommendations:

1. **Hold-out first.** Score text-toolkit-v5, the LLM and the cascade on a fresh draw labeled
   blind (seed, about 50 pages from the P8-20 or P8-23 texts), as §8 draws have been done.
   Nothing gets tuned on it.
2. **Precision before the threshold.** Fix the wrong-name claims that hide chunks from the LLM
   (B2). Then choose t. Today's trade-off:
   - t = 0.5 matches the LLM at about one ninth of the chunks;
   - "any" beats it by about 2.5 points at about four tenths.
3. **ADR-0013 amendment** (stop for review): the extraction order on new pages. It covers the
   toolkit as a first-class extractor (its own `extractor` key and stream), the chunk rule,
   the LLM spot-check sample on toolkit-only pages, and how saved answers and the
   chunk-answer reuse (Amendment 37) carry over.

Questions:

1. Should the next step be the blind hold-out (recommended), or more precision work on dev
   first?
2. Which LLM budget should t aim at: matching the LLM at the fewest calls (t = 0.5), or the
   best usable at about 40 % of calls?
3. **Wine:** may the toolkit skip sections the page itself titles as wine, as the labels do?
   And should that be decided now or later?

### Owner answers (2026-12-02)

1. **The blind held-out comes first**, before more precision work on dev.
2. Not answered yet. The held-out result informs it.
3. **Wine: yes.** The toolkit skips sections the page itself titles as wine, as the labels do.
   This goes in as text-toolkit-v6, measured on dev, then frozen before the held-out draw, so
   the held-out scores the version that would ship.

### Blind held-out (P8-38, 2026-12-03)

Done; see [2026-12-03-text-first-heldout.md](./2026-12-03-text-first-heldout.md).
text-toolkit-v6 (wine sections out of scope) was frozen at `680d1c5` before the draw. On 32
blind-labelled pages:

- the toolkit alone reaches 0.96 of the LLM's usable prices (0.871 against 0.907);
- the cascade at t = 0.25 beats the LLM (0.922) with about a fifth to a third of the chunks.

Question 2 (t) is open, with t = 0.25 recommended.

## Reproduction

From a worktree with the toolkit, against the main checkout's corpora:

```bash
export PYTHONPATH=$PWD
uv run python var/text-first/devset.py                      # 434 pages
uv run python var/text-first/bench.py > out/bench-v5.jsonl  # 70 s, 12 workers
uv run python var/text-first/agg.py out/bench-v5.jsonl          # route tables, by format
uv run python var/text-first/agg.py out/bench-v5.jsonl --extra  # B2, B3, sweep, groups
uv run python var/text-first/corpus.py > out/corpus-v5.jsonl     # 2,805 stored pages
uv run python var/text-first/corpus_agg.py out/corpus-v5.jsonl
uv run python var/text-first/fps.py 220 3                    # toolkit-only error sample
```
