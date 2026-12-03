# P8-39 · Where the text toolkit loses menu prices

December 2, 2026 · **Tuned dev evidence only. No §8 claim.**

**Build record-based title selection first, in shadow.** Replacing competing names with the title of a repeated DOM record delivered 276 more gold prices and 191 more items on 330 pages. Usable rose from 0.81876 to 0.83045. Accepted-price precision moved from 0.85619 to 0.85551. That small decrease still matters under a precision-preservation requirement. The bilingual experiment improved both point estimates but changed just five pages. The chunk-confidence experiment improved the weak-page result while consuming substantially more chunks.

The combined record and bilingual shadow recovered **326 prices and 265 items**, with accepted-price precision rising to **0.85842**. Its precision interval still includes a loss.

The v5 replay reproduced every saved toolkit counter on each of the 330 scorable dev pages with aligned answers. The denominator was 23,598 labeled prices and 22,733 items. V5 delivered 19,321 distinct item–amount pairs, kept 18,096 items, and accepted 3,098 priced rows matching no gold item. A further 291 accepted rows matched an item at a wrong amount. The miss and false-positive ledgers overlap when a wrong name both hides a gold price and creates an extra row. [Benchmark and scoring definitions](2026-12-02-text-first-benchmark.md)

## Stage-first accounting

The first table accounts for **all 4,277 missed price entries**. The second accounts for **all 3,098 unmatched accepts**. Each cell gives the observed count and a 95% page-cluster bootstrap interval for the count in a resample of the same number of pages. We resampled whole pages 4,000 times with seed 39, separately within each displayed format, and pooled pages for the overall interval. These intervals describe page mix. They exclude attribution uncertainty and tuning bias. Six inline pages give particularly unstable intervals. [Miss ledger](2026-12-02-p8-39-miss.csv) and [unmatched-accept ledger](2026-12-02-p8-39-fp.csv)

| Miss bucket | All 330 | HTML list · 262 | HTML cards · 51 | HTML inline · 6 | Price list · 11 |
|---|---:|---:|---:|---:|---:|
| [5d] or dedupe | 2 [0–5] | 2 [0–5] | 0 [0–0] | 0 [0–0] | 0 [0–0] |
| bilingual candidate | 177 [0–494] | 177 [0–509] | 0 [0–0] | 0 [0–0] | 0 [0–0] |
| no proposal: amount absent from price tokens | 92 [42–153] | 70 [26–125] | 3 [0–9] | 16 [2–37] | 3 [0–7] |
| no proposal: chrome | 141 [2–386] | 43 [0–129] | 98 [0–292] | 0 [0–0] | 0 [0–0] |
| no proposal: columns | 33 [2–89] | 30 [1–86] | 0 [0–0] | 0 [0–0] | 3 [0–9] |
| no proposal: multi-price | 135 [71–213] | 103 [47–170] | 4 [0–12] | 26 [2–58] | 2 [0–6] |
| no proposal: other | 584 [284–979] | 436 [203–794] | 141 [17–341] | 2 [0–6] | 5 [0–12] |
| no proposal: price first | 38 [7–93] | 35 [4–90] | 3 [0–7] | 0 [0–0] | 0 [0–0] |
| proposal repair or scope filter | 49 [29–73] | 39 [21–61] | 6 [1–13] | 0 [0–0] | 4 [0–12] |
| repeated label amount | 309 [112–614] | 254 [73–567] | 55 [9–129] | 0 [0–0] | 0 [0–0] |
| unlocated | 705 [399–1,090] | 648 [347–1,039] | 22 [0–58] | 25 [2–52] | 10 [0–23] |
| validator / [5b] | 112 [55–199] | 107 [49–192] | 5 [0–11] | 0 [0–0] | 0 [0–0] |
| wrong name | 1,562 [1,203–1,966] | 1,069 [825–1,337] | 262 [106–461] | 195 [34–385] | 36 [13–71] |
| wrong or incomplete price | 338 [235–456] | 286 [187–404] | 46 [16–83] | 2 [0–4] | 4 [0–12] |

