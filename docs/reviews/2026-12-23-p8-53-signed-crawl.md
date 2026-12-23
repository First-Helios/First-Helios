# P8-53: the signed crawl (ADR-0035 Stage 2)

**Session:** P8-53, 2026-12-23. The crawl, menu fetch, Gold refresh and gate ran on the Orange Pi
(master `helios_work`); the extraction model ran on the laptop GPU.
**Follows:** [ADR-0035](../adr/0035-declared-crawler-identity.md) Stage 2 and Amendment 3 (#277);
the refusal census in [P8-51](./2026-12-07-p8-51-blocked-websites.md).
**Status:** not swapped. The gate stopped. §7 and §8 say what is left.

## 1. Summary

| Step | Outcome |
|---|---|
| Approval | Cloudflare approved the bot. The owner halted the December monthly run in batch 043; `var/pipeline-host/STOP` is still in place. |
| Pilot | 50 hosts Cloudflare had refused: **43 no longer refused** (§2). |
| Signed crawl | 882 venues. 378 got a first menu link (§3). |
| Browser pass | 59 venues whose pages need JavaScript: 19 more (§3). Renders are unsigned. |
| Second pass | 338 venues: 15 more. **204 sites still have an unreadable robots.txt** (§3). |
| Menu fetch | 679 pages, 597 succeeded. 145 of 214 previously refused pages recovered (§4). |
| Extraction | 1,271 pages, 0 failed, 3.6 h (§5). |
| Working copy against public | Venues with a menu 1,233 → **1,993**; Gold rows 99,550 → **152,544**. **Most of this is the December monthly run, not signing** (§6). |
| Gate | **Stopped** on two lost venues, now explained: both were renamed, and their menus are on the successor venues (§7). |

**There was no unsigned control group.** Every refused site was fetched signed. None was fetched
unsigned at the same time, so a site may have opened for another reason: its owner changed a
setting, or an earlier refusal expired. The figures say what the signed run got, not what the
signature caused.

## 2. Pilot

50 hosts drawn with a fixed seed from the P8-51 census: 38 Cloudflare challenges and 12 Cloudflare
blocks. One signed robots.txt and one signed page request per host, no database.

| Result | Hosts |
|---|---:|
| Page served (`200`) | 36 |
| Page answered `404`, not a refusal | 7 |
| robots.txt unreadable (4 are still a Cloudflare block) | 6 |
| Redirect refused | 1 |

## 3. Crawl

**First pass**, `--signed-identity --follow-menu-hubs --workers 4 --ignore-cooldown`, no `--render`
(renders are unsigned), on the 882 venues behind a Cloudflare refusal in the P8-51 census.

It stopped after 514 venues. `texashotelvegas.com` sent a Cloudflare challenge with status `200`,
which Bronze refused as an outcome. #278 fixes that. Until it was deployed, the run was resumed
nine times with the raising venues set aside; the second pass covered them. Latest verdict per
website after the first pass:

| Verdict | Websites |
|---|---:|
| Succeeded | 458 |
| No menu found | 240 |
| robots.txt unreadable | 45 |
| `404` | 38 |
| Redirect refused | 14 |
| PDF menu only | 11 |
| Still `403` | 10 |
| Other | 20 |

- **Browser pass:** 59 venues on 27 sites; 103 renders, 93 succeeded. Of the 10 failures, 9 were
  `403` and 1 a challenge, so browser signing isn't needed yet.
- **Second pass**, after deploying `9321f19` (`b1dbc7c` + #278): 338 venues, namely 278 with an
  unreadable robots.txt, 43 with another Cloudflare refusal, 8 with an old cached answer and the 9
  set aside. Signing did not help the unreadable robots.txt files.

In all, 920 menu links on 433 venues were first saved during these passes.

## 4. Menu fetch

Signed, with `--render`.

| | Pages | Succeeded | Failed |
|---|---:|---:|---|
| Refused before (`403`, `429`, `503`, robots.txt) | 214 | 145 | robots.txt 41, `403` 15 (Toast among them), `404` 6, not a menu 3, other 4 |
| Never fetched | 465 | 452 | robots.txt 13 |

18 of these pages (12 and 6) first answered as JavaScript only and were then rendered; the table
counts their final outcome.

## 5. Extraction

1,271 due pages (931 new, 340 changed), all extracted, 0 failed, 13,104 s of wall time (349 pages an
hour). 699 pages reused stored model output. 110 pages were flagged and 7 were empty. It wrote
81,492 items and 54,283 prices.

## 6. The working copy against public

| | Public | Working copy |
|---|---:|---:|
| Venues with a menu | 1,233 | 1,993 |
| Gold rows | 99,550 | 152,544 |
| Citywide median | $10.95 | $10.99 |
| Venues in the price index | 693 | 1,032 |
| Price index rows | 1,070 | 510 |

834 venues gained a menu and 74 lost one. The price index has fewer rows only because no Gold row
had a course label (§8).

**What the signed crawl contributed:** the links first saved on 2026-12-23 carry 25,171 Gold rows on
**279 venues**. That is the most the new links can explain of the 834, and it leaves out venues
regained by re-fetching a refused page (§4). The rest came with the December monthly run, which is in
the same database.

## 7. The gate

`swap_gate` stopped: 2 lost venues unclassified, 15597 and 18051. Rows and venues both rise, so its
other two bars hold.

| Kind of loss | Venues |
|---|---:|
| `r4_withdrawal` (no longer a menu page; 40 are one Taco Bell dish page) | 65 |
| `site_change` | 5 |
| `unclassified` | 2 |
| `jsonld_precedence` | 1 |
| `unsectioned` | 1 |

**The two unclassified venues are renames, not losses.** The November Overture data changed their
names, and the lifecycle step (2026-12-04) read each as a rebrand: it closed the old venue and opened
a new one at the same place. Gold leaves out closed venues. The menus are there, on the new ids:

| Closed | Successor | Rows on the successor's organization |
|---|---|---:|
| 18051 "Kababque" | 36313 "Kababeque" | 19 |
| 15597 "Stubblefield's" (`rockystexasbbq.com`) | 38002 "TeamStubblefield" | 37 |

- **The gate doesn't know a venue can close**, so it looks for a page-level reason and finds none.
- **The `jsonld_precedence` venue (19143, De Lucca) is mislabelled the same way.** Overture closed it
  too, and it has no successor. It is not the bug #176 fixed coming back.
- **A real leftover:** 15597's Toast page (25 rows) did not move to the successor. The lifecycle step
  moved only the venue's main menu link. It is the only such case among the 5 rebrands so far.
- Overture's new names are spelling variants here, so "rebrand" overstates it. The successor ids mean
  old links to these two venues stop showing a menu.

**#269 would also stop this swap** if it is merged first: it bars losing 5 % of public's venues
whatever the gains, and 74 of 1,233 is 6.0 %.

## 8. Open before a swap

1. **Course labels:** done 2026-12-23 21:52 UTC. `label_courses --commit` inserted 46,298 rows
   (17,579 abstained) after a backup; a second dry run found 0 left. Gold shows them only after its
   next refresh.
2. **Wrong menus:** ADR-0015 Amendment 6, proposed in its own PR. It would withdraw 34 records,
   1,144 Gold rows on 22 venues.
3. **Then:** sweep, rescore, Gold refresh (about 2 h) and the gate again. *This section will hold the
   result.*

**Owner decisions:** the swap; whether signing becomes the default for the monthly loop (it needs a
deploy that includes #277); catering prices mixed into menus; whether the gate should classify a
closed venue with a successor as `rebranded`.

## 9. Backups and outputs

On the Pi, in `~/helios-backups/p8-53/`: `helios_work-before-signed.dump`,
`helios_work-before-extract.dump`, `helios_work-before-labels.dump`. Run outputs are in
`var/p8-53/` (untracked), the gate report in `var/p8-53/wrap/gate.out`.
