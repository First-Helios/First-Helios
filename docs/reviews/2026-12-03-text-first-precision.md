# Text-first extraction: precision work on dev, text-toolkit-v7, 2026-12-03 (P8-39)

Follow-up to [2026-12-03-text-first-heldout.md](./2026-12-03-text-first-heldout.md). The owner
chose t = 0.25 on 2026-12-03 and asked for precision work on dev against the two costs the
held-out found:

- (a) wrong-name claims that hide chunks from the LLM;
- (b) price blocks a page repeats that are not menu prices (Pluckers).

The keep rule: a v7 change stays only if, on dev, cascade t = 0.25 usable does not drop and
accepted-price precision does not drop. The P8-38 draw is spent and was used only as a
regression check. Universal rules only: no per-site rules and no manual entries.

**Answer.**

- **(a) is fixed in large part.** text-toolkit-v7 cuts the toolkit's wrong-name losses on dev
  from 628 to 292 gold prices (all losses 997 → 551). At t = 0.25 on dev (330 pages):
  - Cascade usable rises from 0.846 to 0.869, +0.023 [+0.011, +0.037] paired.
  - Accepted-price precision rises from 0.865 to 0.893, +0.028 [+0.017, +0.040].
  - Chunks sent go from 21.7 % to 23.4 %.
  - On the 47 pages where v6 was weak (B2), the cascade goes from 0.413 to 0.521 and now
    beats the LLM (0.495).
  - The toolkit alone goes from 0.817 to 0.834 usable and from 0.875 to 0.906 precision. It
    is now above the LLM on both (0.826 and 0.886).
- **(b) did not pass the keep rule.** The best universal rule tried takes the 5th and later
  copies of a repeated price block out of the self-check. On dev it costs 1 gold price and
  saves 0.1 pt of chunks. It is kept out of v7 and offered as a variant, **v7r**, for the
  owner to decide (Q1 below).
  - On the held-out draw it does not change prices.
  - It cuts Pluckers' chunks from 43 to 37 of 72, and all chunks from 31.5 % to 29.0 %.
