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
# A fake home for the reporter install, so it never touches your real
# ~/.claude/settings.json or ~/.beacon.
FAKE_HOME=$(mktemp -d)
STREAM=$(mktemp)
STREAM_PID=""
# A checkout the reporter reads its git remote from (a project owns its repo below).
REPO_DIR=$(mktemp -d)
# The KB section adds a fake knowledge base with a second compose file.
COMPOSE_FILES=(-f compose.yaml)
compose() { docker compose -p beacon-smoke --env-file "$ENV_FILE" "${COMPOSE_FILES[@]}" "$@"; }
cleanup() {
  status=$?
  [ -z "$STREAM_PID" ] || kill "$STREAM_PID" 2>/dev/null || true
  [ "$status" -eq 0 ] || compose logs --tail 100 || true
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$ENV_FILE" "$JAR" "$FAKE_HOME" "$STREAM" "$REPO_DIR"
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
  # On here so the hook-answer path can be checked end to end.
  echo "BEACON_HOOK_PROJECT_NOTICE=true"
  # On so the board's brief and grant can be checked against the real image.
  echo "BEACON_DIRECTIVES_ENABLED=true"
  echo "BEACON_PERMISSIONS_ENABLED=true"
  # And the ledger digest in the SessionStart answer.
  echo "BEACON_LEDGER_DIGEST_ENABLED=true"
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
# Deep links into the routed panel serve index.html; React Router does the rest.
for path in sessions machines projects/some-slug; do
  curl -fsS "$URL/$path" | grep -q '<div id="root">'
done
expect_code 404 "$URL/api/nope"

step "the board is closed without a login"
expect_code 401 "$URL/api/sessions"

step "login, then a project owns the repo the machines report from"
expect_code 401 -X POST "$URL/api/auth/login" -H 'Content-Type: application/json' -d '{"password":"wrong"}'
expect_code 204 -c "$JAR" -X POST "$URL/api/auth/login" \
  -H 'Content-Type: application/json' -d "{\"password\":\"$PASSWORD\"}"
# Beacon keeps only the sessions of a project: map the repo before anything reports.
curl -fsS -b "$JAR" -X POST "$URL/api/projects" -H 'Content-Type: application/json' \
  -d '{"slug":"smoke","name":"Smoke"}' | grep -q '"slug":"smoke"'
expect_code 200 -b "$JAR" -X POST "$URL/api/projects/smoke/repos" \
  -H 'Content-Type: application/json' -d '{"remote_url":"github.com/example/smoke"}'
# A checkout of that repo, so the reporter finds the remote the way it does on a real machine.
# (REPO_DIR is made at the top and removed in cleanup.)
git -C "$REPO_DIR" init -q
git -C "$REPO_DIR" remote add origin https://github.com/example/smoke.git

step "a machine wired the v1 way (shared ingest secret) reports at /events; the session is on the board"
printf '{"session_id":"smoke-session","cwd":"%s","message":"needs you"}' "$REPO_DIR" |
  BEACON_URL="$URL" BEACON_INGEST_SECRET="$INGEST_SECRET" BEACON_MACHINE=smoke-host \
  BEACON_TOKEN_FILE=/nonexistent python3 reporter/beacon_reporter.py report --hook-type Notification
curl -fsS -b "$JAR" "$URL/api/sessions" | tee /dev/stderr | grep -q '"status":"waiting"'

step "acknowledge"
# The ack names the event the user saw, as the panel does: the session's
# last_event_received_at from the board.
SEEN=$(curl -fsS -b "$JAR" "$URL/api/sessions/smoke-session" |
  python3 -c "import json,sys; print(json.load(sys.stdin)['last_event_received_at'])")
curl -fsS -b "$JAR" -X POST "$URL/api/sessions/smoke-session/ack" \
  -H 'Content-Type: application/json' -d "{\"seen_event_received_at\":\"$SEEN\"}" |
  grep -q '"alerting":false'

step "enroll a machine with the install command from the panel"
COMMAND=$(curl -fsS -b "$JAR" -X POST "$URL/api/enrollments" |
  python3 -c "import json,sys; print(json.load(sys.stdin)['command'])")
echo "$COMMAND"
# With --omp too, so the image is shown to serve the omp extension; --omp-dir keeps it in the fake
# home whatever OMP_PROFILE or PI_CODING_AGENT_DIR this shell has.
HOME="$FAKE_HOME" sh -c "$COMMAND --machine smoke-machine --omp --omp-dir '$FAKE_HOME/.omp/agent'"
grep -q "beacon-hook.sh Notification" "$FAKE_HOME/.claude/settings.json"
test "$(stat -c %a "$FAKE_HOME/.beacon/token" 2>/dev/null || stat -f %Lp "$FAKE_HOME/.beacon/token")" = 600
test -f "$FAKE_HOME/.beacon/beacon_wake.py" # the image serves the wake-up watcher too
cmp -s reporter/beacon-omp.ts "$FAKE_HOME/.omp/agent/extensions/beacon.ts"
grep -q '"Authorization": "!' "$FAKE_HOME/.omp/agent/mcp.json"
# `if`, not `! grep`: set -e ignores a negated command.
if grep -qF "$(cat "$FAKE_HOME/.beacon/token")" "$FAKE_HOME/.omp/agent/mcp.json"; then
  echo "the machine token is in omp's mcp.json" >&2
  exit 1
fi

step "a hook on the enrolled machine shows up on the board"
printf '{"session_id":"enrolled-session","cwd":"%s","tool_name":"Bash","tool_input":{"command":"make"}}' "$REPO_DIR" |
  HOME="$FAKE_HOME" "$FAKE_HOME/.beacon/beacon-hook.sh" PermissionRequest
curl -fsS -b "$JAR" "$URL/api/sessions/enrolled-session" | grep -q '"machine":"smoke-machine"'
curl -fsS -b "$JAR" "$URL/api/machines" | grep -q '"last_seen_at":"20'

step "a hook answer: 204 without the header, 200 with it, identical on retry"
MACHINE_TOKEN=$(cat "$FAKE_HOME/.beacon/token")
hook_event() {  # hook_event <event_id>
  printf '{"event_id":"%s","machine":"smoke-machine","tool":"claude-code","session_id":"answer-session","hook_event_name":"SessionStart","status":"idle","git_remote":"https://github.com/example/smoke.git","timestamp":"%s"}' \
    "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
post_hook() {  # post_hook <event_id> <output file> [extra curl args...]
  local id=$1 out=$2; shift 2
  curl -s -o "$out" -w '%{http_code}' -X POST "$URL/events" \
    -H "Authorization: Bearer $MACHINE_TOKEN" -H 'Content-Type: application/json' \
    "$@" -d "$(hook_event "$id")"
}
ANSWER1=$(mktemp); ANSWER2=$(mktemp)
[ "$(post_hook no-header-1 /dev/null)" = 204 ]
[ "$(post_hook with-header-1 "$ANSWER1" -H 'X-Beacon-Hook-Output: context')" = 200 ]
grep -q '"additionalContext":.*This session is' "$ANSWER1"
[ "$(post_hook with-header-1 "$ANSWER2" -H 'X-Beacon-Hook-Output: context')" = 200 ]
cmp "$ANSWER1" "$ANSWER2"
rm -f "$ANSWER1" "$ANSWER2"

step "the installed reporter prints Beacon's answer, and only on hooks that take one"
OUT=$(printf '{"session_id":"printed-session","cwd":"%s"}' "$REPO_DIR" |
  HOME="$FAKE_HOME" "$FAKE_HOME/.beacon/beacon-hook.sh" SessionStart)
echo "$OUT"
[ "$(printf '%s\n' "$OUT" | wc -l | tr -d ' ')" = 1 ]
printf '%s' "$OUT" | python3 -c "import json,sys; o=json.load(sys.stdin)['hookSpecificOutput']; assert o['hookEventName']=='SessionStart' and 'printed-session' in o['additionalContext']"
OUT=$(printf '{"session_id":"printed-session","cwd":"%s","tool_name":"Bash","tool_input":{}}' "$REPO_DIR" |
  HOME="$FAKE_HOME" "$FAKE_HOME/.beacon/beacon-hook.sh" PreToolUse)
[ -z "$OUT" ]

step "MCP: the enrolled machine's token reaches /mcp, as itself and as its session"
mcp() {  # mcp <json-rpc body> [extra curl args...]
  local body=$1; shift
  curl -fsS -X POST "$URL/mcp" -H "Authorization: Bearer $MACHINE_TOKEN" \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    "$@" -d "$body"
}
mcp '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' |
  grep -q '"name":"beacon"'
mcp '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | grep -q '"beacon_whoami"'
WHOAMI='{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"beacon_whoami","arguments":{}}}'
mcp "$WHOAMI" | tee /dev/stderr | grep -q '"kind":"machine"'
mcp "$WHOAMI" -H 'X-Beacon-Session: enrolled-session' | grep -q '"kind":"session"'
expect_code 401 -X POST "$URL/mcp" -H 'Content-Type: application/json' -d "$WHOAMI"
expect_code 403 -X POST "$URL/mcp" -H "Authorization: Bearer $MACHINE_TOKEN" \
  -H 'Origin: https://evil.example' -H 'Content-Type: application/json' -d "$WHOAMI"
curl -fsS -b "$JAR" "$URL/api/audit" | grep -q '"action":"mcp.beacon_whoami"'

step "the worker runs jobs and the app sees its heartbeat"
compose ps --format '{{.Service}} {{.Health}}' | tee /dev/stderr | grep -q '^worker healthy$'
seen=""
for _ in $(seq 1 30); do
  seen=$(curl -fsS "$URL/api/health" | python3 -c "import json,sys; print(json.load(sys.stdin)['worker_seen_at'] or '')")
  [ -n "$seen" ] && break
  sleep 1
done
[ -n "$seen" ] || { echo "worker_seen_at never set" >&2; exit 1; }
JOB=$(compose exec -T worker beacon-worker enqueue noop)
db_query() { compose exec -T db psql -U beacon -d beacon -tAc "$1"; }
done_job=""
for _ in $(seq 1 10); do
  done_job=$(db_query "SELECT finished_at IS NOT NULL FROM jobs WHERE id = $JOB")
  [ "$done_job" = t ] && break
  sleep 0.5
done
[ "$done_job" = t ] || { echo "job $JOB not finished" >&2; exit 1; }

step "live updates cross processes: worker and ingest reach an open panel stream"
curl -sN -b "$JAR" "$URL/api/stream" > "$STREAM" &
STREAM_PID=$!
wait_for_stream() {  # wait_for_stream <grep pattern>
  for _ in $(seq 1 20); do
    grep -q "$1" "$STREAM" && return 0
    sleep 0.5
  done
  echo "never saw '$1' on /api/stream:" >&2; cat "$STREAM" >&2; exit 1
}
wait_for_stream '^event: hello'
compose exec -T worker beacon-worker enqueue ping >/dev/null
wait_for_stream '^event: ping'
printf '{"session_id":"live-session","cwd":"%s"}' "$REPO_DIR" |
  BEACON_URL="$URL" BEACON_INGEST_SECRET="$INGEST_SECRET" BEACON_MACHINE=smoke-host \
  BEACON_TOKEN_FILE=/nonexistent python3 reporter/beacon_reporter.py report --hook-type UserPromptSubmit
wait_for_stream '"session_id":"live-session"'
step "projects: only sessions of a project are kept; other repos are offered, not stored"
post_repo_event() {  # an event carrying the project's git remote, from the enrolled machine
  printf '{"event_id":"%s","machine":"smoke-machine","tool":"claude-code","session_id":"project-session","hook_event_name":"SessionStart","status":"idle","git_remote":"https://github.com/example/smoke.git","timestamp":"%s"}' \
    "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
post_stray_event() {  # an event from a repo no project owns
  printf '{"event_id":"%s","machine":"smoke-machine","tool":"claude-code","session_id":"stray-session","hook_event_name":"SessionStart","status":"idle","git_remote":"https://github.com/example/stray.git","timestamp":"%s"}' \
    "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
expect_code 404 -b "$JAR" "$URL/api/sessions?project=nosuch"
curl -fsS -o /dev/null -X POST "$URL/events" -H "Authorization: Bearer $MACHINE_TOKEN" \
  -H 'Content-Type: application/json' -d "$(post_repo_event repo-event-1)"
curl -fsS -b "$JAR" "$URL/api/sessions?project=smoke" | grep -q '"session_id":"project-session"'
# The reporter is answered as always (204), but nothing of the session is stored.
expect_code 204 -X POST "$URL/events" -H "Authorization: Bearer $MACHINE_TOKEN" \
  -H 'Content-Type: application/json' -d "$(post_stray_event stray-event-1)"
expect_code 404 -b "$JAR" "$URL/api/sessions/stray-session"
# `if`, not `! grep`: set -e ignores a negated command.
if curl -fsS -b "$JAR" "$URL/api/sessions?include_unlinked=true" | grep -q 'stray-session'; then
  echo "a session of no project was stored" >&2
  exit 1
fi
curl -fsS -b "$JAR" "$URL/api/repos/unassigned" | grep -q '"git_remote":"github.com/example/stray"'
if curl -fsS -b "$JAR" "$URL/api/repos/unassigned" | grep -q 'github.com/example/smoke'; then
  echo "a repo of a project is offered as unassigned" >&2
  exit 1
fi
curl -fsS -b "$JAR" "$URL/api/audit" | grep -q '"action":"project.repo_add"'
# The linked session reached the open stream as a session frame with a project.
wait_for_stream '"session_id":"project-session".*"project_id":"[0-9a-f]'
if grep -q 'stray-session' "$STREAM"; then echo "a session of no project reached the stream" >&2; exit 1; fi
kill "$STREAM_PID"; STREAM_PID=""

step "the task board: closed without a login, migration applied"
expect_code 401 "$URL/api/tasks"
[ "$(db_query "SELECT to_regclass('tasks') IS NOT NULL")" = t ]

step "the task board: create, assign, brief on Stop, grant on PermissionRequest, report"
board_event() {  # board_event <event_id> <hook> [extra json fields]
  printf '{"event_id":"%s","machine":"smoke-machine","tool":"claude-code","session_id":"answer-session","hook_event_name":"%s","status":"idle","timestamp":"%s"%s}' \
    "$1" "$2" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${3:-}"
}
post_board() {  # post_board <event_id> <hook> <capabilities> <output file> [extra json fields]
  curl -s -o "$4" -w '%{http_code}' -X POST "$URL/events" \
    -H "Authorization: Bearer $MACHINE_TOKEN" -H 'Content-Type: application/json' \
    -H "X-Beacon-Hook-Output: $3" -d "$(board_event "$1" "$2" "${5:-}")"
}
TASK=$(curl -fsS -b "$JAR" -X POST "$URL/api/tasks" -H 'Content-Type: application/json' \
  -d '{"title":"Smoke task","brief":"Say hello.","permitted_tools":["Bash"]}' |
  python3 -c "import json,sys; print(json.load(sys.stdin)['task_id'])")
curl -fsS -b "$JAR" -X POST "$URL/api/tasks/$TASK/assign" -H 'Content-Type: application/json' \
  -d '{"session_id":"answer-session"}' | grep -q '"status":"assigned"'
BRIEF=$(mktemp)
[ "$(post_board board-stop-1 Stop context,directives "$BRIEF")" = 200 ]
grep -q 'BEACON-BRIEF-' "$BRIEF"
grep -q 'Say hello.' "$BRIEF"
curl -fsS -b "$JAR" "$URL/api/tasks/$TASK" | grep -q '"status":"in_progress"'
[ "$(post_board board-perm-1 PermissionRequest permissions "$BRIEF" ',"tool_name":"Bash"')" = 200 ]
grep -q '"granted_tool":"Bash"' "$BRIEF"
[ "$(post_board board-perm-2 PermissionRequest permissions /dev/null ',"tool_name":"Edit"')" = 204 ]
rm -f "$BRIEF"
REPORT='{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"task_report","arguments":{"outcome":"done","result":"hello"}}}'
mcp "$REPORT" -H 'X-Beacon-Session: answer-session' | tee /dev/stderr | grep -q '"status":"review"'
curl -fsS -b "$JAR" "$URL/api/tasks/$TASK" | grep -q '"status":"review"'
curl -fsS -b "$JAR" "$URL/api/audit" | grep -q '"action":"task.report"'

step "the ledger: migration applied, the project has its partitions"
expect_code 401 "$URL/api/ledger/review"
# The database is at the image's one migration head (read from Alembic itself,
# so a new migration does not need this script edited).
HEAD=$(compose exec -T app alembic heads | awk '{print $1}')
[ -n "$HEAD" ] && [ "$(printf '%s\n' "$HEAD" | wc -l)" -eq 1 ]
[ "$(db_query "SELECT version_num FROM alembic_version")" = "$HEAD" ]
[ "$(db_query "SELECT count(*) FROM pg_inherits WHERE inhparent = 'ledger'::regclass")" = 1 ]

step "the ledger: the installed beacon-log appends as its session, to its session's project"
LOG="$FAKE_HOME/.beacon/beacon-log.sh"
test -x "$LOG"
beacon_log() { HOME="$FAKE_HOME" BEACON_SESSION_ID=project-session "$LOG" "$@"; }
beacon_log append finding "The smoke cache ignores the locale" | grep -q '^#1 '
DECISION=$(beacon_log append decision "Pool size 8" --subject db/pool | awk '{print $2}')
# A secret is refused before it is stored, and the CLI says so.
! beacon_log append finding "token ghp_$(printf 'a1%.0s' $(seq 1 20))" 2>/dev/null
[ "$(db_query "SELECT count(*) FROM ledger WHERE summary LIKE '%ghp_%'")" = 0 ]
# Same id twice: stored once (201, then 200). A session without its header: 401.
ENTRY_ID=01JZZZZZZZZZZZZZZZZZZZZZZZ
ledger_post() {  # ledger_post [extra curl args...]
  curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/api/ledger/entries" \
    -H "Authorization: Bearer $MACHINE_TOKEN" -H 'Content-Type: application/json' "$@" \
    -d "{\"id\":\"$ENTRY_ID\",\"type\":\"question\",\"summary\":\"Who owns the cron job?\"}"
}
[ "$(ledger_post -H 'X-Beacon-Session: project-session')" = 201 ]
[ "$(ledger_post -H 'X-Beacon-Session: project-session')" = 200 ]
[ "$(ledger_post)" = 401 ]
[ "$(db_query "SELECT count(*) FROM ledger")" = 3 ]
# Append-only is the database's rule, not just the API's.
! db_query "UPDATE ledger SET summary = 'edited'" 2>/dev/null

step "the ledger: digests, fenced, by CLI and in the SessionStart hook answer"
DIGEST=$(beacon_log digest --no-advance)
echo "$DIGEST"
printf '%s' "$DIGEST" | grep -q '^Beacon ledger · project smoke'
printf '%s' "$DIGEST" | grep -q '^<<<BEGIN BEACON LEDGER DATA'
printf '%s' "$DIGEST" | grep -q 'db/pool: Pool size 8'
HOOK=$(mktemp)
curl -fsS -o "$HOOK" -X POST "$URL/events" -H "Authorization: Bearer $MACHINE_TOKEN" \
  -H 'Content-Type: application/json' -H 'X-Beacon-Hook-Output: context' \
  -d "$(post_repo_event ledger-start-1)"
grep -q 'BEGIN BEACON LEDGER DATA' "$HOOK"
grep -q 'Who owns the cron job?' "$HOOK"
rm -f "$HOOK"

step "the ledger: a human accepts the proposal; quarantine hides a session"
curl -fsS -b "$JAR" "$URL/api/ledger/review" | grep -q "\"id\":\"$DECISION\""
curl -fsS -b "$JAR" -X POST "$URL/api/projects/smoke/ledger/entries/$DECISION/accept" \
  -H 'Content-Type: application/json' -d '{"reason":"benchmarked"}' | grep -q '"status":"accepted"'
expect_code 401 -X POST "$URL/api/projects/smoke/ledger/entries/$DECISION/accept" \
  -H "Authorization: Bearer $MACHINE_TOKEN" -H 'X-Beacon-Session: project-session' \
  -H 'Content-Type: application/json' -d '{}'
[ "$(curl -fsS -b "$JAR" "$URL/api/ledger/review")" = '[]' ]
curl -fsS -b "$JAR" "$URL/api/audit" | grep -q '"action":"ledger.accept"'
QUARANTINE=$(curl -fsS -b "$JAR" -X POST "$URL/api/ledger/quarantine" \
  -H 'Content-Type: application/json' \
  -d '{"project":"smoke","source_kind":"session","source_id":"project-session","reason":"smoke"}' |
  python3 -c "import json,sys; print(json.load(sys.stdin)['quarantine_id'])")
! curl -fsS -b "$JAR" "$URL/api/projects/smoke/ledger/digest" | grep -q 'smoke cache'
curl -fsS -b "$JAR" -X DELETE "$URL/api/ledger/quarantine/$QUARANTINE" | grep -q '"lifted_at":"20'
curl -fsS -b "$JAR" "$URL/api/projects/smoke/ledger/digest" | grep -q 'smoke cache'

step "the ledger: partition maintenance runs in the worker with a chosen clock"
compose exec -T worker beacon-worker run-once ledger.partitions --now 2030-01-01
[ "$(db_query "SELECT to_regclass('ephemeral_d_20300108') IS NOT NULL")" = t ]
curl -fsS -b "$JAR" "$URL/api/ledger/health" | grep -q '"default_partition_rows":0'

step "the KB link: off by default, and then no KB route does anything"
curl -fsS -b "$JAR" "$URL/api/kb/status" | grep -q '"enabled":false'
expect_code 409 -b "$JAR" -X PATCH "$URL/api/projects/smoke" \
  -H 'Content-Type: application/json' -d '{"kb_path":"projects/smoke"}'
! mcp '{"jsonrpc":"2.0","id":5,"method":"tools/list"}' | grep -q '"kb_search"'
[ "$(db_query "SELECT count(*) FROM jobs WHERE kind LIKE 'kb.%'")" = 0 ]

step "the KB link: restart against a fake KB (never a real one)"
SEARCH_TOKEN=smoke-search-$(openssl rand -hex 8)
{
  echo "BEACON_KB_URL=http://fakekb:3000/.fs"
  echo "BEACON_KB_WRITE_URL=http://fakekb:3000/.fs"
  echo "BEACON_KB_SEARCH_URL=http://fakekb:3000"
  echo "BEACON_KB_SEARCH_TOKEN=$SEARCH_TOKEN"
  echo "BEACON_KB_POINTERS_ENABLED=true"
} >> "$ENV_FILE"
COMPOSE_FILES=(-f compose.yaml -f docker/smoke-kb.compose.yaml)
compose up -d --wait
fake_page() {  # fake_page <path>: a page as the fake KB holds it
  compose exec -T app python -c \
    "import sys, urllib.request; print(urllib.request.urlopen('http://fakekb:3000/.fs/' + sys.argv[1] + '.md').read().decode())" "$1"
}
curl -fsS -b "$JAR" "$URL/api/kb/status" | tee /dev/stderr |
  grep -q '"enabled":true,"writes_enabled":true,"search_enabled":true,"adapter":"silverbullet"'

step "the KB link: check and link a path, poll, write the digest"
curl -fsS -b "$JAR" "$URL/api/kb/validate?path=projects/smoke" | grep -q '"exists":true'
curl -fsS -b "$JAR" "$URL/api/kb/validate?path=projects/nowhere" | grep -q '"exists":false'
curl -fsS -b "$JAR" -X PATCH "$URL/api/projects/smoke" -H 'Content-Type: application/json' \
  -d '{"kb_path":"projects/smoke"}' | grep -q '"kb_path":"projects/smoke"'
compose exec -T worker beacon-worker run-once kb.poll
compose exec -T worker beacon-worker run-once kb.write
KB_CARD=$(curl -fsS -b "$JAR" "$URL/api/projects/smoke/kb")
echo "$KB_CARD"
printf '%s' "$KB_CARD" | grep -q '"title":"ADR-001: Use Postgres"'
printf '%s' "$KB_CARD" | grep -q '"path":"projects/smoke/80-Agents/digest","kind":"digest"'
PAGE=$(mktemp)
fake_page projects/smoke/80-Agents/digest | tee /dev/stderr > "$PAGE"
grep -q "^generated-by: beacon" "$PAGE"
grep -q "db/pool: Pool size 8" "$PAGE"
rm -f "$PAGE"
curl -fsS -b "$JAR" "$URL/api/audit" | grep -q '"action":"kb.write"'

step "the KB link: accepting a decision creates its ADR page"
ADR_DECISION=$(beacon_log append decision "Cache for 5 minutes" --subject cache/ttl | awk '{print $2}')
curl -fsS -b "$JAR" -X POST "$URL/api/projects/smoke/ledger/entries/$ADR_DECISION/accept" \
  -H 'Content-Type: application/json' -d '{}' | grep -q '"status":"accepted"'
created=""
for _ in $(seq 1 30); do
  created=$(curl -fsS -b "$JAR" "$URL/api/projects/smoke/kb" |
    python3 -c "import json,sys; r=[a for a in json.load(sys.stdin)['adr_requests'] if a['subject']=='cache/ttl']; print(r[0]['kb_ref'] if r and r[0]['state']=='created' else '')")
  [ -n "$created" ] && break
  sleep 1
done
[ "$created" = projects/smoke/30-Decisions/ADR-002-cache-for-5-minutes ] ||
  { echo "ADR page not created (got '$created')" >&2; exit 1; }
fake_page "$created" | grep -q 'Cache for 5 minutes'

step "the KB link: pointers in SessionStart, kb_search over MCP"
HOOK=$(mktemp)
curl -fsS -o "$HOOK" -X POST "$URL/events" -H "Authorization: Bearer $MACHINE_TOKEN" \
  -H 'Content-Type: application/json' -H 'X-Beacon-Hook-Output: context' \
  -d "$(post_repo_event kb-start-1)"
grep -q 'Project knowledge' "$HOOK"
grep -q 'ADR-001: Use Postgres' "$HOOK"
rm -f "$HOOK"
mcp '{"jsonrpc":"2.0","id":6,"method":"tools/list"}' | grep -q '"kb_search"'
SEARCH='{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"kb_search","arguments":{"query":"database","limit":2}}}'
mcp "$SEARCH" -H 'X-Beacon-Session: project-session' | tee /dev/stderr |
  grep -q '"path":"projects/smoke/30-Decisions/ADR-001-use-postgres"'

step "the AI chat: off by default, and then the rest of Beacon is unaffected"
curl -fsS -b "$JAR" "$URL/api/ai/status" | grep -q '"configured":false'
CHAT=$(curl -fsS -b "$JAR" -X POST "$URL/api/chat/conversations" -H 'Content-Type: application/json' -d '{}' |
  python3 -c "import json,sys; print(json.load(sys.stdin)['conversation_id'])")
curl -fsS -N -b "$JAR" -X POST "$URL/api/chat/conversations/$CHAT/messages" \
  -H 'Content-Type: application/json' -d '{"content":"hello"}' | grep -q '"state":"unconfigured"'
curl -fsS -b "$JAR" "$URL/api/chat/conversations/$CHAT" | grep -q '"messages":\[\]'

step "the AI chat: restart against the fake model server (never a real model)"
{
  echo "BEACON_AI_BASE_URL=http://fakeai:9999/v1"
  echo "BEACON_AI_API_KEY=smoke-ai-key-$(openssl rand -hex 4)"
  echo "BEACON_AI_MODEL=test-orchestrator"
  echo "BEACON_AI_MODELS=test-orchestrator,test-strong"
  echo "BEACON_AI_FAST_MODEL=test-fast"
  echo "BEACON_AI_EMBED_MODEL=test-embed"
} >> "$ENV_FILE"
COMPOSE_FILES+=(-f docker/smoke-ai.compose.yaml)
compose up -d --wait
STATUS=$(curl -fsS -b "$JAR" "$URL/api/ai/status")
echo "$STATUS"
printf '%s' "$STATUS" | grep -q '"configured":true'
printf '%s' "$STATUS" | grep -q '"reachable":true'
if printf '%s' "$STATUS" | grep -q 'smoke-ai-key'; then echo "the API key leaked" >&2; exit 1; fi

step "the AI chat: a turn streams, with its tool call, and is stored"
CHAT=$(curl -fsS -b "$JAR" -X POST "$URL/api/chat/conversations" -H 'Content-Type: application/json' -d '{}' |
  python3 -c "import json,sys; print(json.load(sys.stdin)['conversation_id'])")
say() {  # say <text>: one chat turn's event stream. Retried on 409: after an
  # Approve click the model's own follow-up turn may still be running.
  local out
  for _ in $(seq 1 30); do
    out=$(curl -sS -N -b "$JAR" -w '\n%{http_code}' -X POST \
      "$URL/api/chat/conversations/$CHAT/messages" \
      -H 'Content-Type: application/json' -d "{\"content\":\"$1\"}")
    if [ "${out##*$'\n'}" != 409 ]; then printf '%s\n' "${out%$'\n'*}"; return 0; fi
    sleep 1
  done
  echo "the conversation stayed busy" >&2; exit 1
}
TURN=$(say "what is going on?")
for want in '^event: tool_call' '"name":"list_sessions"' '^event: delta' '^event: done'; do
  printf '%s\n' "$TURN" | grep -c "$want" >/dev/null
done
curl -fsS -b "$JAR" "$URL/api/chat/conversations/$CHAT" | grep -q '"model":"test-orchestrator"'

step "the AI chat: the hard floor holds in the API"
expect_code 422 -b "$JAR" -X PUT "$URL/api/settings/action-policies/start_session" \
  -H 'Content-Type: application/json' -d '{"policy":"auto"}'
expect_code 200 -b "$JAR" -X PUT "$URL/api/settings/action-policies/stop_session" \
  -H 'Content-Type: application/json' -d '{"policy":"deny"}'

step "the AI chat: a proposal waits for a click; approve runs it once"
# Into a variable first: `grep -q` stops reading at the first match, and
# with pipefail the writer's SIGPIPE would fail the script.
TURN=$(say "create a task: smoke chat task and give it to a free session")
printf '%s\n' "$TURN" | grep -c '"action":"create_task"' >/dev/null
PROPOSAL=$(curl -fsS -b "$JAR" "$URL/api/proposals?status=pending" |
  python3 -c "import json,sys; print([p for p in json.load(sys.stdin) if p['action'] == 'create_task'][0]['proposal_id'])")
curl -fsS -b "$JAR" -X POST "$URL/api/proposals/$PROPOSAL/approve" | grep -q '"status":"executed"'
expect_code 409 -b "$JAR" -X POST "$URL/api/proposals/$PROPOSAL/approve"
curl -fsS -b "$JAR" "$URL/api/tasks" | grep -q '"title":"smoke chat task"'
curl -fsS -b "$JAR" "$URL/api/audit?limit=50" | grep -q '"action":"proposal.executed"'

step "the AI chat: a denied action is refused and never runs"
say "stop smoke-session" >/dev/null
# The answer streams in token-sized deltas; the stored message is whole.
curl -fsS -b "$JAR" "$URL/api/chat/conversations/$CHAT" | grep -c 'not allowed' >/dev/null
curl -fsS -b "$JAR" "$URL/api/proposals?status=denied" | grep -q '"action":"stop_session"'

step "the AI chat: the alert one-liner from the command line"
compose exec -T app python -m beacon.ai.alerts smoke-session | grep -q '^working: '

step "the AI chat: history is queued, embedded and searchable"
compose exec -T worker python - <<'PY'
import asyncio

from beacon.ai.client import AiClient
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.retrieval import embed_job, enqueue, search


async def main() -> None:
    settings = Settings()
    engine = create_engine(settings.database_url)
    ai = AiClient(settings)
    try:
        async with create_session_factory(engine)() as db:
            # The worker's own periodic jobs also scan and embed, so how much THIS call queued
            # or embedded depends on who got there first. What must hold either way: nothing
            # waits for a vector, and the history is found by a hybrid search.
            await enqueue.scan(db, settings)
            await embed_job.drain(db, ai, settings, max_batches=50)
            await db.commit()
            found = await search.search(db, ai, settings, "smoke chat task")
            backlog = await embed_job.backlog(db)
        print(f"backlog {backlog}, mode {found.mode}, hits {len(found.hits)}")
        assert backlog == 0 and found.mode == "hybrid"
        assert any("smoke chat task" in hit.content for hit in found.hits)
    finally:
        await ai.close()
        await engine.dispose()


asyncio.run(main())
PY
curl -fsS -b "$JAR" "$URL/api/ai/status" | grep -q '"embed_backlog":0'

step "the AI chat: the model host goes down; the chat says offline, the board keeps working"
compose stop fakeai
sleep 16  # the reachability answer is cached for 15 s
curl -fsS -b "$JAR" "$URL/api/ai/status" | grep -q '"reachable":false'
TURN=$(say "what is going on?")
printf '%s\n' "$TURN" | grep -c '"state":"offline"' >/dev/null
curl -fsS -b "$JAR" "$URL/api/sessions" | grep -q '"session_id":"smoke-session"'
compose start fakeai

step "the machine agent: off by default, the socket refuses before the upgrade"
WS_UPGRADE=(-H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13'
  -H 'Sec-WebSocket-Key: c21va2UtdGVzdC1rZXkxMg==')
expect_code 401 "${WS_UPGRADE[@]}" "$URL/api/agent/ws"
expect_code 403 "${WS_UPGRADE[@]}" -H "Authorization: Bearer $MACHINE_TOKEN" "$URL/api/agent/ws"
curl -fsS -b "$JAR" "$URL/api/machines" | grep -q '"agent":{"enabled":false,"available":false'

step "the automated acceptance items (scripts/acceptance.sh) pass against this stack"
BEACON_URL="$URL" BEACON_PASSWORD="$PASSWORD" scripts/acceptance.sh

step "a backup restores into a throwaway database (docker/backup.sh, docker/restore-test.sh)"
BACKUPS=$(mktemp -d)
# The scripts run plain `docker compose`: these variables point it at this smoke project.
export COMPOSE_PROJECT_NAME=beacon-smoke COMPOSE_ENV_FILES="$ENV_FILE"
BEACON_BACKUP_DIR="$BACKUPS" docker/backup.sh
BEACON_BACKUP_DIR="$BACKUPS" docker/restore-test.sh
rm -rf "$BACKUPS"
unset COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES

step "a stopped worker does not make the app unhealthy"
compose stop worker
expect_code 200 "$URL/api/health"
compose start worker

step "the enrollment token was single use"
TOKEN=${COMMAND##* }
expect_code 401 -X POST "$URL/enroll" -H 'Content-Type: application/json' \
  -d "{\"token\":\"$TOKEN\",\"machine\":\"again\"}"

echo; echo "smoke test passed"
