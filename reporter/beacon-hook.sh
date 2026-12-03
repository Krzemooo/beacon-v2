#!/usr/bin/env bash
# Claude Code hook -> Beacon reporter. Usage (from settings.json): beacon-hook.sh <HookType>
# omp's extension also runs `beacon-hook.sh @waiting` (not a hook): it prints
# {"waiting": [reply ids]}, the operator's replies waiting for the idle session
# named on stdin.
#
# Exists so the credential lives in ~/.beacon/env and ~/.beacon/token (mode
# 0600), not in settings.json, which is readable by everyone and often shared.
#
# Never fails the hook it reports on: the reporter exits 0 on every error,
# and anything missing here (python3, the reporter itself) is a silent no-op.
set -u

# Resolve everything next to this script, so it works wherever it is installed.
HOOK_DIR="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || exit 0
REPORTER="$HOOK_DIR/beacon_reporter.py"
ENV_FILE="${BEACON_ENV_FILE:-$HOOK_DIR/env}"

if [ -f "$ENV_FILE" ]; then
  set -a  # export everything the env file defines
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

# ${1:-}: under `set -u` a bare $1 with no argument would abort non-zero.
HOOK_TYPE="${1:-}"
[ -n "$HOOK_TYPE" ] || exit 0

if [ "$HOOK_TYPE" = "@waiting" ]; then
  # The extension always expects one JSON line, so a missing python3 or
  # reporter answers "nothing is waiting" rather than nothing at all.
  if command -v python3 >/dev/null 2>&1 && [ -f "$REPORTER" ]; then
    # exec: python takes over this process, so when the extension kills a
    # slow run it kills the reporter itself, not a shell that would leave
    # python running. The reporter always prints its one line and exits 0.
    exec python3 "$REPORTER" waiting
  fi
  echo '{"waiting": []}'
  exit 0
fi

command -v python3 >/dev/null 2>&1 || exit 0
[ -f "$REPORTER" ] || exit 0

# $PPID is the Claude Code process running this hook: the wake-up watcher
# (beacon_wake.py) forgets the session once that process is gone.
BEACON_AGENT_PID="$PPID" python3 "$REPORTER" report --hook-type "$HOOK_TYPE" || true
exit 0
