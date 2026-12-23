# Rollout plan: health inspection scores (ADR-0036)

**Status:** proposed 2026-12-23. Nothing here has run. Steps 1–6 need the owner's
go-ahead; steps 7–8 need a second one after the gate.

## State (read 2026-12-23, 22:55 UTC)

- The Pi has backend `2a427e8` installed. The API container is older (started two weeks
  ago) and keeps its old code until it is recreated.
- Both databases are at `9b1e5d3c7a20`. The live frontend is `332bd17`, without #20.
- The P8-53 Gold refresh on `helios_work` started 22:44 UTC. It has no gate result
  and no approved swap.

## 0. Wait for P8-53

Start only when its gate has run **and** its swap is done or refused.

- If approved, it swaps first, on the installed `2a427e8`. Do not deploy `main` before
  that: a migrated `helios_work` would make `swap.sh` refuse.
- If refused, stop and ask. Its menu changes are in `helios_work` and would otherwise
  go public with the inspection scores.

## What deploying `main` brings

| Change | Effect of deploying it |
|---|---|
| #263 inspections | One new empty table (`6c5fff15c328`), a Gold step, an `inspection` field in the API |
| #270, #271 `validator-v15`, `v16` | **None until `rescore` or `extract` runs.** See below |
| #281 `place-v5` | Later discovery runs only. The P8-53 sweep already used this code |
| #273 damaged bundle | One bad file fails its own page, not the run |
| #277 signed monthly loop | Off by default |
| #265, #266 `restore.sh`, `recover.sh` | A restore is verified before it replaces anything. `swap.sh` uses `restore.sh` |
| #268 backups | Snapshot-consistent nightly backups, whole nights kept |
| #276, #278, #279 | Already on the Pi (cherry-picked) |
| #264, #274, #275, #280 | Documents |

**Validator v16 changes menus only when applied.** Under it, every stored page (4,954
were up to date in the last rescore) becomes due. `rescore` would run the page check on
all of them again and could withdraw some; `extract` would re-read their prices. Offline,
v15 drops 44 false prices in 26 of 4,418 saved pages (image file names), and v16 drops
442 bare numbers in 6 (wine bin labels). **This rollout runs neither command**, so
menus stay as they are. Applying v16 is a separate job with its own comparison. The
next monthly run would apply it by itself, so do it before `STOP` is removed.

## Steps up to the gate

1. **City export.** Use a new one. The City updated the data on 2026-12-15: inspections
   run to 2026-11-24 (was 2026-11-10), and 167 facilities have a newer one. The old
   `rows.csv` address is switched off; this one works:
   `https://data.austintexas.gov/api/v3/views/ecmv-9xxi/export.csv?accessType=DOWNLOAD`.
   Name it with the download date (`..._YYYYMMDD.csv`) and check the row count (about
   20,000) and the headers. Copy it to `var/inspections/` on the Pi.
2. **Backup.** Dump `helios` and `helios_work` with `dump.sh`. Save the installed code,
   the image ids, `MASTER` and `DEPLOYED_COMMIT`.
3. **Deploy `main`** with ADR-0036 Amendment 1 built and merged. Build the images, write
   `DEPLOYED_COMMIT` and `MASTER`. Do not recreate the API. Check that
   `web-bot-auth.pem` is unchanged and `STOP` is still there. Run every worker command
   with `--no-deps`: without it Compose runs `migrate` on public first.
4. **Migrate `helios_work`:** `with_db helios_work -m alembic upgrade head`.
5. **Match, check, assign.** Run `match-inspections` (read-only). Stop if any of the
   five wrong pairs is `assign`, a facility or venue is assigned twice, or the count is
   not between 2,200 and 2,350. Then run `assign-inspections`.
6. **Gold refresh** (about 2 h), then **the gate**. If P8-53 has swapped, the menus are
   the same on both sides, so no venue should be lost. Then report: venues with a
   rating, 20 of them compared with the CSV, and the gate's result.

## After the second go-ahead

7. **Migrate public, then swap.** Run the `migrate` service on `helios` (one empty
   table; the running API ignores it). Dump `helios_work`, then `swap.sh`, which
   recreates the API on the new code. Public is migrated here, not earlier, because
   nothing before the swap needs it.
8. **Frontend:** `helios-deploy-frontend origin/main` (`002132a`). The only site change
   against `332bd17` is #20. It goes last: without the data, every venue page
   would say that no inspection record is matched.

## Rollback

| When | How |
|---|---|
| Steps 3–6 | Restore `helios_work` from step 2, then the saved code and images. Public is untouched |
| The swap fails a check | `swap.sh` renames back by itself |
| After the swap | `helios-deploy-frontend 332bd17`, then `swap.sh --rollback`. The new API works on the previous database: it has the empty table |
| Back to the old backend code | **Not by redeploying alone.** The old `migrate` does not know `6c5fff15c328`, so the API would not start. First run `alembic downgrade 9b1e5d3c7a20` from the new image, on each migrated database. It drops only the rebuildable `gold.venue_inspection`, and needs the owner's explicit OK |
