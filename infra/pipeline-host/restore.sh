#!/usr/bin/env bash
# Replace one non-public database with a dump, verified before anything is replaced
# (ADR-0030 D1; Amendment 4, R1).
#   bash infra/pipeline-host/restore.sh <pi|laptop> <db> <in.dump> [sha256]
# Any failure before step 5 leaves <db> exactly as it was. In order:
#   1. preflight: the dump is a readable, non-empty regular file; its sha256 equals [sha256] when
#      given; pg_restore --list reads it; on the Pi, the database volume has room for a second
#      copy next to <db> (3 x the dump + 1 GiB); no <db>_replaced is left from an earlier run;
#   2. restores into the staging database <db>_restore (dropped and created first: only this
#      script makes it), with --no-owner --role=helios --exit-on-error, stderr kept next to the
#      dump. A failed step from here to 4 drops the staging database again;
#   3. resets menu.admission_fence: pg_restore carries the source cluster's transaction id, and
#      Menu writes are refused on a younger cluster until it is reset (P8-23);
#   4. verifies the staging database: an alembic revision this checkout's alembic/versions knows,
#      a readable gold.current_menu, and a Menu admission (menu.lock_admission(), the check every
#      Menu write makes) in a rolled-back transaction;
#   5. promotes it: one transaction renames <db> -> <db>_replaced and <db>_restore -> <db> (only
#      the second when there is no <db>), then drops <db>_replaced.
# The public `helios` database is replaced only by swap.sh.
set -euo pipefail
USAGE="usage: restore.sh <pi|laptop> <db> <in.dump> [sha256]"
DUMP=$(realpath -m "${3:?$USAGE}")
WANT_SHA=${4:-}
cd "$(dirname "$(realpath "$0")")/../.."
# shellcheck source=infra/pipeline-host/lib.sh
. infra/pipeline-host/lib.sh
HOST=$1
DB=$2
need_host "$HOST"
need_db "$DB"
[ "$DB" != helios ] || die "the public database is replaced only by swap.sh"
STAGE=${DB}_restore
OLD=${DB}_replaced
admin() { pg postgres psql -X -v ON_ERROR_STOP=1 -q "$@"; }

# 1. Preflight: nothing is dropped or created before these pass.
[ -f "$DUMP" ] || die "no such dump: $DUMP"
[ -r "$DUMP" ] || die "cannot read the dump: $DUMP"
[ -s "$DUMP" ] || die "the dump is empty: $DUMP"
SHA=$(sha256sum "$DUMP" | cut -d' ' -f1)
if [ -n "$WANT_SHA" ]; then
  [[ "$WANT_SHA" =~ ^[0-9a-f]{64}$ ]] || die "not a sha256: '$WANT_SHA'"
  [ "$SHA" = "$WANT_SHA" ] || die "the dump's sha256 is $SHA, not $WANT_SHA: $DUMP"
fi
log "restore $DUMP -> $DB ($HOST) through $STAGE, sha256 $SHA"
pg postgres pg_restore --list <"$DUMP" >/dev/null || die "pg_restore cannot read $DUMP"
if [ "$HOST" = pi ]; then
  avail_kb=$("${DC[@]}" exec -T postgres df -Pk /var/lib/postgresql/data | awk 'NR == 2 {print $4}')
  [[ "$avail_kb" =~ ^[0-9]+$ ]] || die "could not read the database volume's free space"
  need_kb=$(($(stat -c %s "$DUMP") * 3 / 1024 + 1048576))
  [ "$avail_kb" -ge "$need_kb" ] ||
    die "the database volume has ${avail_kb} KiB free; a second copy of $DB needs ${need_kb} KiB"
else
  log "free space: not checked on the laptop"
fi
old_state=$(db_state "$OLD") || die "could not read the state of $OLD"
[ "$old_state" = absent ] ||
  die "$OLD exists (an earlier restore promoted but could not drop it): check it, drop it by hand"
target_state=$(db_state "$DB") || die "could not read the state of $DB"

# 2. The restore, into the staging database.
abandon() {
  admin -c "DROP DATABASE IF EXISTS $STAGE WITH (FORCE);" || log "could not drop $STAGE"
  die "$1; $DB is unchanged"
}
start=$(date +%s)
admin -c "DROP DATABASE IF EXISTS $STAGE WITH (FORCE);" -c "CREATE DATABASE $STAGE OWNER helios;"
ERR="$DUMP.restore-$DB.err"
if ! pg "$STAGE" pg_restore --no-owner --role=helios --exit-on-error <"$DUMP" 2>"$ERR"; then
  abandon "pg_restore failed ($(wc -l <"$ERR") stderr lines in $ERR)"
fi
log "pg_restore ok in $(($(date +%s) - start)) s ($(wc -l <"$ERR") stderr lines)"

# 3. The admission fence.
sql "$STAGE" "select setval('menu.admission_fence', txid_current(), true);" >/dev/null ||
  abandon "the admission-fence reset failed"
log "admission fence reset"

# 4. Verify before anything is replaced.
rev=$(sql "$STAGE" "select version_num from alembic_version") || abandon "no alembic_version"
[[ "$rev" =~ ^[0-9a-f]+$ ]] || abandon "not an alembic revision: '$rev'"
grep -qE "^revision(: str)? = ['\"]$rev['\"]" alembic/versions/*.py ||
  abandon "revision $rev is not in this checkout's alembic/versions (a dump from other code?)"
rows=$(sql "$STAGE" "select count(*) from gold.current_menu") || abandon "gold.current_menu unreadable"
sql "$STAGE" "BEGIN; select menu.lock_admission(); ROLLBACK;" >/dev/null ||
  abandon "a Menu admission fails on the restored copy"
log "verified $STAGE: alembic $rev, current_menu rows $rows, Menu admission ok"

# 5. Promote.
if [ "$target_state" = absent ]; then
  admin -c "ALTER DATABASE $STAGE RENAME TO $DB;" ||
    die "could not rename $STAGE to $DB: the verified copy waits in $STAGE"
else
  sql postgres "select count(pg_terminate_backend(pid)) from pg_stat_activity
                where datname = '$DB' and pid <> pg_backend_pid();" >/dev/null
  admin -c "ALTER DATABASE $DB RENAME TO $OLD; ALTER DATABASE $STAGE RENAME TO $DB;" ||
    die "the rename failed (a client reconnected to $DB?): $DB is unchanged, the verified copy waits in $STAGE"
  admin -c "DROP DATABASE $OLD WITH (FORCE);" ||
    log "warning: could not drop $OLD; drop it by hand (the next restore refuses while it exists)"
fi
log "restored $DB: alembic $rev, current_menu rows $rows (was: $target_state)"
