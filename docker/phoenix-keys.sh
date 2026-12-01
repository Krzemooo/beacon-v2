#!/usr/bin/env bash
# Create the two API keys Beacon's tracing setup needs, once Phoenix is running
# (docker compose --profile tracing up -d). See docs/observability.md.
#
#   PHOENIX_EXPORT_API_KEY   a system key: your model proxy (LiteLLM) exports traces with it.
#   BEACON_PHOENIX_API_KEY   a user key of a read-only Phoenix user: Beacon's panel reads the
#                            traced calls with it. It can list and read; it cannot change or delete.
#
# Both are written into .env. They are never printed: run this in your own terminal, not in
# a session whose transcript someone else reads. Running it again ROTATES both keys (the old
# ones stop working), so it is also how you replace a leaked key.
#
# Needs: curl, jq, openssl. Reads PHOENIX_ADMIN_PASSWORD (default: PHOENIX_SECRET) and
# PHOENIX_PORT from .env.
# Environment overrides: ENV_FILE (default: .env in the repository root), PHOENIX_URL
# (default: http://localhost:<PHOENIX_PORT or 6006>).

set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="${ENV_FILE:-$root/.env}"

# A name only this script uses, so that it can find (and replace) what it made last time.
reader_email="beacon-reader@example.org"
reader_name="beacon-reader"
export_key_name="beacon-exporter"

die() {
  echo "phoenix-keys: $*" >&2
  exit 1
}

for tool in curl jq openssl; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
[ -f "$env_file" ] || die "$env_file not found (copy .env.example to .env first)"

# One KEY=value line from the env file, read literally: a password may contain $ or !, so the
# file is never sourced. Surrounding quotes are dropped; a missing key gives an empty string.
get_env() {
  { grep -E "^$1=" "$env_file" || true; } | tail -n 1 | cut -d= -f2- |
    sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

# Set KEY=value in the env file, replacing an existing line or appending one. The value goes
# through the environment, not the command line, so it never shows up in `ps`. The file is
# rewritten in place (cat >) so its permissions stay as they were.
set_env() {
  local tmp
  tmp="$(mktemp)"
  K="$1" V="$2" awk '
    BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
    index($0, k "=") == 1 { print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$env_file" >"$tmp"
  cat "$tmp" >"$env_file"
  rm -f "$tmp"
}

port="$(get_env PHOENIX_PORT)"
phoenix="${PHOENIX_URL:-http://localhost:${port:-6006}}"
# The same fallback compose makes: unless PHOENIX_ADMIN_PASSWORD is set, the admin's first
# password is PHOENIX_SECRET.
admin_password="$(get_env PHOENIX_ADMIN_PASSWORD)"
[ -n "$admin_password" ] || admin_password="$(get_env PHOENIX_SECRET)"
[ -n "$admin_password" ] || die "set PHOENIX_SECRET (or PHOENIX_ADMIN_PASSWORD) in $env_file"

jar_dir="$(mktemp -d)"
trap 'rm -rf "$jar_dir"' EXIT

# Phoenix may still be starting (a first start creates its tables).
for _ in $(seq 1 30); do
  if curl -fsS -m 3 "$phoenix/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS -m 3 "$phoenix/healthz" >/dev/null 2>&1 ||
  die "no answer from $phoenix/healthz (is the tracing profile running?)"

# A Phoenix that still has its factory admin password ("admin") answers 403 with a password-reset
# token to anyone who tries it, so whoever can reach it can take it over. Refuse to work with one.
default_login="$(curl -s -m 10 -o /dev/null -w '%{http_code}' -X POST "$phoenix/auth/login" \
  -H 'Content-Type: application/json' -d '{"email":"admin@localhost","password":"admin"}' || true)"
if [ "$default_login" = "403" ]; then
  die "this Phoenix still has the default admin password. Set a new one first (the Phoenix login page asks for it), then run this again."
fi

# Log in with an e-mail and a password; the session cookies go to the jar file $3.
login() {
  local body
  body="$(jq -n --arg e "$1" --arg p "$2" '{email: $e, password: $p}')"
  curl -fsS -m 10 -c "$3" -X POST "$phoenix/auth/login" \
    -H 'Content-Type: application/json' -d "$body" >/dev/null
}

# One GraphQL request with the cookies of jar $1: query $2, variables (JSON) $3. A GraphQL
# error is a 200 with an "errors" list, so it is checked here and only its message is shown.
gql() {
  local vars="${3:-}" payload answer
  [ -n "$vars" ] || vars='{}'
  payload="$(jq -n --arg q "$2" --argjson v "$vars" '{query: $q, variables: $v}')"
  answer="$(curl -fsS -m 20 -b "$1" "$phoenix/graphql" -H 'Content-Type: application/json' -d "$payload")"
  if [ "$(jq '.errors != null' <<<"$answer")" = "true" ]; then
    die "Phoenix refused a request: $(jq -r '.errors[0].message' <<<"$answer")"
  fi
  printf '%s' "$answer"
}

admin_jar="$jar_dir/admin"
login "admin@localhost" "$admin_password" "$admin_jar" ||
  die "the admin login failed: set PHOENIX_ADMIN_PASSWORD in $env_file to the admin's current password"

# --- the read-only user and its key ------------------------------------------------------------
# A user cannot be given a key by someone else, so the script creates the user with a password
# of its own making, logs in as it once, makes the key, and forgets the password. If the user
# exists from an earlier run it is deleted first, which also removes its old key.
old_id="$(gql "$admin_jar" '{ users { edges { node { id email } } } }' |
  jq -r --arg e "$reader_email" '.data.users.edges[].node | select(.email == $e) | .id')"
if [ -n "$old_id" ]; then
  gql "$admin_jar" 'mutation($ids: [ID!]!) { deleteUsers(input: {userIds: $ids}) { __typename } }' \
    "$(jq -n --arg id "$old_id" '{ids: [$id]}')" >/dev/null
fi

reader_password="$(openssl rand -hex 16)Aa1!"
gql "$admin_jar" \
  'mutation($e: String!, $n: String!, $p: String) {
     createUser(input: {email: $e, username: $n, password: $p, role: VIEWER, authMethod: LOCAL}) { user { id } }
   }' \
  "$(jq -n --arg e "$reader_email" --arg n "$reader_name" --arg p "$reader_password" '{e: $e, n: $n, p: $p}')" >/dev/null

