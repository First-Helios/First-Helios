# Qwen4-35B-A3B on saved menu pages

## Method

We scored the 32 scorable pages of the 50-page P8-38 draw. They contain 1,369 labeled prices and 238 production chunks. We verified the pool and draw hashes, all 50 blind labels, and each HTML page's segmented text hash and frozen block lines. Only the system extraction instructions and chunk text entered the model requests. All calls used localhost. Both models received fresh calls in the same order through the production client at `191ada76d785ea7800b27ba536da83d0548a7999`. The same `llm_stream` applied row repair, validation, price resolution, template completion and deduplication.

Usable-price recall counts distinct matched gold item–amount pairs. Accepted-price precision divides correctly matched accepted rows by all accepted priced rows, including unmatched rows. Duplicates can make the precision numerator exceed the distinct recall count. These metrics follow P8-38/P8-39. They can credit the right amount on the wrong size of a matched item. The source checks below examine that separately. The 95% intervals resample whole pages in pairs 4,000 times using the repository's `page_clustered_change`, seed 20261204.

## Laptop and configuration

| | Production baseline | Candidate |
|---|---|---|
| Upstream | Qwen/Qwen3-4B-Instruct-2507 | Qwen/Qwen4-35B-A3B |
| Local text weights | Unsloth Q4_0 | ggml-org Q4_K_M, three shards totaling 32.90 GB |
| llama.cpp | CUDA b11176-f805c57a2 | CUDA b12992-a274a3948 |
| Placement | 99 GPU layers requested, flash attention off | Automatic GPU fit, 512 MiB target margin, CPU tensor offload, lazy n-gram table, eight CPU threads |
| Chat | Embedded template, thinking disabled in client | Embedded Qwen4 template, thinking disabled in client and server |

