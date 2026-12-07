#!/usr/bin/env bash
# The automated items of Beacon's acceptance checklist, against a running instance.
#
#   BEACON_URL=https://beacon.example.com scripts/acceptance.sh
#   BEACON_URL=... BEACON_PASSWORD=<panel password> scripts/acceptance.sh
#
# Without a password only what anyone can ask is checked: health, that the doors are shut, and
# that unknown paths are real 404s. With the panel password it also logs in and checks the
# things behind the login. It changes nothing: it reads, and tries two writes that must be refused.
# docker/smoke-test.sh runs it against the stack it starts, so it is tested on every change.
#
# Each line is `pass`, `FAIL` or `skip`; the exit status is non-zero if anything failed.
set -uo pipefail

URL=${BEACON_URL:?set BEACON_URL, e.g. https://beacon.example.com}
URL=${URL%/}
PASSWORD=${BEACON_PASSWORD:-}
JAR=$(mktemp)
trap 'rm -f "$JAR"' EXIT
failed=0

pass() { printf 'pass  %s\n' "$1"; }
skip() { printf 'skip  %s (%s)\n' "$1" "$2"; }
fail() { printf 'FAIL  %s: %s\n' "$1" "$2"; failed=1; }

code() { curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$@"; }

expect_code() {  # expect_code <item> <code> <curl args...>
  local item=$1 want=$2 got
  shift 2
  got=$(code "$@")
  if [ "$got" = "$want" ]; then pass "$item"; else fail "$item" "expected HTTP $want, got $got"; fi
}

# O-1: the instance answers, says which version it is, and its worker has been seen lately.
health=$(curl -s --max-time 20 "$URL/api/health" || true)
if verdict=$(printf '%s' "$health" | python3 -c '
import json, sys
from datetime import datetime, timezone
h = json.load(sys.stdin)
assert h["status"] == "ok" and h["database"] == "ok", "status " + str(h["status"])
assert h["version"], "no version"
seen = datetime.fromisoformat(h["worker_seen_at"].replace("Z", "+00:00"))
age = (datetime.now(timezone.utc) - seen).total_seconds()
assert age < 120, "worker last seen %d s ago" % age
print("version %s, worker seen %d s ago" % (h["version"], age))
' 2>&1); then
  pass "O-1 health: $verdict"
else
  fail "O-1 health" "${verdict##*$'\n'}"
fi

# S-1: no credential, no entry.
expect_code "S-1 /api/sessions without a login" 401 "$URL/api/sessions"
# A well-formed event: the body is validated before the token, so an empty one would answer 422.
event=$(python3 -c '
import json, uuid
from datetime import datetime, timezone
print(json.dumps({"event_id": str(uuid.uuid4()), "machine": "acceptance", "tool": "claude-code",
  "session_id": "acceptance", "hook_event_name": "Stop", "status": "idle",
  "timestamp": datetime.now(timezone.utc).isoformat()}))')
expect_code "S-1 /events without a token" 401 -X POST "$URL/events" \
  -H 'Content-Type: application/json' -d "$event"
expect_code "S-1 /mcp without a token" 401 -X POST "$URL/mcp" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{}'

# S-2: a wrong API path is a 404, not the panel's page, and the installer is a script, not HTML.
expect_code "S-2 unknown API path" 404 "$URL/api/nope"
if [ "$(curl -s --max-time 20 "$URL/install.sh" | head -c 2)" = '#!' ]; then
  pass "S-2 /install.sh is a script"
else
  fail "S-2 /install.sh" "does not start with #!"
fi

if [ -z "$PASSWORD" ]; then
  skip "C-4 hard floor, S-5 install command" "set BEACON_PASSWORD to log in"
else
  # A wrong password must not log in; the right one does.
  expect_code "S-1 login with a wrong password" 401 -X POST "$URL/api/auth/login" \
    -H 'Content-Type: application/json' -d '{"password":"not-the-password"}'
  got=$(code -c "$JAR" -X POST "$URL/api/auth/login" -H 'Content-Type: application/json' \
    -d "$(printf '{"password":"%s"}' "$PASSWORD")")
  if [ "$got" != 204 ]; then
    fail "login" "HTTP $got"
  else
    pass "login"
    # C-4: an action that starts or types into a session never runs without a click (ADR-037).
    for action in start_session send_to_session answer_permission; do
      expect_code "C-4 $action cannot be set to auto" 422 -b "$JAR" -X PUT \
        "$URL/api/settings/action-policies/$action" \
        -H 'Content-Type: application/json' -d '{"policy":"auto"}'
    done
    # S-5: the install command names the address Beacon is reached at.
    command=$(curl -s --max-time 20 -b "$JAR" -X POST "$URL/api/enrollments" |
      python3 -c 'import json, sys; print(json.load(sys.stdin)["command"])' 2>/dev/null || true)
    case "$command" in
      *"$URL/install.sh"*) pass "S-5 install command uses $URL" ;;
      *) fail "S-5 install command" "does not mention $URL/install.sh" ;;
    esac
  fi
fi

exit "$failed"
