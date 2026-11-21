#!/usr/bin/env bash
# Acceptance check against the real image, started by compose: the things a
# green test suite on a checkout cannot prove (packaging, entrypoint, env
# wiring, cookies over real HTTP). Used by CI; runnable locally too:
#   docker/smoke-test.sh
# It runs as its own compose project with a throwaway env file, so it never
# touches your .env or a development stack, and removes everything at the end.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=$(mktemp)
JAR=$(mktemp)
compose() { docker compose -p beacon-smoke --env-file "$ENV_FILE" "$@"; }
cleanup() {
  status=$?
  [ "$status" -eq 0 ] || compose logs --tail 100 || true
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  rm -f "$ENV_FILE" "$JAR"
  exit "$status"
}
trap cleanup EXIT

URL=http://localhost:${BEACON_PORT:-8000}
PASSWORD=smoke-test-password
INGEST_SECRET=smoke-ingest-$(openssl rand -hex 8)

{
  echo "POSTGRES_PASSWORD=smoke-$(openssl rand -hex 8)"
  echo "BEACON_SECRET_KEY=$(openssl rand -hex 32)"
  echo "BEACON_INGEST_SECRET=$INGEST_SECRET"
} > "$ENV_FILE"

compose build app
# The one-off command path of the entrypoint, as an operator would use it.
HASH=$(compose run --rm --no-deps -T app \
  python -c "from beacon.auth.passwords import hash_password; print(hash_password('$PASSWORD'))")
echo "BEACON_PANEL_PASSWORD_HASH=$HASH" >> "$ENV_FILE"
compose up -d --wait

step() { printf '\n== %s\n' "$1"; }
expect_code() {  # expect_code <code> <curl args...>
  local want=$1; shift
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' "$@")
  [ "$got" = "$want" ] || { echo "expected HTTP $want, got $got: $*" >&2; exit 1; }
}

step "health, panel, SPA fallback, real 404 for unknown API routes"
curl -fsS "$URL/api/health" | grep -q '"status":"ok"'
curl -fsS "$URL/" | grep -q '<div id="root">'
curl -fsS "$URL/sessions/abc" | grep -q '<div id="root">'
expect_code 404 "$URL/api/nope"

step "the board is closed without a login"
expect_code 401 "$URL/api/sessions"

step "a reporter event at the v1 path"
TOKEN=$(compose exec -T app python -c \
  "import time; from beacon.ingest.hmac_tokens import mint_token; \
print(mint_token('smoke-host', 'smoke-session', int(time.time()) + 300, '$INGEST_SECRET'))")
NOW=$(date -u +%Y-%m-%dT%H:%M:%S+00:00)
expect_code 204 -X POST "$URL/events" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"event_id\":\"smoke-1\",\"machine\":\"smoke-host\",\"tool\":\"claude-code\",
       \"session_id\":\"smoke-session\",\"hook_event_name\":\"Notification\",
       \"status\":\"waiting\",\"message\":\"needs you\",\"timestamp\":\"$NOW\"}"

step "login, then the session is on the board"
expect_code 401 -X POST "$URL/api/auth/login" -H 'Content-Type: application/json' -d '{"password":"wrong"}'
expect_code 204 -c "$JAR" -X POST "$URL/api/auth/login" \
  -H 'Content-Type: application/json' -d "{\"password\":\"$PASSWORD\"}"
curl -fsS -b "$JAR" "$URL/api/sessions" | tee /dev/stderr | grep -q '"status":"waiting"'

step "acknowledge"
curl -fsS -b "$JAR" -X POST "$URL/api/sessions/smoke-session/ack" | grep -q '"alerting":false'

echo; echo "smoke test passed"