reader_jar="$jar_dir/reader"
login "$reader_email" "$reader_password" "$reader_jar"
reader_key="$(gql "$reader_jar" \
  'mutation { createUserApiKey(input: {name: "beacon-panel", description: "Beacon panel, read only"}) { jwt } }' |
  jq -r '.data.createUserApiKey.jwt')"
[ -n "$reader_key" ] && [ "$reader_key" != "null" ] || die "no key came back for the read-only user"

# --- the exporter key ----------------------------------------------------------------------------
old_keys="$(gql "$admin_jar" '{ systemApiKeys { id name } }' |
  jq -r --arg n "$export_key_name" '.data.systemApiKeys[] | select(.name == $n) | .id')"
for id in $old_keys; do
  gql "$admin_jar" 'mutation($id: ID!) { deleteSystemApiKey(input: {id: $id}) { __typename } }' \
    "$(jq -n --arg id "$id" '{id: $id}')" >/dev/null
done
export_key="$(gql "$admin_jar" \
  'mutation($n: String!) { createSystemApiKey(input: {name: $n, description: "Trace export from the model proxy"}) { jwt } }' \
  "$(jq -n --arg n "$export_key_name" '{n: $n}')" | jq -r '.data.createSystemApiKey.jwt')"
[ -n "$export_key" ] && [ "$export_key" != "null" ] || die "no key came back for the exporter"

set_env BEACON_PHOENIX_API_KEY "$reader_key"
set_env PHOENIX_EXPORT_API_KEY "$export_key"

cat <<EOF
Two keys are now in $env_file (their values are not shown):
  BEACON_PHOENIX_API_KEY   read-only; Beacon's panel uses it
  PHOENIX_EXPORT_API_KEY   for the model proxy's trace export (give it to LiteLLM as PHOENIX_API_KEY)

Next:
  1. In $env_file set BEACON_PHOENIX_URL (from inside compose: http://phoenix:6006) and, for the
     "Open in Phoenix" links, BEACON_PHOENIX_BROWSE_URL.
  2. docker compose up -d    (recreates app and worker with the new settings)
Running this script again replaces both keys; the old ones stop working.
EOF
