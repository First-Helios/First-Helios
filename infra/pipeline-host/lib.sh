# Shared by the pipeline-host scripts (ADR-0030); sourced, never run. The caller sets HOST
# (pi | laptop) and has changed to the repository root (the deploy directory on the Pi).
#   pi:     PostgreSQL tools run in the Compose `postgres` container, as role helios.
#   laptop: tools run on the host with the connection from $DATA/.env in PG* variables
#           (python -m apps.menu_pipeline.with_db --pg): no password on a command line.
set -euo pipefail
DATA=${DATA:-.}
DC=(docker compose -f infra/docker-compose.yml -f infra/docker-compose.pi.yml --env-file .env)
PI=${PI:-orangepi@192.168.1.191}
PI_DIR=${PI_DIR:-First-Helios} # the Pi's deploy directory, relative to its user's home
SSH_OPTS=(-o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)

log() { echo "$(date -u +%FT%TZ) $*"; }
die() {
  echo "error: $*" >&2
  exit 1
}
need_host() { case "${1:-}" in pi | laptop) ;; *) die "host must be pi or laptop, not '${1:-}'" ;; esac }
need_db() { [[ "${1:-}" =~ ^[a-z_][a-z0-9_]*$ ]] || die "not a database name: '${1:-}'"; }

# pg <db> <tool> [args...]: a PostgreSQL client tool against one database; stdin and stdout
# pass through. `-d` is always given: pg_restore without it prints SQL instead of restoring.
pg() {
  local db=$1 tool=$2
  shift 2
  if [ "$HOST" = pi ]; then
    "${DC[@]}" exec -T postgres "$tool" -U helios -d "$db" "$@"
  else
    uv run --env-file "$DATA/.env" python -m apps.menu_pipeline.with_db "$db" --pg "$tool" -d "$db" "$@"
  fi
}

sql() { pg "$1" psql -X -v ON_ERROR_STOP=1 -Atc "$2"; }

# Relations a database holds outside the system schemas and outside extensions. initdb's empty
# `helios` (the PostGIS image creates postgis, topology and tiger there) has none.
USER_RELATIONS="select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where c.relkind in ('r', 'p', 'v', 'm', 'S', 'f') and n.nspname <> 'information_schema'
    and n.nspname !~ '^pg_' and not exists (select 1 from pg_depend d
      where d.classid = 'pg_class'::regclass and d.objid = c.oid and d.deptype = 'e')"

# db_state <db>: prints absent, empty or data. Fails (non-zero, message on stderr) when either
# query fails or answers anything else: an unknown state is never read as "absent" (review R2).
# Call it as `state=$(db_state <db>) || die ...`, never inside a condition.
db_state() {
  local n
  n=$(sql postgres "select count(*) from pg_database where datname = '$1'") ||
    die "could not check whether database $1 exists"
  case "$n" in
    0)
      echo absent
      return 0
      ;;
    1) ;;
    *) die "database $1: unexpected answer to the existence check: '$n'" ;;
  esac
  n=$(sql "$1" "$USER_RELATIONS") || die "could not count the relations in database $1"
  if [ "$n" = 0 ]; then
    echo empty
  elif [[ "$n" =~ ^[1-9][0-9]*$ ]]; then
    echo data
  else
    die "database $1: unexpected answer to the relation count: '$n'"
  fi
}

# db_lock [seconds]: hold var/pipeline-host/db.lock until this script exits (fd 9). swap.sh,
# recover.sh and the nightly backup take it, so a backup's pg_dump never meets a swap's database
# renames (ADR-0031 D1, Q3). Waits up to [seconds] (default 1 h) for whoever holds it.
db_lock() {
  mkdir -p "$DATA/var/pipeline-host"
  exec 9>"$DATA/var/pipeline-host/db.lock"
  flock -n 9 && return 0
  log "waiting for var/pipeline-host/db.lock (a swap, recover or backup holds it)"
  flock -w "${1:-3600}" 9 || die "var/pipeline-host/db.lock still held after ${1:-3600} s"
}

# pi_script <script> [args...]: one of these scripts on the Pi. Its login shell is fish, so the
# remote command is a plain `bash <path> <args>` (no $(...), no quoting tricks): pass simple
# arguments (names, absolute paths).
pi_script() {
  local script=$1
  shift
  ssh "${SSH_OPTS[@]}" "$PI" bash "$PI_DIR/infra/pipeline-host/$script" "$@"
}

# snapshot_open <db>: open a session on <db> that exports its snapshot and stays open (the
# coprocess SNAPSHOT) until snapshot_close; sets SNAP_ID. `pg_dump --snapshot=$SNAP_ID` and
# `backup_manifest --snapshot $SNAP_ID` then read exactly the data that session sees, however
# much a running loop writes meanwhile (review R9). One at a time.
snapshot_open() {
  coproc SNAPSHOT { pg "$1" psql -X -A -t -q -v ON_ERROR_STOP=1; }
  SNAP_PID=$SNAPSHOT_PID
  SNAP_IN=${SNAPSHOT[1]}
  printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" "SELECT pg_export_snapshot();" >&"$SNAP_IN"
  SNAP_ID=
  read -r -t 120 SNAP_ID <&"${SNAPSHOT[0]}" || true
  [[ "$SNAP_ID" =~ ^[0-9A-F]+-[0-9A-F]+-[0-9]+$ ]] || die "no exported snapshot for $1: '$SNAP_ID'"
}
snapshot_close() {
  printf '%s\n' "COMMIT;" '\q' >&"$SNAP_IN" || true
  wait "$SNAP_PID" || true
}