| Accepted unmatched bucket | All 330 | HTML list · 262 | HTML cards · 51 | HTML inline · 6 | Price list · 11 |
|---|---:|---:|---:|---:|---:|
| bilingual candidate | 175 [0–463] | 175 [0–441] | 0 [0–0] | 0 [0–0] | 0 [0–0] |
| interpretation or relocated evidence | 40 [18–68] | 32 [12–57] | 4 [0–12] | 0 [0–0] | 4 [0–12] |
| modifier candidate | 62 [27–106] | 57 [24–101] | 4 [0–9] | 1 [0–3] | 0 [0–0] |
| unmatched description-shaped name | 133 [79–201] | 126 [74–193] | 4 [0–9] | 1 [0–3] | 2 [0–6] |
| unmatched name or scope unresolved | 1,444 [1,059–1,943] | 1,149 [810–1,585] | 180 [93–285] | 0 [0–0] | 115 [0–323] |
| wine candidate | 222 [65–458] | 208 [52–448] | 14 [0–42] | 0 [0–0] | 0 [0–0] |
| wrong name at gold amount | 1,022 [729–1,335] | 719 [528–947] | 220 [60–424] | 75 [14–172] | 8 [2–16] |

**How to read the attribution.** The scorer credits one distinct item–amount pair, even when two labeled variants print the same amount. Consequently 309 denominator entries cannot add another hit. For each remaining miss we checked the final row, initial accepted verdict, initial verdict of any decision, and raw proposal in that order. An exact row lost in repairs or section filtering has its own bucket. The validator bucket includes resolution in [5b]. Exactly two previously accepted pairs disappeared in the later interpretation path, which includes [5d], portion repair and duplicate removal.

For incorrect or absent proposals we retained the block of the original price token at proposal creation. V5’s public proposal index sometimes points to the **name**. We located a target amount using price evidence from a matched saved LLM row, then a judged gold row, then the first equal token from the labeled name up to the next labeled name or eight blocks away, then the immediately preceding block. An offer at that location takes precedence over a correct-name proposal for another amount. Equal prices in neighboring records can produce a false association. The ledger records whether the location came from validated evidence or the local search.

The remaining layout counts require a located amount or a chrome name anchor. A multi-price block can contain sizes or several dishes. All four dev format labels describe HTML or price lists. Zero scored source documents match the canonical paragraph-only output of pdf_html; other PDF provenance cannot be recovered from the format label. The search left 797 without local price evidence. For 92, the expected amount never appears in any price token on the page. The remaining 705 include shared price schedules whose labels point to distant dish names. Assigning a layout to all 705 would overstate the evidence.

The false-positive ledger also traces **every accepted unmatched row** by exact name, amount, variant and claimed block. Of 3,098 rows, 2,963 had that identity in both a raw proposal and the first accepted pass, 58 first appeared as accepted after repair or resolution, and 77 first appeared as accepted in later interpretation. This stage trace also covers the rows whose semantic cause remains unresolved.

For unmatched accepts, explicit wine, modifier and bilingual signals are diagnostic candidates. The wine count uses the row section or glass/bottle variant, a narrower check than the benchmark’s broader exploratory wine vocabulary. A same-amount row at grounded gold evidence is a wrong-name candidate. Interpretation/relocation means that the final claimed price has no original offer at its evidence block. A description-shaped name has a prose-like proposed name or a description-shaped unpriced anchor. The residual includes legitimate printed extras, omitted labels, aliases and extraction errors. Agreement with an LLM row cannot settle scope. The ledgers also identify the one-based item and price within gold_page or the one-based verdict within the final validation stream. The per-page event number follows label order for misses and final verdict order for unmatched accepts, counting only events of the relevant kind.

