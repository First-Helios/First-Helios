#!/usr/bin/env bash
# Swap a gated master dump into the public database on the Pi (ADR-0030 D3, Q5; Amendment 4).
#   bash infra/pipeline-host/swap.sh <gate.json> <master.dump> <backup dir> [accept-stop reason]
#   bash infra/pipeline-host/swap.sh --rollback
# Run on the Pi from the deploy directory. In order:
#   1. the reviewed gate report (swap_gate --out) must be a valid report (gate_artifact: schema,
#      a boolean verdict that agrees with its stop reasons, digests) and, when AWAITING_SWAP
#      exists, the awaited run's. A stopped gate goes ahead only with the owner's reason as the
#      4th argument (logged). An invalid report is never overridden;
#   2. back up public `helios` (pi-helios-pre-swap-<stamp>.dump, sha256);
#   3. restore the dump into `helios_next` while the API keeps serving (restore.sh: staged,
#      fence reset, verified);
#   4. rerun the gate in the worker on the restored candidate (swap_gate --master helios_next
#      --reviewed): public and the candidate must repeat the reviewed report, digests included,
#      so the swap publishes what was reviewed (exit 3: they differ, no override). The alembic
#      revisions of public and the candidate must also match;
#   5. stop the API and, in one transaction, rename helios -> helios_prev and
#      helios_next -> helios; start the API. var/pipeline-host/SWAP_STATE records the phase;
#   6. checks: migrate exit 0, local endpoints and firsthelios.com 200, `alembic check`;
#   7. removes SWAP_STATE and var/pipeline-host/AWAITING_SWAP, so the loop (and its timer) may
#      start again.
# Any failure (or INT/TERM/HUP) after step 5 begins rolls back: helios -> helios_failed and
# helios_prev -> helios in one transaction, or, when the rename never committed, only the API's
# restart. After a SIGKILL, SWAP_STATE stays and the next swap refuses until `--rollback`, which
# reads the databases to tell the two cases apart. `helios_prev` stays until the next swap, so
# --rollback can also undo a finished swap. Both modes hold var/pipeline-host/db.lock (lib.sh
# db_lock), shared with recover.sh and the nightly backup.
set -euo pipefail
USAGE="usage: swap.sh <gate.json> <master.dump> <backup dir> [accept-stop reason] | --rollback"
MODE=${1:?$USAGE}
if [ "$MODE" != --rollback ]; then
  GATE=$(realpath -m "$1")
  DUMP=$(realpath -m "${2:?$USAGE}")
  BACKUPS=$(realpath -m "${3:?$USAGE}")
  ACCEPT=${4:-}
fi
cd "$(dirname "$(realpath "$0")")/../.."
# shellcheck source=infra/pipeline-host/lib.sh
. infra/pipeline-host/lib.sh
HOST=pi
db_lock # the nightly backup must not dump mid-rename (ADR-0031 D1)
ENDPOINTS=(/healthz /readyz "/v1/venues?limit=1" "/v1/venues?limit=1&cuisine=mexican"
  /v1/venues/category-facets /v1/price-index/cells)
