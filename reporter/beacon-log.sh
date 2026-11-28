#!/usr/bin/env bash
# beacon-log: write to and read from a Beacon project's agent ledger.
# Usage: beacon-log.sh append finding "one line" --session ID   (see beacon_log.py)
#
# Loads ~/.beacon/env (URL, machine name, token file) like beacon-hook.sh,
# then runs beacon_log.py. Unlike the hook, it passes the exit code through:
# a command run on purpose should fail loudly.
set -u

HERE="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${BEACON_ENV_FILE:-$HERE/env}"

if [ -f "$ENV_FILE" ]; then
  set -a  # export everything the env file defines
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

exec python3 "$HERE/beacon_log.py" "$@"
