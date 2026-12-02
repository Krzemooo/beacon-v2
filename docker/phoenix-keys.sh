#!/usr/bin/env bash
# Secrets and API keys for Beacon's tracing setup (the compose profile `tracing`).
# See docs/observability.md.
#
#   docker/phoenix-keys.sh --init-secrets
#     Before Phoenix first starts: generates whichever of PHOENIX_SECRET, PHOENIX_DB_PASSWORD
#     and PHOENIX_ADMIN_PASSWORD is not set in .env yet, and writes it there. A value that is
#     already set is never changed.
#
#   docker/phoenix-keys.sh
#     Once Phoenix is running (docker compose --profile tracing up -d): creates the two API keys.
#       PHOENIX_EXPORT_API_KEY   a system key: your model proxy (LiteLLM) exports traces with it.
#       BEACON_PHOENIX_API_KEY   a user key of a read-only Phoenix user: Beacon's panel reads the
#                                traced calls with it. It can list and read; it cannot change or
#                                delete.
#     Running it again ROTATES both keys (the old ones stop working), so it is also how you
#     replace a leaked key.
#
#   docker/phoenix-keys.sh --set-admin-password
#     Only for an install whose admin still has the old password (PHOENIX_SECRET, which was the
#     fallback before PHOENIX_ADMIN_PASSWORD was required): changes it to PHOENIX_ADMIN_PASSWORD.
#     The old one is read from PHOENIX_SECRET, or from PHOENIX_CURRENT_ADMIN_PASSWORD if you
#     set that in the environment.
#
# Everything goes into .env and nothing is printed: run this in your own terminal, not in a
# session whose transcript someone else reads.
#
# Needs: openssl; for the keys also curl and jq. Reads PHOENIX_ADMIN_PASSWORD (the admin's
# current password) and PHOENIX_PORT from .env.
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

mode="keys"
case "${1:-}" in
  "") ;;
  --init-secrets) mode="init-secrets" ;;
  --set-admin-password) mode="set-admin-password" ;;
  *) die "usage: $0 [--init-secrets | --set-admin-password]" ;;
esac

tools="openssl"
[ "$mode" = "init-secrets" ] || tools="curl jq openssl"
for tool in $tools; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
[ -f "$env_file" ] || die "$env_file not found (copy .env.example to .env first)"