PUBLIC=(https://firsthelios.com/ https://firsthelios.com/healthz "https://firsthelios.com/v1/venues?limit=1")
RUN_DIR=var/pipeline-host
STATE_FILE=$RUN_DIR/SWAP_STATE
AWAITING=$RUN_DIR/AWAITING_SWAP

admin() { pg postgres psql -X -v ON_ERROR_STOP=1 -q "$@"; }
terminate() {
  sql postgres "select count(pg_terminate_backend(pid)) from pg_stat_activity
                where datname in ('helios', 'helios_prev', 'helios_next', 'helios_failed')
                  and pid <> pg_backend_pid();" >/dev/null
}
wait_ready() {
  for _ in $(seq 1 60); do
    curl -fsS -o /dev/null http://127.0.0.1:8000/readyz 2>/dev/null && return 0
    sleep 2
  done
  return 1
}
checks() {
  local ok=0 code id
  wait_ready || {
    echo "readyz never answered"
    return 1
  }
  id=$("${DC[@]}" ps -a -q migrate)
  code=$(docker inspect "$id" --format '{{.State.ExitCode}}')
  echo "migrate exit $code"
  [ "$code" = 0 ] || ok=1
  for p in "${ENDPOINTS[@]}"; do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8000$p")
    echo "$p $code"
    [ "$code" = 200 ] || ok=1
  done
  for u in "${PUBLIC[@]}"; do
    code=$(curl -s -o /dev/null -w '%{http_code}' "$u")
    echo "$u $code"
    [ "$code" = 200 ] || ok=1
  done
  "${DC[@]}" run --rm --no-deps -T api alembic check || ok=1
  return $ok
}
# phase <name>: the swap's phase, written whole (tmp + rename) so a crash never leaves half a file.
phase() {
  mkdir -p "$RUN_DIR"
  printf 'phase=%s\nat=%s\ndump=%s\n' "$1" "$(date -u +%FT%TZ)" "${DUMP:-}" >"$STATE_FILE.tmp"
  mv "$STATE_FILE.tmp" "$STATE_FILE"
}
rollback() {
  ROLLING_BACK=1
  local next prev
  next=$(db_state helios_next) || die "could not read helios_next's state; check the databases by hand"
  if [ -f "$STATE_FILE" ] && [ "$next" != absent ]; then
    log "the interrupted swap never renamed: helios is still the pre-swap database"
  else
    prev=$(db_state helios_prev) || die "could not read helios_prev's state; check by hand"
    [ "$prev" = data ] || die "no helios_prev to roll back to"
    log "rolling back: helios -> helios_failed, helios_prev -> helios"
    "${DC[@]}" stop api
    terminate
    admin -c "DROP DATABASE IF EXISTS helios_failed WITH (FORCE);"
    admin -c "ALTER DATABASE helios RENAME TO helios_failed; ALTER DATABASE helios_prev RENAME TO helios;"
  fi
  "${DC[@]}" up -d api
  if ! wait_ready; then die "rolled back, but readyz does not answer"; fi
  rm -f "$STATE_FILE"
  log "rolled back; the API answers"
}
on_exit() {
  local rc=$?
  if [ "$rc" != 0 ] && [ -f "$STATE_FILE" ] && [ -z "${ROLLING_BACK:-}" ]; then
    log "the swap failed (exit $rc) after the API stopped: rolling back"
    (rollback) || log "THE ROLLBACK FAILED: helios may not serve; read SWAP_STATE and the databases, then swap.sh --rollback"
  fi
}

if [ "$MODE" = --rollback ]; then
  rollback
  exit 0
fi
[ ! -f "$STATE_FILE" ] ||
  die "an earlier swap was interrupted ($(tr '\n' ' ' <"$STATE_FILE")): run swap.sh --rollback first"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

# 1. The reviewed gate, on the host before anything is dumped or restored.
if ! verdict=$(python3 -m apps.menu_pipeline.gate_artifact "$GATE" --awaiting "$AWAITING"); then
  die "$GATE is not a valid gate report for this swap (see above); no owner reason overrides that"
fi
if [ "$verdict" = stopped ]; then
  [ -n "$ACCEPT" ] || die "the gate stopped ($GATE): ask the owner; a go-ahead is the 4th argument"
  log "gate stopped; going ahead on the owner's word: $ACCEPT"
fi
[ -f "$DUMP" ] || die "no such dump: $DUMP"
log "swap $DUMP (sha256 $(sha256sum "$DUMP" | cut -d' ' -f1))"

# 2. Back up public. 3. Restore into helios_next while the API serves.
bash infra/pipeline-host/dump.sh pi helios "$BACKUPS/pi-helios-pre-swap-$STAMP.dump"
bash infra/pipeline-host/restore.sh pi helios_next "$DUMP"

# 4. The gate again, on the restored candidate: is it what the owner reviewed?
FRESH="$BACKUPS/gate-candidate-$STAMP.json"
if "${DC[@]}" --profile menu run --rm --no-deps -T worker python -m apps.menu_pipeline.swap_gate \
  --public helios --master helios_next --reviewed - <"$GATE" >"$FRESH"; then
  bound=0
else
  bound=$?
fi
case "$bound" in
  0) log "the restored candidate repeats the reviewed gate ($FRESH)" ;;
  1)
    [ -n "$ACCEPT" ] || die "the restored candidate's gate stops ($FRESH): ask the owner"
    log "the restored candidate repeats the reviewed stop; the owner's word: $ACCEPT"
    ;;
  *) die "the restored candidate is not what the gate report describes (swap_gate exit $bound, $FRESH): no swap" ;;
esac
public_rev=$(sql helios 'select version_num from alembic_version')
next_rev=$(sql helios_next 'select version_num from alembic_version')
[ "$public_rev" = "$next_rev" ] ||
  die "helios_next is at $next_rev, public at $public_rev: deploy the matching code first"

# 5. The rename. From here on, any exit but success rolls back.
start=$(date +%s)
trap on_exit EXIT
trap 'exit 130' INT TERM HUP
phase renaming
"${DC[@]}" stop api
terminate
admin -c "DROP DATABASE IF EXISTS helios_prev WITH (FORCE);"
admin -c "ALTER DATABASE helios RENAME TO helios_prev; ALTER DATABASE helios_next RENAME TO helios;"
phase renamed
"${DC[@]}" up -d api
wait_ready || true
log "downtime $(($(date +%s) - start)) s"

# 6. The checks.
if ! checks; then
  rollback
  die "a check failed: rolled back to the pre-swap database (now helios; the swapped one is helios_failed)"
fi
trap - EXIT INT TERM HUP
rm -f "$STATE_FILE"
log "swap done: current_menu rows $(sql helios 'select count(*) from gold.current_menu'); helios_prev kept for --rollback"
# 7. The run that waited for this swap is read: the loop may start again (ADR-0030 Amendment 1).
if [ -f "$AWAITING" ]; then
  log "clearing AWAITING_SWAP ($(tr '\n' ' ' <"$AWAITING"))"
  rm -f var/pipeline-host/AWAITING_SWAP
fi
