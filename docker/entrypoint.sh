#!/bin/sh
# With arguments, run them instead of the server, so one-off commands work:
#   docker compose run --rm app beacon-hash-password
# Without, bring the schema up to date and hand the process over to uvicorn.
# `exec` makes uvicorn PID 1, so `docker stop` signals it directly and it
# shuts down cleanly instead of being killed after the timeout.
set -eu
if [ "$#" -gt 0 ]; then
  exec "$@"
fi
alembic upgrade head
exec uvicorn --factory beacon.main:create_app --host 0.0.0.0 --port 8000 --proxy-headers --ws-max-size 65536
