#!/bin/sh
# Bring the schema up to date, then hand the process over to uvicorn.
# `exec` makes uvicorn PID 1, so `docker stop` signals it directly and it
# shuts down cleanly instead of being killed after the timeout.
set -eu
alembic upgrade head
exec uvicorn --factory beacon.main:create_app --host 0.0.0.0 --port 8000 --proxy-headers