**Independent spot-check.** Two tool-free Sonnet reviewers independently saw the same 19 dev events, one sampled with seed 39 from each populated initial bucket. The fixed rubric and packets supplied the target, neighboring source blocks, labels, raw offers and first/final verdicts, with the assigned bucket hidden. I rechecked all 19 and inspected the full page or helper output when the excerpt was insufficient. This deliberately balanced sample cannot estimate a population accuracy rate.

* Both reviewers recognized the Chinese price line followed by an English title. Two adjacent fish dishes both cost 15.95. The category stands, but the validator’s price span can land on the next dish.
* They called the three printed beer amounts a multi-price row. The column helper returns “16oz”, “20oz” and “Pitcher”, so the earlier column bucket stands. The meatloaf title and $22 button both carry the segmenter’s chrome flag. The sausage names share a price on the preceding line. Those traces settle three disputed layout subtypes.
* The Sparkling Water proposal disappeared before the first verdict. Its own section string triggers wine_section, explaining the loss. On the pizza page the full text contains the large size and $15.99 beyond the excerpt. On the cake page a price schedule is distant from the named flavors, so the local attribution stays unresolved.
* Both reviewers identified the Alfredo substitution and the burrito’s protein option as modifiers. I reapplied an explicit modifier-instruction check to every unmatched accept, including text preceding its price on the same line. Modifier candidates increased from 6 to 62. This changes diagnostic attribution only. The checked page IDs were 3ba44cb71a99 and 4723ed747fe3.
* The Cookies first-pass accept was lost in the subsequent rewrite and downgrade. The chicken-lollipop row was repaired to the labeled title but already downgraded at first judgment. Catfish Plate supplied a clear case of a description accepted as the name.

## Headroom at the current validator

| Intervention | Usable | Interpretation |
|---|---:|---|
| v5 | 0.81876 | 19,321 credited pairs |
| Supply a correct name to an eligible accepted row at its current price block | 0.87007 | +1,211 pairs under one-to-one assignment |
| Supply gold rows for located, uncovered layouts with a name anchor | 0.85448 | +843 pairs after the entire interpretation path |
| Supply all anchored gold proposals alongside v5 and revalidate | 0.88774 | 20,949 pairs, +1,628 over v5. B2 reaches 0.54380. |

The rename oracle is a scoring counterfactual. It holds correctly delivered pairs fixed, matches each unused incorrect accepted row to at most one missing pair with the same amount and located price block, and credits each pair once. Its ceiling applies to that matching graph. It neither proves the right name can be inferred nor tests whether changing it would retain validation. The layout oracle appends gold name, block, variant and amount, then reruns the full stream. New rows can change the page template, so the net gain can differ from the number injected. These interventions overlap and their gains cannot be added.

## Production weighting and the complete-inline sample

The corpus stores totals for 2,805 page texts. Exactly **19,547 of 123,713** normalized LLM name–amount keys were absent from the toolkit. Partial next-price pages accounted for 7,399, complete next-price for 2,690, partial mixed for 2,711, fallback for 2,276, partial inline for 2,176, complete inline for 1,609, complete mixed for 491 and no-price-block pages for 195. These counts include the entire corpus and identify which strata carry the cost.

Row attribution used the **421 distinct dev texts also in the corpus**, including unscorable pages with saved answers. For each text the row-level replay exactly reproduced the stored disagreement count. Within each of the eight process/completeness strata, multiply the share of dev-overlap disagreements assigned to each cause by the full stratum’s observed disagreement count. This projects 3,900 directly replayed disagreements onto 19,547. The overlap is a convenience sample. Page selection, multiple texts from the same venue and template mix can bias the projection even within a stratum. Individual non-dev production pages and P8-38 draw material were never opened.

| Missing LLM key, by first identifiable stage | Estimated keys across production |
|---|---:|
| Original proposal at the LLM price block and amount, different name | 13,911 |
| Other uncovered layout | 3,302 |
| Uncovered multi-price block | 627 |
| Other or incomplete price for the same name | 594 |
| Price before name | 355 |
| Validator or [5b] | 344 |
| Chrome | 205 |
| Columns | 202 |
| Later interpretation or dedupe | 9 |

