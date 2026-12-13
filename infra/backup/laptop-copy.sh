#!/usr/bin/env bash
# The laptop's monthly second copy (ADR-0031 Q5b): `restic copy` from R2 into a repository on the
# laptop. The Pi's token can delete objects in R2, so a compromised Pi could delete its own
# backups; this copy only ever adds, from the laptop's side.
#   bash infra/backup/laptop-copy.sh [repository dir]      # default ~/helios-restic
# Reads the laptop's ~/.config/helios-ops/ (or HELIOS_OPS): r2.env and restic-password, both from
# the password manager. The laptop repository has the same password. The first run creates it
# with R2's chunker parameters, so copies deduplicate. Then it keeps whole nights as backup.sh
# does (review R9): the 7/5/12 policy runs over the manifests alone, every snapshot of a kept
# night is kept, and nothing is forgotten if a kept night lacks a member in this copy. restic's
# default grouping (host and paths) would apply the policy to each dump on its own and, after a
# night's partial retry, forget the dump that belongs to a kept manifest. It checks the copy and
# prints the newest night. Run on drill A's day, after the month's swap, from a checkout.
set -euo pipefail
CONF=${HELIOS_OPS:-$HOME/.config/helios-ops}
DEST=$(realpath -m "${1:-$HOME/helios-restic}")
cd "$(dirname "$(realpath "$0")")/../.." # python3 -m apps.menu_pipeline.backup_retention
RHOST=helios-pi
set -a
# shellcheck source=/dev/null # the host's secrets, never in the repo
. "$CONF/r2.env"
set +a
export RESTIC_FROM_REPOSITORY=$RESTIC_REPOSITORY RESTIC_FROM_PASSWORD_FILE=$CONF/restic-password
export RESTIC_REPOSITORY=$DEST RESTIC_PASSWORD_FILE=$CONF/restic-password
start=$SECONDS
if [ ! -f "$DEST/config" ]; then
  restic init --copy-chunker-params
fi
restic copy --host "$RHOST"
SNAPSHOTS=$(mktemp)
trap 'rm -f "$SNAPSHOTS"' EXIT
restic snapshots --host "$RHOST" --json >"$SNAPSHOTS"
KEPT=$(restic forget --host "$RHOST" --path /manifest.json \
  --keep-daily 7 --keep-weekly 5 --keep-monthly 12 --dry-run --json |
  python3 -m apps.menu_pipeline.backup_retention --snapshots "$SNAPSHOTS")
mapfile -t KEEP <<<"$KEPT"
if [ "${#KEEP[@]}" = 0 ] || [ -z "${KEEP[0]}" ]; then
  echo "error: retention: no complete night to keep" >&2
  exit 1
fi
echo "keeping ${#KEEP[@]} nights: ${KEEP[*]}"
restic forget --host "$RHOST" --group-by host "${KEEP[@]/#/--keep-tag=}" --prune
restic check
echo "laptop copy in $((SECONDS - start)) s: $(restic snapshots --host "$RHOST" --path /manifest.json --latest 1 --compact | sed -n 3p)"
