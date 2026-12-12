#!/usr/bin/env bash
# Recover a host that has no public database from a night's backup dumps (ADR-0031 D2, Q8):
# drill B, or a real loss of the Pi.
#   bash infra/pipeline-host/recover.sh <helios.dump> <helios_work.dump>
# Run on the Pi from the deploy directory, with the Compose `postgres` service up and the API
# stopped. Public changes only through swap.sh, or this script on a host with no public
# database. It fails closed (ADR-0030 Amendment 4, R2): every database check reads absent,
# empty (initdb's `helios`, which holds only PostGIS's extension tables) or data, and a query
# that fails or answers anything else stops the script before it changes anything. In order:
#   1. takes var/pipeline-host/db.lock (lib.sh db_lock);
#   2. refuses unless `helios` and `helios_work` are each absent or empty. A master holding data
#      may be a month of unpublished work: the script prints what it holds and stops (dump it and
#      move it aside by hand if it really is to be replaced);
#   3. restores <helios.dump> into helios_next and <helios_work.dump> into helios_work. Both go
#      through restore.sh, so each is staged, fence-reset and verified before its name is taken.
#      The master gets its own dump, not public's: between a run and its swap, collected data
#      lives only in the master;
#   4. checks `helios` again, stops the API, then in one transaction renames an empty `helios`
#      aside and helios_next -> helios (drops the empty one after);
#   5. writes MASTER (host pi, DEPLOYED_COMMIT, the master dump's sha256);
#   6. prints what backup_manifest compares: alembic, current_menu rows. The full check is
#      `backup_manifest --db helios --expect <manifest.json>` (infra/backup/README.md).
set -euo pipefail
USAGE="usage: recover.sh <helios.dump> <helios_work.dump>"
PUBLIC_DUMP=$(realpath -m "${1:?$USAGE}")
MASTER_DUMP=$(realpath -m "${2:?$USAGE}")
cd "$(dirname "$(realpath "$0")")/../.."
# shellcheck source=infra/pipeline-host/lib.sh
. infra/pipeline-host/lib.sh
HOST=pi
[ -f "$PUBLIC_DUMP" ] || die "no such dump: $PUBLIC_DUMP"
[ -f "$MASTER_DUMP" ] || die "no such dump: $MASTER_DUMP"
[ -f DEPLOYED_COMMIT ] || die "no DEPLOYED_COMMIT in $(pwd): deploy the manifest's commit first"
COMMIT=$(tr -d '[:space:]' <DEPLOYED_COMMIT)
admin() { pg postgres psql -X -v ON_ERROR_STOP=1 -q "$@"; }

# require_unused <db> <why>: stop unless <db> is absent or empty; sets STATE_<db>.
require_unused() {
  local state
  state=$(db_state "$1") || die "could not establish the state of $1: nothing was changed"
  if [ "$state" = data ]; then
    log "$1 holds: alembic $(sql "$1" 'select version_num from alembic_version' 2>&1 || true)," \
      "current_menu rows $(sql "$1" 'select count(*) from gold.current_menu' 2>&1 || true)"
    die "$1 holds data: $2"
  fi
  printf -v "STATE_$1" %s "$state"
}

db_lock
require_unused helios "this host has a public database, so use swap.sh"
require_unused helios_work "a master exists; dump it and move it aside by hand before recovering"
log "recover: public from $PUBLIC_DUMP, master from $MASTER_DUMP, commit $COMMIT" \
  "(helios $STATE_helios, helios_work $STATE_helios_work)"
start=$(date +%s)
bash infra/pipeline-host/restore.sh pi helios_next "$PUBLIC_DUMP"
bash infra/pipeline-host/restore.sh pi helios_work "$MASTER_DUMP"

# Nothing else may have filled `helios` meanwhile; checked again just before the promotion.
require_unused helios "it changed during the recovery: helios_next and helios_work are restored, helios is untouched"
"${DC[@]}" stop api
if [ "$STATE_helios" = absent ]; then
  admin -c "ALTER DATABASE helios_next RENAME TO helios;"
else
  admin -c "DROP DATABASE IF EXISTS helios_initdb WITH (FORCE);"
  sql postgres "select count(pg_terminate_backend(pid)) from pg_stat_activity
                where datname = 'helios' and pid <> pg_backend_pid();" >/dev/null
  admin -c "ALTER DATABASE helios RENAME TO helios_initdb; ALTER DATABASE helios_next RENAME TO helios;"
  admin -c "DROP DATABASE helios_initdb WITH (FORCE);" ||
    log "warning: could not drop the empty helios_initdb; drop it by hand"
fi
log "helios_next -> helios in $(($(date +%s) - start)) s since start"

bash infra/pipeline-host/mark-master.sh pi "$COMMIT" "$(sha256sum "$MASTER_DUMP" | cut -d' ' -f1)"
log "recovered: helios alembic $(sql helios 'select version_num from alembic_version'), current_menu rows $(sql helios 'select count(*) from gold.current_menu')"
log "next: start the API, then the manifest check (infra/backup/README.md, drill B)"