# One KEY=value line from the env file, read literally: a password may contain $ or !, so the
# file is never sourced. Surrounding quotes are dropped; a missing key gives an empty string.
# A carriage return (a file saved with Windows line ends) is dropped too, as compose does:
# otherwise `KEY=` followed by one would count as set here and as empty in compose.
get_env() {
  { grep -E "^$1=" "$env_file" || true; } | tail -n 1 | cut -d= -f2- | tr -d '\r' |
    sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

# Set KEY=value in the env file, replacing an existing line or appending one. The value goes
# through the environment, not the command line, so it never shows up in `ps`. The new content
# goes into a sibling file (first a copy of the original, so it keeps the original's
# permissions) that is then renamed over it: an interrupted run or a full disk never leaves a
# half-written .env, which holds every other secret of the installation too.
set_env() {
  env_tmp="$(mktemp "$env_file.XXXXXX")"
  cp -p "$env_file" "$env_tmp"
  K="$1" V="$2" awk '
    BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
    index($0, k "=") == 1 { print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$env_file" >"$env_tmp"
  mv -f "$env_tmp" "$env_file"
}

env_tmp=""
jar_dir=""
# Both may hold secrets: the temporary .env copy (left only by a failed set_env) and the cookies.
trap 'rm -rf ${jar_dir:+"$jar_dir"} ${env_tmp:+"$env_tmp"}' EXIT

# --- --init-secrets ------------------------------------------------------------------------------
# Hex values: the database password goes into a URL, and compose would read a $ in any of them.
# The value reaches set_env as a function argument, which is not a process: it never shows in `ps`.
if [ "$mode" = "init-secrets" ]; then
  for name in PHOENIX_SECRET PHOENIX_DB_PASSWORD PHOENIX_ADMIN_PASSWORD; do
    if [ -n "$(get_env "$name")" ]; then
      echo "$name: already set, kept"
    else
      # A plain assignment, so that `set -e` stops the script if openssl fails.
      value="$(openssl rand -hex 32)"
      set_env "$name" "$value"
      echo "$name: generated"
    fi
  done
  echo "Next: docker compose --profile tracing up -d, then docker/phoenix-keys.sh"
  exit 0
fi

# --- the API keys --------------------------------------------------------------------------------
port="$(get_env PHOENIX_PORT)"
phoenix="${PHOENIX_URL:-http://localhost:${port:-6006}}"
admin_password="$(get_env PHOENIX_ADMIN_PASSWORD)"
[ -n "$admin_password" ] || die "set PHOENIX_ADMIN_PASSWORD in $env_file (see --init-secrets)"

jar_dir="$(mktemp -d)"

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

# Log in with an e-mail and a password; the session cookies go to the jar file $3. The password
# reaches jq through its environment and curl through stdin: a command line is visible to every
# user of the machine (`ps`), so no secret is ever an argument.
login() {
  E="$1" P="$2" jq -n '{email: env.E, password: env.P}' |
    curl -fsS -m 10 -c "$3" -X POST "$phoenix/auth/login" \
      -H 'Content-Type: application/json' --data-binary @- >/dev/null
}

# One GraphQL request with the cookies of jar $1: query $2, variables (JSON) $3. The variables
# may hold a password, so they travel like the login's (environment, stdin). A GraphQL error is
# a 200 with an "errors" list, so it is checked here and only its message is shown.
gql() {
  local vars="${3:-}" answer
  [ -n "$vars" ] || vars='{}'
  # `|| die`: callers run this inside $(...), where bash does not apply `set -e`, so a failed
  # request would otherwise pass for an empty answer (and, say, leave an old key alive).
  answer="$(Q="$2" V="$vars" jq -n '{query: env.Q, variables: (env.V | fromjson)}' |
    curl -fsS -m 20 -b "$1" "$phoenix/graphql" -H 'Content-Type: application/json' \
      --data-binary @-)" || die "a request to Phoenix failed"
  if [ "$(jq '.errors != null' <<<"$answer")" = "true" ]; then
    die "Phoenix refused a request: $(jq -r '.errors[0].message' <<<"$answer")"
  fi
  printf '%s' "$answer"
}

# --- --set-admin-password ------------------------------------------------------------------------
# Moving an install that used PHOENIX_SECRET as the admin's password (the old fallback): Phoenix
# only knows the old one, while compose and this script now use PHOENIX_ADMIN_PASSWORD. Phoenix has
# no setting that changes an existing user's password, so it is changed through its API, as the
# admin themselves (which needs the current password).
if [ "$mode" = "set-admin-password" ]; then
  current="${PHOENIX_CURRENT_ADMIN_PASSWORD:-$(get_env PHOENIX_SECRET)}"
  [ -n "$current" ] || die "the admin's current password is unknown: set PHOENIX_CURRENT_ADMIN_PASSWORD"
  if login "admin@localhost" "$admin_password" "$jar_dir/new" 2>/dev/null; then
    echo "The admin's password already is PHOENIX_ADMIN_PASSWORD; nothing to do."
    exit 0
  fi
  login "admin@localhost" "$current" "$jar_dir/current" 2>/dev/null ||
    die "the admin login failed with the current password (PHOENIX_SECRET unless you set PHOENIX_CURRENT_ADMIN_PASSWORD). After several failed logins Phoenix answers 429 for a while; restarting it clears that."
  gql "$jar_dir/current" \
    'mutation($i: PatchViewerInput!) { patchViewer(input: $i) { user { id } } }' \
    "$(C="$current" N="$admin_password" jq -n '{i: {currentPassword: env.C, newPassword: env.N}}')" >/dev/null
  login "admin@localhost" "$admin_password" "$jar_dir/check" ||
    die "the password was changed, but logging in with PHOENIX_ADMIN_PASSWORD failed"
  echo "The admin's password is now PHOENIX_ADMIN_PASSWORD."
  exit 0
fi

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
  "$(E="$reader_email" N="$reader_name" P="$reader_password" jq -n '{e: env.E, n: env.N, p: env.P}')" >/dev/null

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
