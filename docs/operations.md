# Running Beacon: upgrades, backups and checks

For an installation that runs on its own host with Docker Compose (see the README for the first
start). Everything here is run in the directory that holds `compose.yaml`.

## Upgrade

The image on the host is whatever `BEACON_IMAGE` names (a published image, or the one
`docker compose build` makes). To move to a newer one:

```bash
docker/backup.sh                      # always first: a migration cannot be undone by a rollback
docker compose pull                   # skip if you build the image yourself
docker compose up -d --wait
```

Only the app runs migrations, when it starts; the worker waits until the app is healthy and
refuses to run on a schema that is not at the head the image expects. A migration can delete or
reshape data (migration 0022, for one, deleted the sessions that belonged to no project), and the dump from
before it is the way back: restore it and start the older image.

Check what is running:

```bash
curl -fsS http://localhost:8000/api/health     # status, version, and when the worker was last seen
docker compose ps                              # db, app and worker should be healthy
```

## Backup

`docker/backup.sh [DIR]` writes a `pg_dump` of the whole database (custom format, so
`pg_restore` can restore all of it or one table) to `DIR`, `$BEACON_BACKUP_DIR` or `./backups`:

| File | What it is |
|---|---|
| `beacon-<UTC time>.dump` | the dump |
| `beacon-<UTC time>.dump.sha256` | its checksum |
| `beacon-<UTC time>.dump.counts` | rows in the core tables just before and just after the dump |

Only the newest `BEACON_BACKUP_KEEP` (default 14) dumps stay. Files are readable by their owner
only: a dump holds every session, prompt and ledger entry Beacon has stored, so treat it like the
database. It does not hold `.env` (the secrets that start the stack), so keep that somewhere safe
too. A dump on the same disk does not survive the loss of the host: copy `DIR` to another machine
(`rsync`, a backup tool) as well.

To run it every night, a systemd timer (adjust the paths and user):

```ini
# /etc/systemd/system/beacon-backup.service
[Unit]
Description=Beacon database backup

[Service]
Type=oneshot
WorkingDirectory=/opt/beacon
Environment=BEACON_BACKUP_DIR=/srv/beacon-backups
ExecStart=/opt/beacon/docker/backup.sh

# /etc/systemd/system/beacon-backup.timer
[Unit]
Description=Nightly Beacon backup

[Timer]
OnCalendar=*-*-* 02:15:00
Persistent=true

[Install]
WantedBy=timers.target
```

`systemctl enable --now beacon-backup.timer`, then `systemctl list-timers beacon-backup` shows the
next run. A failed run leaves the unit in the `failed` state (`systemctl status beacon-backup`).

## Prove a backup restores

A backup nobody has restored is a hope. `docker/restore-test.sh [DUMP]` restores the newest dump
(or the one you name) into a throwaway Postgres container and checks that

1. `pg_restore` finishes without an error;
2. the schema is at the head the running app image expects;
3. each core table has a row count between the two readings in the `.counts` file.

It never touches the live database, removes its container afterwards and exits non-zero on any
failure. Run it after the first backup and then on a schedule (weekly, from a second timer like the
one above); a restore that fails is found while the live database is still fine.

## Restore for real

This replaces the database with the dump's contents. Stop the writers first:

```bash
docker compose stop app worker
docker compose exec -T db sh -c 'dropdb -U "$POSTGRES_USER" --if-exists "$POSTGRES_DB" \
  && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker compose exec -T db sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error' < DIR/beacon-<time>.dump
docker compose up -d --wait
```

The dump does not carry roles. With the optional tracing profile, `docker compose --profile tracing
up -d` runs `phoenix-db-init` again, which recreates Phoenix's role. If the dump is older than the
image, the app migrates it forward when it starts.

## Logs

Each service keeps its last 30 MB of log (three files of 10 MB), so a long-running host does not
fill its disk. `docker compose logs --since 1h app worker` reads them. The setting applies when a
container is created: after pulling a compose file that first has it, `docker compose up -d`
recreates the services.

## Automated checks against a running instance

`scripts/acceptance.sh` is the checklist's automated part:

```bash
BEACON_URL=https://beacon.example.com scripts/acceptance.sh
BEACON_URL=https://beacon.example.com BEACON_PASSWORD=<panel password> scripts/acceptance.sh
```

Without a password it checks health (the version, and that the worker was seen in the last two
minutes), that `/api/sessions`, `/events` and `/mcp` refuse a caller without a credential, that
an unknown API path is a real 404 and that `/install.sh` is a script. With the password it also
checks that the three actions which start or type into a session cannot be set to `auto`, and that
the install command names the address you used. It changes nothing, and exits non-zero if
anything failed. `docker/smoke-test.sh` runs it on every change.

## Cut a release

A release is a version tag; `.github/workflows/image.yml` does the rest. Check the running image first,
with `scripts/acceptance.sh` (above) and the manual items of the checklist: a real model endpoint, a real
knowledge base and real agent sessions.

1. Set the same `X.Y.Z` in `backend/pyproject.toml` (and its entry in `backend/uv.lock`) and in
   `frontend/package.json` and `package-lock.json`, and merge it to `main`. `/api/health` reports the
   backend's version.
2. Tag the merged commit and push the tag:

   ```bash
   git tag -a vX.Y.Z -m "Beacon X.Y.Z" && git push origin vX.Y.Z
   ```

3. The workflow refuses a tag that is not `v<version>` of both manifests, publishes the amd64 and arm64
   image as `ghcr.io/<owner>/beacon-v2:vX.Y.Z`, then creates the GitHub release with generated notes.
   A tag with a suffix (`v2.1.0-rc.1`) is marked a pre-release.

To run a release on a host, pin it: `BEACON_IMAGE=ghcr.io/<owner>/beacon-v2:vX.Y.Z` in `.env`, then
the upgrade steps above (back up first).