Counts are rounded individually. This taxonomy uses the LLM’s normalized name and accepted evidence as the target. Gold-dependent causes such as annotation scope, repeated labeled amounts or the choice of English name have no identifiable full-corpus weight. Pricing errors by both routes can also agree exactly.

**Complete-inline adjudication.** Of the 177 complete-inline pages, 26 were in the safe replay overlap. From scorable overlap pages with a disagreement we shuffled pages with seed 39, took 16, and drew one disagreement per page. I re-read each local source excerpt with both outputs and the label match. Eight were naming or presentation differences for the same printed choice, including dietary flags, a price copied into the name and serving-count text. Three were toolkit errors, four were LLM naming, binding or modifier-scope errors, and one had both routes returning Chinese where the label took the following English line. The sample supports neither treating every mismatch as a missing price nor assuming they are mostly harmless.

* On a single line with “Matcha Latte 5.75” and “Peppermint Matcha Latte 6.75”, the toolkit credited 6.75 to the plain latte. That changes the dish.
* “Tempura Udon 15” and “Tempura Udon” both refer to the printed 15-price item. Copying the price into the name changes the corpus key.
* Under the heading for a cocktail, the LLM named the ingredient description at the large price. The toolkit retained the heading.
* For “Cowboy Caviar” followed by “Any Salad ($1)”, the toolkit bound $1 to the printed salad line. The LLM attached it to the preceding dish.

## Ranked shadow experiments

Each row uses the same 330 pages, original chunks and scorer. Changes are measured against v5 in isolation unless the row explicitly combines approaches. Item recall uses kept gold items. Accepted-price precision counts accepted priced rows whose item and amount match. Point estimates on this tuned set do not establish precision preservation. All proposals use one rule set across sites and platforms.

| Priority and shadow variant | Usable | Item recall | Accepted-price precision | Evidence, risk and complexity |
|---|---:|---:|---:|---|
| 1 · Reconcile DOM record titles | 0.83045 | 0.80443 | 0.85551 | +276 prices, +191 items. Medium complexity. Reuse aligned DOM blocks, [5d] record depth and per-page title/price signatures. A unique nearby matching amount allows removal of a competing accepted name. Repeated amounts and bad seeds can transfer prices. A build candidate should carry the exact DOM slot through reconciliation; this prototype re-identifies its amount near the title. |
| Same record proposals, append only | 0.82914 | 0.80478 | 0.85419 | +245 prices, including 44 on cards and 186 on lists. Competing rows cost precision. |
| 2 · English title on mixed or adjacent lines | 0.82087 | 0.79928 | 0.85905 | +50 prices, +74 items. Low complexity. Use a single Latin fragment on a mixed CJK line or a repeated CJK-price/English-title signature across adjacent lines. Other Latin-script languages, qualifiers and descriptions can be mistaken for English. |
| Same-line English fragment only | 0.81926 | 0.79646 | 0.85708 | +12 prices. Across the five pages changed by the fuller variant, list pages gained 57 prices but inline pages lost 7. |
| 3 · Unpriced records | 0.81871 | 0.80922 | 0.85596 | +300 items and −1 usable price. Low incremental complexity. A repeated title slot with members and no priced member is enough to propose an unpriced row. Kept-item precision falls from 0.87475 to 0.86989. Worth a restricted item-recall experiment. |
| 4 · Confidence on price-block claims | 0.84109 | 0.84278 | 0.84937 | At t = 0.5, see B3 below. Low rule complexity, material cost and precision exposure. |
| 5 · Validator’s price-column headers | 0.81812 | 0.79633 | 0.85295 | −15 prices, +7 items. Reuse column_label and split_column_label, then search backward for a title-shaped block. Header recovery alone leaves the row-name boundary ambiguous. Medium complexity to establish row ownership. |
| 6 · Learned structural selector | 0.81537 | 0.79910 | 0.84916 | −80 prices, +70 items. Medium/high complexity. Incorrect teacher bindings and common neighboring title shapes can look systematic. Owner approval required. |
| 7 · Price-first and multi-item lines | 0.80083 | 0.79796 | 0.85707 | −423 prices, +44 items. Low parser complexity. Splitting into names before or after each price confuses variants, modifies page seeds and can suppress good rows. Inline alone gained 3 prices, lists lost 321. |

