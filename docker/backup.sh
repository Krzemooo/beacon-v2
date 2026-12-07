#!/usr/bin/env bash
# Dump Beacon's database to a file, with the row counts the restore test checks.
#
#   docker/backup.sh [DIR]
#
# Run it from the checkout that holds compose.yaml (or from anywhere: it moves there itself). The
# dump is a pg_dump custom-format file, `beacon-<UTC time>.dump`, in DIR (default: the environment
# variable BEACON_BACKUP_DIR, else ./backups). Next to it go `.counts` (rows per core table, read
# just before and just after the dump) and `.sha256`. Only the newest BEACON_BACKUP_KEEP (default
# 14) dumps stay. Files are readable by you alone: the dump holds the whole database.
#
# Restoring and the schedule: docs/operations.md.
set -euo pipefail
cd "$(dirname "$0")/.."

DIR=${1:-${BEACON_BACKUP_DIR:-./backups}}
KEEP=${BEACON_BACKUP_KEEP:-14}
# Tables whose size says "the right data came back". Ledger partitions are part of `ledger`.
TABLES=(sessions events projects tasks ledger audit machines)

umask 077
mkdir -p "$DIR"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
FILE="$DIR/beacon-$STAMP.dump"

# psql inside the db container, as the database's own user. Quoted on purpose: the variables are
# the container's, not this shell's.
db() { docker compose exec -T db sh -c "$1"; }

count_rows() {
  local table
  for table in "${TABLES[@]}"; do
    printf '%s %s\n' "$table" \
      "$(db "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Atc 'SELECT count(*) FROM $table'")"
  done
}

BEFORE=$(count_rows)
# A temporary name until the dump is whole: a half-written file never looks like a backup.
db 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > "$FILE.partial"
AFTER=$(count_rows)

# `PGDMP` opens every custom-format dump; an error message from pg_dump would not.
if [ "$(head -c 5 "$FILE.partial")" != "PGDMP" ]; then
  rm -f "$FILE.partial"
  echo "backup failed: the output is not a pg_dump file" >&2
  exit 1
fi
mv "$FILE.partial" "$FILE"

# One line per table: name, rows before the dump, rows after. Writers may add rows meanwhile; the
# restored count must lie between the two readings.
paste -d' ' <(echo "$BEFORE") <(echo "$AFTER" | cut -d' ' -f2) > "$FILE.counts"
(cd "$DIR" && { sha256sum "$(basename "$FILE")" 2>/dev/null || shasum -a 256 "$(basename "$FILE")"; } \
  > "$(basename "$FILE").sha256")

# Keep the newest $KEEP dumps (timestamps sort as text) and their companion files.
# (awk, not `head -n -N`: that is GNU only and macOS refuses it.)
ls -1 "$DIR"/beacon-[0-9]*Z.dump | sort | awk -v keep="$KEEP" '{ f[NR] = $0 } END { for (i = 1; i <= NR - keep; i++) print f[i] }' | while read -r old; do
  rm -f "$old" "$old.counts" "$old.sha256"
done

echo "backup written: $FILE ($(wc -c < "$FILE") bytes)"