Intel Core i7-11800H, 8 cores / 16 threads, 30.98 GiB usable RAM, RTX 3070 Laptop GPU with 8 GiB, NVIDIA driver 595.104.02. The Q4_K_M conversion was chosen for this laptop. The comparison measures each model with its compatible runtime. [Upstream model](https://huggingface.co/Qwen/Qwen4-35B-A3B/tree/849378c8db0d4537b7c6731738147378729d8920) · [Candidate GGUF](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/tree/06c1bf24df22f0045948928730f4ac8169a81f30) · [Baseline GGUF](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/tree/a06e946bb6b655725eafa393f4a9745d460374c9)

Both models passed the production parser on dev pages `00ab3d4b1969` and `1f73f90b58f8` (three chunks). We used two slots, a 6,144-token context per slot, temperature zero, prompt v2.4, the same GBNF grammar, the production token cap (up to 3,072), and the production sparse retry. With the most expensive possible retry and full generation budget reserved, every dev and held-out chunk fit. Minimum spare context was 1,895 tokens for the baseline and 1,881 for the candidate.

## Results

Full route: every chunk goes to the model. Fallback route: the text toolkit runs first and the model sees only the 75 chunks (18 pages) the corrected P8-39 rule selects at t = 0.25; the selection is identical for both models.

| | Baseline full | Candidate full | Baseline fallback | Candidate fallback |
|---|---:|---:|---:|---:|
| Labeled prices recovered (of 1,369) | 1,240 | **1,320** | 1,271 | 1,292 |
| Usable-price recall | 0.906 | **0.964** | 0.928 | 0.944 |
| Accepted priced rows | 1,432 | 1,404 | 1,437 | 1,430 |
| False accepted rows | 175 | **68** | 141 | 119 |
| Accepted-price precision | 0.878 | **0.952** | 0.902 | 0.917 |
| Model wall time, all 32 pages | 10 m 49 s | 29 m 31 s | 4 m 15 s | 8 m 48 s |
| Mean / median / max per page | 20.3 / 13.5 / 185 s | 55.3 / 41.4 / 374 s | — | — |

Fallback wall time is the standalone fresh-call timing of only the selected chunks (fresh server, dev warmup, same two-slot concurrency); toolkit time is negligible. Pluckers (`8d1d7b8855ca`) holds 43 of the 75 selected chunks and took 134 s on the baseline and 273 s on the candidate.

Resources and failures, full held-out run:

| | Baseline | Candidate |
|---|---:|---:|
| Peak server RSS (includes mapped weights) | 2.6 GiB | 14.8 GiB |
| Peak device memory | 4,663 MiB | 7,401 MiB of 8,192 |
| Requests (238 chunks + sparse retries) | 271 | 281 |
| Malformed responses / token-cap stops / timeouts | 0 / 0 / 0 | 0 / 0 / 0 |
| Incomplete pages | 0 | 0 |

The candidate's first standalone timing attempt aborted mid-run with `CUDA error: an illegal memory access was encountered` in `ggml_backend_cuda_synchronize` (llama.cpp b12992) after 19 pages. That attempt is preserved under `var/qwen-bench/crashed-timing-1/` and excluded; the rerun from a fresh server completed. That was the only abort across the candidate's server sessions (smoke and full run, two timing attempts); the baseline runtime never aborted.

### Paired differences

| Route | Candidate-only correct prices | Baseline-only correct prices | Recall change, 95% CI | Precision change, 95% CI |
|---|---:|---:|---|---|
| Full | 85 | 5 | +0.058 [+0.027, +0.095] | +0.074 [+0.038, +0.118] |
| Fallback | 23 | 2 | +0.015 [−0.002, +0.046] | +0.015 [−0.011, +0.044] |

Both full-route intervals exclude zero. Gains are concentrated: three pages supply 51 of the 85 candidate-only prices (`1940b47c8d56` 21, `7ef178c3867c` 17, `8d1d7b8855ca` 13). False accepted rows fall on 16 pages, rise on one (`3bd9e8d89d86`, 0 → 2) and are unchanged on 15. In the fallback route the toolkit already supplies most of what the candidate adds, and neither interval excludes zero.

### Source checks

- **Win — composite drinks (`5223343e445a`, Keva Juice).** The source prints `Sandia Breeze`, an ingredient line `Guava Juice, Watermelon Red Bull, Mangos and Strawberries, Lime and Pineapple Sherbet`, then `$9.45 - $11.65`. The baseline accepted each ingredient as its own $9.45 item (16 false rows on the page) and missed the drink. The candidate attached both $9.45 and $11.65 to `Sandia Breeze`, with no false rows on the page.
- **Win — slash-separated sizes (`1940b47c8d56`).** `The Halo – $15.99/21.32`: the baseline returned nothing for the item; the candidate returned both prices.
- **Regression — prices bound to headings (`3bd9e8d89d86`).** Under the heading `Little Sluggers` the source prints `Hamburger / with Ketchup and Pickles / $5.99`, and under `Bucket O' Beer` prints `Domestic (5) / $16.99`. The candidate accepted `Little Sluggers $5.99` and `Bucket O' Beer $16.99`: real prices attached to the section heading, not the item. The baseline got both right. These are the page's only candidate false rows and two of the five full-route baseline-only prices.
- **Regression — short inline prices (`7ef178c3867c`).** Under a crispy-rice appetizer the source prints `spicy tuna $7 / yellowtail $9 / wagyu $11`. In both routes the baseline recovered `yellowtail $9` and `wagyu $11`; the candidate skipped them. The fifth full-route baseline-only price is the whole cheesecake on `1940b47c8d56` (`$11.29/59.49`, Slice/Whole), where the candidate kept only the slice.
- **Wrong size on a counted price (`83e00990e870`, Evangeline Café).** The scorer credits an accepted row whose item and amount match even if its size label is wrong. An audit of accepted multi-price rows found 17 such rows for each model, all on this page: for example `Roast Beef Po-Boy` prints `$11.99`, large `$18.99`, and both models accepted `$11.99` labeled `Lg`. Neither model is better here; the headline precision overstates both by the same 17 rows.

## A Pi-sized candidate: UD-IQ2_XXS (stopped early)

**Question.** Can any build of Qwen4-35B-A3B run on the Orange Pi 5 Plus (8 cores, 31 GiB RAM, no GPU)? During the P8-46 scan the scan session asked for at most 12 GB RSS and at least 12 GB MemAvailable. About 25 GiB was available, with the production Qwen3-4B server using about 4.4 GiB.

**Sizes.** Qwen publishes only `Qwen4-35B-A3B` (and FP8), with no smaller Qwen4 model. The smallest GGUFs are unsloth's 1–2-bit "UD" builds: IQ1_S 21.3 GB, IQ1_M 22.4 GB, IQ2_XXS 23.4 GB. The smallest K-quant, UD-Q2_K_XL, is 27.7 GB. ggml-org's Q2_K is 27.9 GB and the benchmarked Q4_K_M 32.9 GB. Nothing fits the 12 GB cap. IQ2_XXS fits the Pi's free RAM only by leaving about 1–2 GB of headroom. Nothing was run on the Pi.

**Laptop test.** We ran unsloth `UD-IQ2_XXS` (revision `85a5118`, both shard hashes verified) through the same procedure: same llama.cpp b12992, launcher flags, prompt, grammar, caps and client (`qwen4_iq2xxs.sh`, `qwen4_run_model.sh iq2xxs`). It passed the dev smoke test and the context check (minimum spare 1,881 tokens). Its embedded chat template differs from ggml-org's only in how earlier assistant turns are rendered. Requests are single-turn, so the rendered prompts are the same. The run was stopped at the owner's request after 6 of 32 pages, because speed alone decides the Pi question.

| Same 6 pages, 32 chunks | Qwen3-4B Q4_0 | Qwen4 Q4_K_M | Qwen4 UD-IQ2_XXS |
|---|---:|---:|---:|
| Labeled prices recovered (of 271) | 262 | 267 | 267 |
| False accepted rows | 19 | 15 | 18 |
| Model wall time | 74 s | 267 s | 1,725 s |
| Median generation / prompt speed, tokens/s (whole run) | 50.2 / 1,328 | 17.6 / 167 | 2.6 / 69 |
| Peak server RSS / device memory (whole run) | 2.6 GiB / 4,663 MiB | 14.8 GiB / 7,401 MiB | 11.1 GiB / 7,371 MiB |

All 32 IQ2_XXS chunks stopped normally, with no errors or truncation. The six pages (`096b0dc522c6`, `384eeac6c949`, `3c346e3ef95c`, `77ad6b502d78`, `83e00990e870`, `c7c5eb7eb348`) are mostly easy, so the quality columns are no evidence either way. The speed gap is the finding. IQ2_XXS is 6.5× slower than Q4_K_M on the same laptop and runtime, and 23× slower than the production model. At that rate the full 238 chunks would take about 3.5 hours. IQ "i-quant" weights are expensive to dequantize on CPU, and most experts run on CPU here.

**Pi verdict, from the laptop measurement.** On the Pi every expert runs on four Cortex-A76 cores. IQ2_XXS would generate well below its laptop rate of 2.6 tokens/s, and its RAM use would break the scan's headroom rule. The K-quants that decode quickly on CPU are all larger than the Pi's free RAM. **No published build of Qwen4-35B-A3B is practical on this Pi**, so the Pi stays on Qwen3-4B. The Pi test was cancelled, and the scan session was told before anything ran.

## Recommendation

**Collect more evidence, then replace the laptop default; do not adopt the candidate selectively.**

- *As the full extractor* the candidate adds 80 correct labeled prices (+5.8 points recall) and removes 107 false accepted rows (−7.4 points precision error) on the same 32 pages, both clearly outside page-level noise. The cost is 2.7× the laptop model time (about 55 s against 20 s per page), 14.8 GiB of RAM and nearly all of the 8 GiB GPU. At the observed rate, a run that takes the baseline one hour would take the candidate about 2 h 45 min.
- *Selectively at t = 0.25* it adds only 21 correct prices and removes 22 false rows for 2.1× the selected-chunk time, and neither difference is distinguishable from zero. The candidate's full route beats the baseline's fallback route on both metrics (0.964 vs 0.928 recall, 0.952 vs 0.902 precision), so the value is in calling it on every chunk.
- *Before replacing*: (1) confirm on a second frozen draw, since three pages supply most of the recall gain; (2) soak-test llama.cpp b12992 on the laptop, since it aborted once; and (3) treat the candidate as laptop-only: the Pi section above found no build that is practical there. Production rollout remains a separate decision.

## Reproduction and artifacts

Run from `/home/fortune/CodeProjects/First-Helios-qwen4-bench`. The original checkout supplies the venv, saved pages and labels. The model weights are at the paths in the two launcher scripts. The [model manifest](../../var/qwen-bench/model-manifest.txt) gives exact revisions, filenames and SHA-256 hashes. The [local artifacts](../../var/qwen-bench/) include each model's raw answers, per-chunk input hashes, server properties with complete chat templates, context checks, server logs, memory samples and per-page scores. The [paired comparison](../../var/qwen-bench/comparison.json) identifies every exclusive hit by page, gold item index and amount.

For a fresh run, use an empty output directory and run one model server at a time. Start the appropriate benchmark launcher in a second terminal. Stop it before starting the next one. Both launchers bind to loopback. The production launcher on port 8083 was left alone.

```bash
export PYTHONPATH=.
export HELIOS_ORIGINAL=/home/fortune/CodeProjects/First-Helios
export HELIOS_BENCH_OUT="$PWD/var/qwen-bench-repeat"
py="$HELIOS_ORIGINAL/.venv/bin/python"
s=scripts/benchmarks
"$py" "$s/qwen4_menu.py" verify

# Run once per model, with bash "$s/qwen4_baseline.sh" or bash "$s/qwen4_candidate.sh" running.
model=baseline   # use candidate on the second pass
"$py" "$s/qwen4_menu.py" "$model" smoke
"$py" "$s/qwen4_context.py" "$model"
# Sample the dedicated server PID in another terminal for the duration of heldout.
# python3 scripts/benchmarks/qwen4_monitor.py SERVER_PID > "$HELIOS_BENCH_OUT/$model/resources.jsonl"
"$py" "$s/qwen4_menu.py" "$model" heldout
"$py" "$s/qwen4_score.py" "$model"
"$py" "$s/qwen4_summary.py" "$model"

# After both passes
"$py" "$s/qwen4_score.py" compare
"$py" "$s/qwen4_variant_audit.py"
"$py" "$s/qwen4_examples.py"
# Standalone timing, after stopping the final full-run server
bash "$s/qwen4_time_fallback.sh"
"$py" "$s/qwen4_routes.py"

# Pi-sized IQ2_XXS pass (weights hashes in model-manifest.txt); stopped after 6 pages
bash "$s/qwen4_run_model.sh" iq2xxs
```