**Combined replay.** Apply the reconciled-record overlay, then substitute the English alternatives for surviving original proposals. It delivered **19,647 prices (+326), 18,361 items (+265), 0.83257 usable, 0.80768 item recall and 0.85842 accepted-price precision**. The paired precision change was +0.00223 with a 95% interval of −0.0048 to +0.0090. The usable change was +0.01381 [ +0.0091, +0.0191 ]. This is the highest-usable tested toolkit variant with a higher precision point estimate. It still trails the LLM on item recall (0.920) and accepted-price precision (0.886).

The paired 95% page-bootstrap change in usable for reconciled records was +0.0081 to +0.0158. The precision change was −0.0063 to +0.0030. For bilingual names the intervals were −0.0004 to +0.0063 usable and −0.0006 to +0.0083 precision. Bilingual improvement is concentrated. For unpriced records, item recall improved by 0.0076 to 0.0195, while the kept-item precision point estimate fell by almost half a point. Evaluate the record **replacement** with the same paired precision check before enabling anything.

**Detached price columns need grounding as well as proposals.** A second column experiment paired at least three title-shaped blocks with an equal-length sequence of price cells, ignoring descriptions and symbol-only spacers. It proposed 20 rows on three pages; 14 matched a gold item and amount. Thirteen came from a menu where one column lists 13 dish names with descriptions and a later column lists their 13 prices in order. All 13 proposals were downgraded for price_not_grounded. Across dev, usable stayed at 0.81876, item recall rose to 0.79660 and price precision stayed at 0.85619. The section’s positional correspondence is evidence a future validator could test. Name and amount presence alone cannot establish it.

