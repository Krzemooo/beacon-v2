#!/usr/bin/env bash
# Prove a dump can be restored, without touching the live database.
#
#   docker/restore-test.sh [DUMP]
#
# DUMP is a file made by docker/backup.sh (default: the newest in BEACON_BACKUP_DIR, else
# ./backups). The script restores it into a throwaway Postgres container, then checks that
#   1. pg_restore finished without an error;
#   2. the schema is at the head the app image expects (`alembic heads`), so the dump will start
#      under the running image;
#   3. each core table holds a row count between the two readings backup.sh took around the dump.
# It exits non-zero on any failure, and always removes the container. It needs the stack's db and
# app services running (for the image names and the alembic head).
#
# Restoring for real, and the schedule: docs/operations.md.
set -euo pipefail
cd "$(dirname "$0")/.."

DIR=${BEACON_BACKUP_DIR:-./backups}
DUMP=${1:-$(ls -1 "$DIR"/beacon-[0-9]*Z.dump 2>/dev/null | sort | tail -n 1)}
[ -n "$DUMP" ] && [ -f "$DUMP" ] || { echo "no dump to test (looked in $DIR)" >&2; exit 1; }
[ -f "$DUMP.counts" ] || { echo "missing $DUMP.counts (written by backup.sh)" >&2; exit 1; }

# The dump must be the file backup.sh wrote, not a damaged copy.
if [ -f "$DUMP.sha256" ]; then
  (cd "$(dirname "$DUMP")" && { sha256sum -c "$(basename "$DUMP").sha256" 2>/dev/null \
    || shasum -a 256 -c "$(basename "$DUMP").sha256"; } >/dev/null) \
    || { echo "FAIL: $DUMP does not match its .sha256" >&2; exit 1; }
fi

# The same Postgres image the stack runs, so extensions (pgvector) and the dump's format match.
IMAGE=$(docker inspect "$(docker compose ps -q db)" --format '{{.Config.Image}}')
NAME="beacon-restore-test-$$"
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker run -d --name "$NAME" -e POSTGRES_USER=restore -e POSTGRES_PASSWORD=restore \
  -e POSTGRES_DB=restore "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
  docker exec "$NAME" pg_isready -U restore -d restore -q 2>/dev/null && break
  sleep 1
done
docker exec "$NAME" pg_isready -U restore -d restore -q || { echo "test database did not start" >&2; exit 1; }

START=$(date +%s)
# --no-owner: the dump names the live role, which does not exist here.
# --exit-on-error: a restore that skipped something is not a restore.
docker exec -i "$NAME" pg_restore -U restore -d restore --no-owner --no-privileges \
  --exit-on-error < "$DUMP"
echo "restored in $(( $(date +%s) - START )) s"

query() { docker exec "$NAME" psql -U restore -d restore -Atc "$1"; }

HEAD=$(docker compose exec -T app alembic heads | awk '{print $1; exit}')
HAVE=$(query 'SELECT version_num FROM alembic_version')
if [ "$HEAD" != "$HAVE" ]; then
  echo "FAIL: the dump is at migration $HAVE, the app image expects $HEAD" >&2
  exit 1
fi
echo "schema at head: $HEAD"

status=0
while read -r table before after; do
  rows=$(query "SELECT count(*) FROM $table")
  low=$before; high=$after
  if [ "$after" -lt "$before" ]; then low=$after; high=$before; fi
  if [ "$rows" -ge "$low" ] && [ "$rows" -le "$high" ]; then
    echo "ok   $table: $rows rows"
  else
    echo "FAIL $table: $rows rows, expected between $low and $high" >&2
    status=1
  fi
done < "$DUMP.counts"
[ "$status" -eq 0 ] && echo "restore test passed: $DUMP"
exit "$status"
