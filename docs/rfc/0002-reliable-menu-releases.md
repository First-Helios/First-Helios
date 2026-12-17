# RFC-0002 · Reliable menu releases

**Draft for owner review** · 12 December 2026 · Codex

[Full review and priorities](../reviews/2026-12-12-repository-review.md) ·
[Evidence and reproduction notes](../reviews/2026-12-12-review-evidence.md) ·
[Peer comparison](../reviews/2026-12-12-repository-review.md#what-similar-services-do)

## Summary

**Approve recovery and release checks as the first work from the December review.**
Before replacing a database, prove that both the public and work databases can be
restored and that the reviewed candidate is the one about to go live. Before expanding
collection, check which prices, locations and menu sections disappeared in the rebuild.
Automate the comparisons and keep publication with the owner.

## Motivation

On a restored December 2 work database, the release gate passed two builds of the same
saved menus. Both had **693 indexed venues, 58,476 placed prices and a $10.95 median**.
One lost all 649 course-specific index rows. Recording the pinned section labels and
rebuilding restored them and changed the sorting group of 12,776 listings.
[The replay](../reviews/2026-12-12-review-evidence.md#what-the-release-gate-accepted)
shows why a stable city median cannot prove that browsing still works.

Separately, [simulated recovery failures](../reviews/2026-12-12-review-evidence.md#recovery-and-publication-tests)
showed that the host scripts could request a database drop after a failed check.
Those tests used stand-ins. The review found no evidence of live data loss.

## Detailed design

Use the existing pipeline, Postgres, CI and monthly review packet. The following draft
pull requests describe work in progress on December 12. Each row gives the evidence
needed to accept the combined change.

| Review order | Work under review | Acceptance test |
| --- | --- | --- |
| 1 · Protect recovery (R1–R3, R9) | Review [#265](https://github.com/First-Helios/First-Helios/pull/265) → [#266](https://github.com/First-Helios/First-Helios/pull/266) → [#267](https://github.com/First-Helios/First-Helios/pull/267) in order. Review [#268](https://github.com/First-Helios/First-Helios/pull/268) independently. | Restore a complete backup on a disposable host. Missing inputs, query failures and mismatched reviews must preserve the previous data. Interrupt promotion and demonstrate rollback through an API content check. |
| 2 · Verify the candidate (R4–R5) | [#269](https://github.com/First-Helios/First-Helios/pull/269) builds on #267. Integrate [#272](https://github.com/First-Helios/First-Helios/pull/272) with it. | Rescore, label at the approved pin, check for missing labels, rebuild Gold and reconcile it with the API. Require a valid gate report for this run. Exercise complete and partial course loss. |
| 3 · Review changed prices (R7, R8, R11) | [#270](https://github.com/First-Helios/First-Helios/pull/270) → [#271](https://github.com/First-Helios/First-Helios/pull/271) address image names and wine-bin numbers. [#273](https://github.com/First-Helios/First-Helios/pull/273) isolates damaged files. | Replay identical inputs offline. List every added or removed price with evidence. Retain valid high prices and keep unresolved archive damage visible to the reviewer. |

**One gap remains in the proposed gate.** In a [combined test](../reviews/2026-12-12-review-evidence.md#follow-up-integration-check),
the draft stopped total course loss but passed a simulated loss of all 168 breakfast rows.
Compare each previously populated course by currency and area type, including its category
key. Block an unexpected disappearance. Record deliberate changes to the pin or scope
separately so an owner can review them against the old baseline.

### Remaining work

- **Preserve valid menus.** Defer inconclusive render failures, confirm unchanged redirects
  (R6), share a single saved answer across simultaneous identical inputs (R7), and test
  old robots cache entries against the proposed policy (R10). Only an earlier price that
  can actually appear should hide a duplicate on a later page (R13).
- **Define what a price means.** Check raised cents in PDFs and exclude equipment catalogs
  (R11). Show both weighting methods before changing how shared printed prices count
  (R12). The alternative changed 35 venue medians by as much as $4.
- **Reduce repeated reads.** A [local trial](../reviews/2026-12-12-review-evidence.md#measured-implementation-options)
  cut 11,799 SQL calls to 11 across fetch planning, extraction planning and placement.
  Compare results at the same instant, then time a full run on the Pi before making
  a scheduling decision.
- **Pilot a budget search.** Show breakfast listings at or below $10 with the venue,
  portion when known, source and observation date. The [baseline](../reviews/2026-12-12-repository-review.md#first-product-experiment)
  had 846 listings observed within 45 days at 109 venues. Sample false matches and
  missed items before expanding to public price alerts.

## Drawbacks and alternatives

Restore drills consume disk and time. Run small failure tests on pull requests and full
drills on disposable copies before changing the release path. A counts-only check is
cheaper but missed the replay failure. Manual sampling remains useful for interpreting
prices, especially when a cited number is real but represents a product code.

## Unresolved questions

1. Should the monthly loop insert labels automatically at the existing pin as #272
   proposes? I recommend it if a failed check stops the rebuild and abstentions are
   counted separately.
2. Which ordering channels and shared price observations should count toward a
   restaurant comparison? Keep current eligibility and weighting until the owner
   reviews the side-by-side results.