**The selector adds a learned component.** It counts candidate name/price relationships in saved LLM accepts on 421 eligible corpus texts. Features are relative position (−3 to +2 blocks), tags, within-page signature equality and intervening shapes. A pattern needs at least 20 positive examples and 90% empirical positive share. Five text-hash folds kept the evaluated text out of training. The folds retained 12–18 signatures, producing 4,786 extra proposals across the scored dev pages. Related pages may cross folds. The result argues against adopting this selector or mining the reserved corpus to improve its score. [Layout prototypes](https://github.com/First-Helios/First-Helios/pull/221), [claim prototype](https://github.com/First-Helios/First-Helios/pull/222), [selector prototype](https://github.com/First-Helios/First-Helios/pull/223)

## B3 chunk sweep and B2 weak pages

In the shadow rule a price block is strongly claimed when it contains a single price, the name evidence is within two blocks, and the name is title-shaped or starts the same block. We replay saved answers only for chunks meeting the threshold, keep toolkit proposals and rerun interpretation on the combined page. B2 fixes membership at the original 46 pages with v5 usable below 0.5 (2,534 prices).

| Minimum unclaimed share | v5 usable | Strong-claim usable | Strong-claim precision | v5 → strong chunks sent | B2 v5 → strong usable |
|---|---:|---:|---:|---:|---:|
| Any | 0.8526 | 0.8482 | 0.8379 | 42.1% → 54.8% | 0.4211 → 0.4376 |
| 0.25 | 0.8479 | 0.8470 | 0.8428 | 22.8% → 34.1% | 0.4152 → 0.4317 |
| 0.50 | 0.8403 | 0.8411 | 0.8494 | 11.2% → 19.0% | 0.3962 → 0.4116 |
| 0.75 | 0.8285 | 0.8330 | 0.8546 | 6.2% → 10.4% | 0.3335 → 0.3544 |
| 1.00 | 0.8252 | 0.8282 | 0.8574 | 3.4% → 6.6% | 0.3098 → 0.3350 |

**Wrong-name routing oracle.** A price block stays claimed if at least one accepted row there matches a gold item. At “any”, releasing the other claims gives 0.85177 usable, 0.83756 precision and 53.8% of chunks, with B2 improving from 0.4211 to 0.4373. At t = 0.5 it gives 0.84494 usable, 0.84566 precision and 21.5% of chunks, with B2 improving from 0.3962 to 0.4199. Rows themselves stay in the stream. A block shared with a correctly named row stays claimed. This oracle uses gold only to simulate routing; it cannot repair a wrong name, and revalidation can make a broader route score worse overall.

The weak subset benefits from reopening chunks, but the union of answers can change validator decisions, templates and deduplication elsewhere on the same page. More chunks can lower overall usable. The current t = 0.5 gate delivers 0.8403 at 11.2%, versus the stronger gate’s 0.8330 at a similar 10.4%. The new rule does not justify changing routing.

## Replaying the primary comparison

Use the layout draft’s scripts/p8_39 directory and the main checkout’s var/text-first directory on PYTHONPATH, alongside the layout checkout root. Iterate devset.pages(), filter on gold_page(page.label).scorable, and require aligned saved answers as bench.run does. The following body scores a single eligible page. Sum its integer counters across pages before taking any ratio.

```python
from layouts import replay_variants
from packages.helios_parsing.evaluation import gold_page, score_verdicts
from packages.helios_parsing.page_template import llm_stream
from packages.helios_parsing.segment import segment
from packages.helios_parsing.text_toolkit import as_output

html = page.html.read_text(errors="replace")
blocks = segment(html)
gold = gold_page(page.label)
counts = {
    route: score_verdicts(gold, llm_stream(blocks, [as_output(rows)], html).validation.verdicts)
    for route, rows in replay_variants(blocks, html).items()
}
```

The claim draft exposes strong_claim and residual_chunks. Use the original bench.py price-block sets, chunk boundaries and sweep thresholds. The learned draft exposes candidates and fit. Assign each text hash to int(first_eight_hex_digits, 16) modulo five. Count positive candidate pairs from accepted LLM evidence in the other four folds, then append each selected title with the amounts from its candidate price block and an empty variant and section. The two ledgers and bench-v5.jsonl reproduce the taxonomy tables, including pages with zero events.

## ADR-0013 decision and owner questions

This review proposes keeping both the extraction-order change and any cross-page learned selector behind owner review. An amendment for toolkit-first extraction would specify the stream identity, the residual chunk rule, chunk-answer reuse, a spot-check budget, precision acceptance and rollback. A learned selector would additionally need an approved training population, leakage controls, a versioned training artifact and evaluation on new sites. The experiments use draft #220 at df34b87. Its toolkit source is v5. The v6 freeze, held-out worktree, draw and production routing were left alone. No extraction model was invoked. Sonnet was used only for the requested independent review. The experiments are offline. No deployment or merge was performed.

1. **What should enter the next precision experiment?** I recommend reconciling repeated-record titles first. The alternative is to start with the smaller English-name change.
2. **What should gate unpriced items?** I recommend requiring kept-item precision to hold before including them. The alternative is to accept a measured kept-item precision loss for additional item recall.
3. **Which chunk budget should the amendment evaluate?** I recommend the existing t = 0.5 budget, about 11% of dev chunks. The alternative is the any-unclaimed budget, about 42%.
4. **Should cross-page learning advance to an ADR amendment?** I recommend deferring it after this negative dev replay. The alternative is to commission a new, explicitly draw-excluded training and evaluation population.

Build the DOM title replacement in shadow first. Use bilingual evidence as a separately measured addition. Keep the existing extraction order pending ADR review.