- **Held-out regression check (frozen P8-38 draw, labels 82d13ef0): no drop.** At t = 0.25:
  - usable 0.915 → 0.927, +0.012 [−0.003, +0.036];
  - precision 0.894 → 0.904;
  - chunks 31.1 % → 31.5 %;
  - toolkit alone: 0.871 → 0.894 usable, 0.901 → 0.918 precision.
  - The baselines are v6 re-scored with the self-check corrected (see
    [A scoring correction](#a-scoring-correction-to-the-p8-38-held-out-record)).
- **At scale** (2,805 stored page texts, unlabelled), v7 at t = 0.25 sends **18.1 %** of
  chunks and finds 0.896 of the LLM's accepted prices. 53 % of page texts need no model call
  at all.
- **§8 item recall is the cascade's weak side:** 0.863 on dev and 0.867 [0.797, 0.925] on the
  held-out draw, against the LLM's 0.921 and 0.914 and a bar of 0.85. §8 price accuracy
  passes on every route (≥ 0.984). See [The §8 extraction bars](#the-8-extraction-bars).

The ADR-0013 amendment (toolkit-first extraction) is drafted as **Amendment 38, Proposed**.

## What v7 changes

There are nine rules, each one universal (no per-site rule), and nine unit tests (18 in
`test/test_parsing_text_toolkit.py`). The cost they target: a toolkit row with a wrong name
still claims its price block. That block counts as handled in the self-check, so its chunk
never reaches the LLM.

| # | Rule | Example error it fixes (dev) |
|---|---|---|
| 1 | **The name signature by name-likeness.** Of the signatures printed before at least half as many price lines as the most common one, take the one whose texts read least like descriptions (prose, lower-case start, sentence end), then the shorter. v6 took the block right before each price, which on name / description / price layouts is the description. | "Assortment of fresh sashimi over sushi rice" claimed Chirashi's $27.95 (2056d6fe62b5: 132 → 187 prices) |
| 2 | **Class tokens lose instance suffixes.** Trailing `-`/`_` parts holding a digit are dropped (`kt-adv-heading131_19dca6-08`); hashed names without a separator (`sOQ8RRu`) are kept. | headings that never shared a signature (49b6a15a40ee: 118 → 150) |
| 3 | **An echo is not a name.** A text the previous item printed in its own window, repeated after its price, does not name the next item. | "Wa-Gyu" printed after its price named "Sang-Sun"'s |
| 4 | **The order vote.** When the name signature's candidates come in pairs, a page whose firsts read clearly more like prose takes the lasts (name / price / description layouts). It needs a margin of 3 and a quarter of the pairs, and ignores texts with no cased letters. | 5736c0d83ea9: 82 → 122 |
| 5 | **Section titles are never names.** A header (h1–h6 or `th`) whose signature spans two or more price runs at the median, counting adjacent headers as one (a table's header row), leaves the candidate window. | "BREAKFAST SIDES", "Description" (`th`) |
| 6 | **Lead-ins and nutrition facts are not names.** "Nutritional Info:", "Protein: 18g". | a37310ea6a20: +28 |
| 7 | **A block printing several items gets no row.** A later price is led by words that are not a short label. | an image menu's accessibility paragraph named "Restaurant menu 1 …" (2f8e9a845c2b: +31); "Drip 3.5 / 4.25 \| Pour Over mkt \| Iced Coffee 4.5" |
| 8 | **Recurring labels are options.** In a run of labeled price lines whose labels recur in three or more runs, the labels are variants of the name above, not dishes. | "Tofu: $15.95 / Shrimp: $16.95" under each curry (2a1dd2be611f: +12) |
| 9 | **A price "each" names none of its items.** The price is left to the fallback. | "3.75 EACH" over "BACON \| SAUSAGE \| HAM" |
| 10 | **Prices only in chrome are the menu.** A page printing no price outside chrome but three or more inside it (each price a `<button>`) reads those blocks as content. | 10efc28c8411: 0 → 94 (the LLM's prices; v6 sent no chunk) |

`scan(...).scope` now reports the price blocks the self-check counts. The bench used to
recompute that scope itself, and the P8-38 held-out scorer got it wrong (below).

### Rounds on dev (330 scorable pages; paired change at t = 0.25 against the previous kept round)

| Round | Kept | Toolkit usable / precision | t = 0.25 usable / precision / chunks | B2 t = 0.25 | Paired t = 0.25: usable, precision |
|---|---|---|---|---|---|
| v6 | | 0.817 / 0.875 | 0.846 / 0.865 / 21.7 % | 0.413 | |
| r1 name signature, echo, class ids | yes | 0.829 / 0.889 | 0.859 / 0.879 / 21.8 % | 0.458 | +0.013 [+0.003, +0.024], +0.014 [+0.004, +0.026] |
| r1b nearest typed candidate | no | 0.825 / 0.882 | 0.854 / 0.871 / 21.4 % | 0.476 | −0.005 [−0.020, +0.008], −0.008 [−0.023, +0.004] |
| r2a every header is no name, lead-ins | no | 0.823 / 0.895 | 0.858 / 0.883 / 23.1 % | 0.467 | −0.001 [−0.005, +0.004], +0.004 [+0.000, +0.009] |
| r2b section titles by span, lead-ins | yes | 0.830 / 0.896 | 0.861 / 0.884 / 22.2 % | 0.469 | +0.002 [−0.000, +0.005], +0.005 [+0.002, +0.009] |
| r3a order vote | no | 0.820 / 0.886 | 0.851 / 0.874 / 22.1 % | 0.469 | −0.010 [−0.025, +0.002], −0.010 [−0.025, +0.002] |
| r3b order vote, guarded | yes | 0.832 / 0.898 | 0.862 / 0.886 / 22.1 % | 0.469 | +0.002 [+0.000, +0.006], +0.002 [+0.000, +0.005] |
| r4 repeated copies out of scope | no | 0.832 / 0.898 | 0.860 / 0.886 / 20.9 % | 0.467 | −0.002 [−0.004, −0.001], +0.000 [−0.001, +0.002] |
| r4e repeats: 5+ copies, named context (v7r) | no | 0.832 / 0.898 | 0.862 / 0.886 / 22.0 % | 0.469 | −1 gold price, precision unchanged |
| r5 multi-item blocks, header rows | yes | 0.831 / 0.905 | 0.864 / 0.891 / 22.7 % | 0.483 | +0.001 [−0.000, +0.004], +0.005 [+0.002, +0.010] |
| r6 chrome-only prices | yes | 0.831 / 0.905 | 0.868 / 0.892 / 23.5 % | 0.520 | +0.004 [+0.000, +0.013], +0.000 [+0.000, +0.001] |
| r7 recurring labels are options | yes | 0.833 / 0.905 | 0.868 / 0.892 / 23.2 % | 0.520 | +6 gold prices, +0.000 |
| r8a a price "each" | yes | 0.833 / 0.905 | 0.869 / 0.892 / 23.3 % | 0.521 | +12 gold prices, +0.000 [+0.000, +0.001] |
| r8b a prefix's name under a heading | no | 0.823 / 0.893 | 0.859 / 0.882 / 23.2 % | 0.521 | −0.010 [−0.020, −0.002], −0.011 [−0.021, −0.002] |
| **r9 section titles leave the window (v7)** | yes | **0.834 / 0.906** | **0.869 / 0.893 / 23.4 %** | **0.521** | +20 gold prices, +0.001 |

Where a rounded change reads ±0.000, the table gives exact counts (`pdiff.py`). Notes on the
dropped rounds:

- **r1b:** "Hot Tea / Iced Tea / $3.50" wants the nearest candidate; more pages want the
  first.
- **r2a:** pages print item names as `<h3>`/`<h5>`, and tables print them as row `th`.
- **r3a:** bilingual pages: "1. Egg Rolls" read as a sentence, and "春卷" has no case to judge.
- **r8b:** pages with heading names and inline prices with descriptions.

## Final dev result (330 scorable pages; page-clustered 95 %)

| Route | Usable | Accepted-price precision | Kept-item precision | Chunks sent |
|---|---|---|---|---|
| Toolkit v7 alone | 0.834 [0.801, 0.865] | 0.906 [0.882, 0.926] | 0.914 | 0 % |
| LLM, every chunk | 0.826 [0.797, 0.854] | 0.886 [0.865, 0.905] | 0.805 | 100 % |
| Cascade, any unclaimed block | 0.874 [0.847, 0.898] | 0.886 [0.861, 0.907] | 0.839 | 42.8 % |
| **Cascade, t = 0.25** | **0.869 [0.843, 0.894]** | **0.893 [0.869, 0.913]** | 0.867 | **23.4 % [19.4, 27.7]** |
| Cascade, t = 0.5 | 0.861 [0.834, 0.885] | 0.900 [0.875, 0.920] | 0.890 | 12.4 % |
| Toolkit + every saved answer | 0.865 [0.837, 0.891] | 0.868 [0.841, 0.892] | | 100 % |

**Paired changes:**

| Route | v7 vs v6: usable | v7 vs v6: precision | v7 vs the LLM: usable | v7 vs the LLM: precision |
|---|---|---|---|---|
| Toolkit | +0.017 [+0.008, +0.028] | +0.031 [+0.020, +0.044] | +0.008 [−0.018, +0.031] | +0.020 [+0.004, +0.036] |
| t = 0.25 | +0.023 [+0.011, +0.037] | +0.028 [+0.017, +0.040] | +0.043 [+0.030, +0.058] | +0.007 [−0.009, +0.022] |
| t = 0.5 | +0.022 [+0.010, +0.036] | +0.029 [+0.018, +0.041] | +0.034 [+0.020, +0.050] | +0.014 [−0.003, +0.030] |

**B2** (v6's 47 weak pages, a fixed set; 2,542 gold prices):

- toolkit 0.249 → 0.307;
- cascade t = 0.25: 0.413 → 0.521;
- LLM 0.495.

On v7's own 45 weak pages: toolkit 0.245, LLM 0.502, cascade t = 0.25 0.494.

**B3, the self-check** (v7):

| Claimed share | Pages | Toolkit | LLM | Cascade t = 0.25 | Chunks sent |
|---|---:|---:|---:|---:|---:|
| < 0.30 | 16 | 0.058 | 0.502 | 0.495 | 62.9 % |
| 0.30–0.50 | 11 | 0.774 | 0.819 | 0.861 | 68.8 % |
| 0.50–0.70 | 39 | 0.716 | 0.799 | 0.841 | 70.2 % |
| 0.70–0.85 | 48 | 0.802 | 0.796 | 0.841 | 32.5 % |
| 0.85–0.95 | 97 | 0.879 | 0.865 | 0.886 | 13.3 % |
| ≥ 0.95 | 118 | 0.904 | 0.838 | 0.904 | 2.0 % |

The share predicts the toolkit's recall more sharply than in v6: the lowest bucket now holds
the pages v7 declines to name, at 0.058 for the toolkit against 0.502 for the LLM. **On fully
claimed pages the toolkit beats the LLM by 0.066.**

**Toolkit-only pages** (no chunk sent at t = 0.25) are 147 of 330 (44.5 %).

- On them the toolkit gets 0.896 usable against the LLM's 0.846, at precision 0.926 against
  0.896.
- Adding the LLM there changes usable by −0.017 [−0.041, +0.004].

**Toolkit + every saved answer** is worse than the cascade on dev:

- usable −0.004 [−0.016, +0.006];
- precision −0.025 [−0.036, −0.014].

The LLM's rows on chunks the toolkit already claims add more errors than prices. On the
held-out draw the same route is +0.013 [−0.004, +0.027] usable and −0.014 [−0.034, +0.002]
precision. This bears on how saved answers carry over (Amendment 38, Q3).

### The §8 extraction bars

The text-first records so far reported usable prices and accepted-price precision. §8 gates
two other things:

- **price accuracy:** exact out of gold-matched accepted priced rows, bar ≥ 0.98;
- **item recall:** gold items with a matching row, bar ≥ 0.85.

`var/p8-39/s8.py` gives:

| Route | Dev: price accuracy | Dev: item recall | Held-out v7: price accuracy | Held-out v7: item recall |
|---|---|---|---|---|
| Toolkit v7 alone | 0.984 [0.977, 0.990] | **0.809** [0.769, 0.845] | 0.993 | **0.834** [0.748, 0.906] |
| LLM, every chunk | 0.991 | 0.921 [0.906, 0.934] | 0.990 | 0.914 [0.863, 0.956] |
| **Cascade t = 0.25** | 0.985 [0.978, 0.990] | **0.863** [0.830, 0.891] | 0.989 | **0.867** [0.797, 0.925] |
| Cascade t = 0.5 | 0.984 | 0.848 | 0.991 | 0.856 |
| Toolkit + every saved answer | 0.988 | 0.952 | 0.991 | 0.949 |

(Held-out v6 at t = 0.25: 0.991 and 0.855.)

**Price accuracy passes everywhere.**

**Item recall is the cascade's weak side.**

- Its usable prices beat the LLM's, but it finds 0.06 fewer gold items: 0.863 against
  0.921 on dev.
- Counting only kept rows changes nothing (0.863 and 0.920).
- **t = 0.25 clears the 0.85 bar on both sets' point estimates, but the held-out interval
  reaches 0.797. t = 0.5 misses it on dev.**

The toolkit proposes rows only where it reads a price (`inline`, `next_price`). The likely
cause is gold items the LLM finds without a usable price: items under a shared section price,
unpriced add-ons, and wrong amounts. This was not traced item by item.

This is Amendment 38's Q4.

## (b) Repeated non-menu price blocks: not kept, offered as v7r

The rule takes copies of a price block out of the self-check's scope (`Scan.out_of_scope`,
as for wine). A copy is a block whose text, with the blocks before it back to its 2nd unpriced
line, matches an earlier price block's. That line must have words and be no size or note.

| Variant (dev, against r3b) | Price change at t = 0.25 | Chunks |
|---|---|---|
| any copy | −0.002 [−0.004, −0.001] | −1.2 pt |
| 3 or more copies | −0.001 | −0.7 pt |
| 3+ copies, context back to named lines | −6 prices | −0.1 pt |
| **5+ copies, named context (v7r)** | **−1 price** | −0.1 pt |

**The cost is real, not noise.**

- **A menu printed twice or three times** (desktop and mobile, tabs): its first copy's chunk
  was sent, but the LLM's answer for a later copy found prices that the first copy's answer
  missed.
- **The last loss:** "Cajun Parmesan" $0.75, an add-on printed under 15 items, which the labels
  count once. The LLM found it only in a later copy's chunk.

Dev has few pages like Pluckers, so the rule mostly costs here. By the keep rule it is out of
v7.

**On the held-out draw** (regression check only, no tuning), v7r against v7:

- prices and precision are identical;
- Pluckers (8d1d7b8855ca) goes from claimed share 0.166 to 0.443, chunks sent from 43 to 37
  of 72, with 49 of 49 prices found;
- all chunks go from 31.5 % to 29.0 %.

The first copy of each special stays in scope by design, so most of Pluckers' chunks still go.
No held-out-driven change was made.

## Regression check on the frozen P8-38 draw (32 scorable pages, 1,369 gold prices)

The labels were checked against manifest `82d13ef0…`. Toolkit snapshots: v6 `2cf9ef0d…`
(the frozen one), v7 `d2c2ca7d…`, v7r `9a879069…`.

| Route | v6 | v7 | v7 vs v6 (paired) | v7r |
|---|---|---|---|---|
| Toolkit usable / precision | 0.871 / 0.901 | 0.894 / 0.918 | +0.023 [+0.000, +0.052] / +0.016 [+0.002, +0.041] | same as v7 |
| t = 0.25 usable | 0.915 | 0.927 [0.882, 0.965] | +0.012 [−0.003, +0.036] | 0.927 |
| t = 0.25 precision | 0.894 | 0.904 | +0.010 [−0.006, +0.035] | 0.904 |
| t = 0.25 chunks | 31.1 % | 31.5 % | +0.4 pt | 29.0 % |
| t = 0.5 usable / chunks | 0.898 / 24.4 % | 0.915 / 24.8 % | +0.017 [+0.000, +0.041] | 0.915 / 22.3 % |
| t = 0.25 vs the LLM (0.907 / 0.887) | | +0.020 [−0.002, +0.051] usable, +0.017 precision | | |

- **No route drops.** 12 pages change; the largest loss is 3 prices on one page (702d585382c8).
- **B2** (2 pages) is unchanged at 0.594 for t = 0.25. 1940b47c8d56, which P8-38 named as a
  wrong-name example, is not helped by v7 (toolkit 0.329).
- **Toolkit-only pages** are 14 of 32. On them the toolkit gets 0.913 against the LLM's 0.905.

### A scoring correction to the P8-38 held-out record

P8-38's `hoscore.py` put the main checkout's older `var/text-first/bench.py` first on
`sys.path`. That bench's self-check does not subtract v6's wine `out_of_scope`. So:

- the recorded held-out **toolkit** figures are right;
- the **cascade's chunk selection** counted wine price blocks.

With the self-check corrected, v6 at t = 0.25 is 0.915 usable, 0.894 precision and 31.1 %
chunks; the record says 0.922, 0.888 and 32.8 %. Four pages change. The owner's choice of
t = 0.25 is unaffected: t = 0.25 still beats the LLM, now by +0.008.

The dev figures were not affected: the dev bench always ran its own file, and v6's dev run
reproduces P8-38's byte for byte. `var/p8-39/horegress.py` asserts which bench it loaded.

## At scale (2,805 stored page texts with saved answers; unlabelled)

These figures are agreement with the LLM, not accuracy.

| | v5 (12-02 record) | v7 |
|---|---|---|
| Toolkit finds, of the LLM's 123,713 accepted prices | 0.842 | 0.840 |
| Toolkit rows that are not the LLM's | 18 % | 15.3 % |
| t = 0.5: chunks sent / finds | 10.8 % / 0.874 | 11.1 % / 0.875 |
| **t = 0.25: chunks sent / finds** | (not run) | **18.1 % / 0.896** |
| Toolkit + every saved answer: finds | | 0.957 |
| Page texts needing no model call at t = 0.25 | | 1,484 of 2,805 (52.9 %); 970 of the 2,082 with prices (46.6 %) |
| Toolkit time per page (1 core, 14 in parallel) | 0.198 s median | 0.252 s median, 1.50 s p95 |

At about 4–5 s per chunk on the laptop GPU (90 s on the Pi CPU), t = 0.25 needs 3,785 chunk
calls for the 2,805 texts instead of 20,922.

## Open questions for the owner

**Answered 2026-12-03:** Amendment 38 was accepted with Q1–Q7 as recommended, so v7r is not
adopted (Q1 below). The owner also directed that model work be shared between the laptop
(2/3) and the Pi (1/3), proposed as ADR-0030 Amendment 2.

1. **v7r (repeated price blocks out of the self-check)?**
   - **Recommended: no, keep v7.** It fails the keep rule on dev (−1 gold price for −0.1 pt
     of chunks). On the held-out draw it saves 2.5 pt of chunks at no price cost, almost all
     on one page.
   - Revisit if the spot check (Amendment 38) shows pages like Pluckers are common in
     production.
2. **Amendment 38 (toolkit-first extraction)** is Proposed, with its own questions. See
   [ADR-0013 Amendment 38](../adr/0013-phase5-menu-pipeline.md#amendment-38-2026-12-03-proposed-toolkit-first-extraction-on-new-pages).

## Caveats

- **Every dev figure is tuned.** Nine rules were read from samples of dev errors (`lost.py`,
  `page.py`), so dev overstates them. The held-out draw is spent, and its +0.012 is a
  regression check, not a §8 claim.
- **Label conventions limit what remains.** Of the 292 wrong-name losses left on dev, the
  largest groups are:
  - bilingual pages (the labels take the English name);
  - item codes ("H14: Masago" against "Masago Handroll");
  - pages where the labels name protein lines as dishes but variants elsewhere
    (2a5c2532e610 against 2a1dd2be611f).
- **A known v6 trait is kept.** A trailing ")" is trimmed from names ("Tuna (Maguro"). The
  validator tolerates it.

## Reproduction

Scripts and outputs are in this worktree's gitignored `var/p8-39/`, copied to the main
checkout's `var/text-first/p8-39/`. Each round's toolkit is in `snap/`, and the edit scripts
are `edit_r*.py`.

```bash
export PYTHONPATH=$PWD
uv run python var/p8-39/bench.py > var/p8-39/out/bench-v7.jsonl            # dev, ~2.5 min
uv run python var/p8-39/cmp.py var/p8-39/out/bench-v6.jsonl var/p8-39/out/bench-v7.jsonl
uv run python var/p8-39/rounds.py                                          # the rounds table
uv run python var/p8-39/routes.py var/p8-39/out/bench-v7.jsonl             # + every saved answer
python3 var/p8-39/pdiff.py BASE.jsonl NEW.jsonl                            # exact counts
uv run python var/p8-39/lost.py 0.25 > var/p8-39/out/lost-v7.jsonl          # loss classes
uv run python var/p8-39/horegress.py var/p8-39/snap/v7.py > var/p8-39/out/ho-v7.jsonl
uv run python var/p8-39/cmp.py var/p8-39/out/ho-v6.jsonl var/p8-39/out/ho-v7.jsonl
uv run python var/p8-39/corpus7.py > var/p8-39/out/corpus-v7.jsonl          # ~12 min
python3 var/p8-39/corpus7_agg.py var/p8-39/out/corpus-v7.jsonl
```
