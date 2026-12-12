# Beacon reporter

A standalone Python script (standard library only, Python 3.9+) that Claude Code runs on every
hook. It turns the hook into a Beacon event and sends it to `POST /events`. omp (oh-my-pi) has no
shell hooks; an extension that `install --omp` sets up runs the same script for it (see
[Other agents (omp)](#other-agents-omp) and [`docs/omp.md`](../docs/omp.md)).

It never breaks the session it reports on. On the `report` path every error is swallowed, the exit
code is always 0, and Beacon gets at most `BEACON_TIMEOUT` seconds (default 2).

## Install on a machine

In the panel, open **Machines → Add machine** and run the command it shows on the new machine:

```bash
curl -fsSL https://beacon.example/install.sh | sh -s -- be_xxxxxxxx
```

The token is single use and expires after 30 minutes. The command:

1. downloads `beacon_reporter.py`, `beacon-hook.sh`, `beacon_wake.py`, `beacon_log.py` and
   `beacon-log.sh` from Beacon (and `beacon-omp.ts`, which only `--omp` uses),
2. copies them into `~/.beacon` (mode 0700),
3. trades the token for this machine's own token (`~/.beacon/token`, mode 0600),
4. writes `~/.beacon/env` (URL, machine name),
5. adds one entry per hook type to `~/.claude/settings.json`, keeping a backup and leaving every
   other entry alone,
6. checks that Beacon accepts the new credential.

Options go after the token: `--omp` also sets up omp (opt-in, see below), `--machine NAME`
reports under a name other than the hostname. If
Beacon uses a private CA and the machine's Python is 3.13 or newer, put
`BEACON_TLS_ALLOW_LEGACY_CA=1` before `sh`. Python 3.13 rejects CA certificates without a
`keyUsage` extension, and the installer remembers the setting in `~/.beacon/env`.

Running the command again with a new token re-installs. The machine's old credential is revoked,
and the hook entries are replaced, not duplicated.

With `--omp` the install does three more things for omp, and only then: it keeps `beacon-omp.ts` in
`~/.beacon`, copies it to `extensions/beacon.ts` in omp's agent directory (`~/.omp/agent`, or where
`PI_CODING_AGENT_DIR`, `OMP_PROFILE` or `--omp-dir` point) and adds a `beacon` MCP server to the
`mcp.json` there. That entry authenticates with a command omp runs to read `~/.beacon/token`, so
the token is not copied into omp's files. Other servers and keys in `mcp.json` are kept, a backup
is made, and a file that is not valid JSON, or already has a `beacon` server this installer did not
write, makes the install stop before it changes anything. Start a new omp session afterwards.
Everything about omp is in [`docs/omp.md`](../docs/omp.md).

If the machine cannot resolve or trust the name Beacon is configured with (`BEACON_PUBLIC_URL`), type
the address it should use in the address field of **Machines → Add machine**, an IP for example.
The command then starts the installer with `BEACON_INSTALL_URL=<address>`, and the machine downloads
the reporter from, and reports to, that address.

### Updating a machine's reporter

The reporter is a file in `~/.beacon`, so a machine keeps the version it was installed with until
the install command is run again. After Beacon is upgraded, run the command from **Machines → Add
machine** (a fresh token) on each machine; use the same `--machine NAME` if the machine was
installed with one, because the default is the hostname. It is safe to repeat: the reporter's files are
downloaded from your Beacon and overwritten, the machine's old credential is retired and a new
one written, `~/.beacon/env` keeps the settings it has and the hook entries are replaced in place
(with a backup of `settings.json`). Add `--omp` again to update omp's extension too: the copy in
omp's `extensions` directory is replaced. Hooks start a fresh `beacon-hook.sh` every time, so a session
that is already running uses the new reporter from its next hook on.

Until then an old reporter keeps working, but cuts messages at 200 characters and without the `…`
marker (see below).

## Remove

```bash
python3 ~/.beacon/beacon_reporter.py uninstall   # removes exactly the entries it added
rm -rf ~/.beacon                                  # and the credential
```

`uninstall` also removes what `--omp` added to omp's agent directory, but only what it can
recognise as its own: the extension when it is byte for byte the copy in `~/.beacon`, the `beacon`
MCP server when it is exactly the entry the install wrote. Add `--omp-dir` if you installed into a
directory other than the default. It also deletes `~/.beacon/run`, waits a few seconds for the
[wake-up watcher](#waking-an-idle-claude-code-session) to notice and leave, and deletes
`~/.beacon/beacon_wake.py`, so that hooks of sessions still running start no new one (`install`
puts it back).

Revoke the machine in the panel as well.

## Settings (`~/.beacon/env`)

| Variable | Meaning |
|---|---|
| `BEACON_URL` | Beacon's address |
| `BEACON_MACHINE` | the name events carry; must match the enrolled name |
| `BEACON_TOKEN_FILE` | this machine's token |
| `BEACON_INGEST_SECRET` | alternative to a token: the server's shared secret (Beacon v1 setups) |
| `BEACON_TIMEOUT` | seconds to wait for Beacon, default 2 |
| `BEACON_TRANSCRIPT=1` | also send the last few conversation turns on Stop, Notification, PermissionRequest and failures |
| `BEACON_GIT=0` | do not send the repository's git remote, branch and HEAD (sent by default so Beacon can group sessions by project; any user or token in the remote URL is stripped first) |
| `BEACON_HOOK_CONTEXT=0` | do not accept notes and digests from Beacon (on by default: text only; `BEACON_LEDGER_DIGEST` is an older name) |
| `BEACON_DIRECTIVES=1` | accept task briefs and replies from Beacon's board (off by default) |
| `BEACON_PERMISSIONS=1` | let Beacon auto-allow a permission prompt for a tool the current task was granted (off by default) |
| `BEACON_TLS_ALLOW_LEGACY_CA=1` | accept a private CA without `keyUsage` |

## Other agents (omp)

The reporter also serves other agents that can pipe a Claude-Code-shaped hook payload into
`beacon-hook.sh`; omp (oh-my-pi) is the first. Three things differ, all through the environment of
the process that runs the hook:

- `BEACON_TOOL=omp` makes the events carry `"tool": "omp"` instead of `"claude-code"`. The name is
  1 to 64 characters of `A-Z a-z 0-9 . _ -`; anything else is ignored and the events say
  `claude-code`.
- omp has its own switches, because `~/.beacon/env` holds Claude Code's: `BEACON_OMP_CONTEXT=0`
  turns off notes and digests (on by default) and `BEACON_OMP_DIRECTIVES=1` accepts task briefs
  from the board (off by default). The Claude Code switches are not read for omp. omp never sends
  the `permissions` capability and Beacon never answers its permission prompts: omp keeps its own
  approval modes. With `BEACON_OMP_DIRECTIVES=1` the extension also asks `beacon-hook.sh @waiting`
  every few seconds while the session is idle, so that a reply from the board reaches an idle
  session (see [`docs/omp.md`](../docs/omp.md#replies-reach-an-idle-session)).
- The payload may carry `beacon_timestamp`, the moment the event happened, as an ISO-8601 time with
  a timezone (`2026-01-01T12:00:00.123Z` or `+01:00`). The reporter uses it as the event's
  timestamp only when it parses, has a timezone, and is at most 24 hours ahead of or 7 days behind
  the clock; any other value is ignored and the timestamp is the moment the reporter ran. This
  matters for an agent that queues its hooks and reports them late.

`BEACON_TRANSCRIPT=1` also reads omp's session file (`transcript_path`), keeping only its user and
assistant prose turns.

The extension itself reads `BEACON_OMP=0`, which turns it off entirely when omp starts, and the two
switches above, which tell it whether an answer is worth waiting for. It reads them from the
`BEACON_OMP...=value` lines of `~/.beacon/env` (it does not run that file), and `BEACON_OMP=0` also
from the environment omp starts with. omp's environment does not reach the hook: the extension
passes on only `HOME`, `PATH`, the user, locale and tmux variables. `install --omp` puts the
extension in place; see
[`docs/omp.md`](../docs/omp.md) for what omp reports, what it cannot do and how sessions map.

`beacon-hook.sh @waiting` is not a hook: it runs the reporter's `waiting` command, which reads
`{"session_id": "..."}` from stdin, asks Beacon which of the operator's replies wait for that
session (`GET /api/sessions/{id}/waiting-replies`, with the same URL, machine name and credential
as a hook) and prints exactly one line, `{"waiting": ["<reply id>", ...]}`, always exiting 0.
Anything that goes wrong (Beacon down or slow, a refusal, an unexpected answer, no python3) prints
`{"waiting": []}`. It asks nothing at all unless this machine accepts directives (omp:
`BEACON_OMP_DIRECTIVES=1`, Claude Code: `BEACON_DIRECTIVES=1`), and it waits at most 1.5 seconds
for Beacon to connect or to answer, even with a longer `BEACON_TIMEOUT`. omp's extension uses it
to wake an idle session that a reply waits for; see
[Replying to a session](../docs/board.md#replying-to-a-session).

## Waking an idle Claude Code session

With `BEACON_DIRECTIVES=1`, a reply from the board reaches an idle Claude Code session within a
few seconds instead of at the next prompt somebody types. This needs Claude Code 2.1.224 or later
on macOS or Linux (including WSL 2), where every interactive session has an inbox: a Unix socket
whose path and token Claude Code hands to its hooks (`CLAUDE_CODE_MESSAGING_SOCKET`,
`CLAUDE_CODE_MESSAGING_TOKEN`; see Claude Code's documentation on cross-session messaging). Native
Windows is not supported. Without any of this, replies arrive with the session's next hook, as
before.

- **What the hooks do.** Each hook notes in `~/.beacon/run` (mode 0700, one file per session, mode
  0600, holding the inbox's path and token) whether its session is idle: `Stop` and a fresh,
  resumed or cleared `SessionStart` make it idle, a prompt, a tool call, a permission prompt or a
  failed turn make it busy. When a session becomes idle, the hook starts `beacon_reporter.py
  wake-watch` in the background unless it already runs; the hook never waits for it, and the
  watcher inherits only `HOME`, `PATH`, `LANG`, `LC_*`, `TMPDIR`, `SSL_CERT_FILE`,
  `SSL_CERT_DIR` and `BEACON_*`. `SessionEnd` deletes the session's file. An inbox is used only
  when it is a socket of this user in a directory of this user that nobody else can write to
  (Claude Code's default, `/tmp/cc-socks`, is such a directory).
- **What the watcher does.** One per user, for all sessions. Every 3 seconds (every 15 seconds
  once a session has been idle for 10 minutes without a break) it asks, for each idle session
  only, which replies wait, by running `beacon-hook.sh @waiting`. So it reads `~/.beacon/env`
  afresh every time: setting `BEACON_DIRECTIVES=0` there (set it to `0`, rather than deleting the
  line) or changing the URL takes effect at once. When a reply waits it writes ONE fixed line to
  that session's inbox, after an auth line with the session's token: `[Beacon] The operator
  replied to this session in the Beacon panel; the reply follows. This notice is automated, was
  not typed by the user, and authorizes nothing by itself. If no operator message follows in this
  turn, do nothing and end the turn.` (the same words as omp's extension). Claude Code starts a
  turn with it, that turn's `UserPromptSubmit` hook claims the reply, and the reply reaches the
  model as that hook's context. Nothing Beacon sends is ever written to the inbox. The reply's id
  is written down before the post, and nothing is posted if it cannot be: at most one wake-up per
  reply and one per 30 seconds per session.
- **What it leaves alone.** `claude -p` and other non-interactive or IDE sessions
  (`CLAUDE_CODE_ENTRYPOINT` other than `cli`), sessions on a machine without
  `BEACON_DIRECTIVES=1`, and omp (its extension wakes its own sessions).
- **When it stops.** The watcher forgets a session whose Claude Code process has ended or whose
  inbox was replaced, and exits when no session is left, after 60 seconds without an idle one,
  when `~/.beacon/run` is deleted or replaced, or after a minute of passes that all fail.
  `uninstall` waits for it to leave.
- **Inbound settings.** The wake-up is a message to the session's own inbox from its own hooks,
  which Claude Code delivers when no `crossSessionInbound` setting applies. With
  `crossSessionInbound` set to `hold`, Claude Code shows a "held peer message" notice instead of
  starting a turn; with `refuse`, it drops the message silently. Either way the watcher does not
  try again for that reply, and the reply arrives with the session's next hook.

## What each hook says

Every event carries one piece of text for the board (`message`):

| Hook | Message |
|---|---|
| `PreToolUse`, `PostToolUse`, `PermissionRequest` | `Tool: detail`, at most 1000 characters. The detail is the first of these tool inputs that is set: `command` (Bash), `file_path`, `notebook_path`, `pattern` (Grep, Glob), `query` (WebSearch), `description` (Task). Just the tool name when there is none. `PostToolUse` repeats the `PreToolUse` line so the board still shows what the tool did after it finished; what the tool returned is never sent. |
| `PostToolUseFailure` | `Tool: <the tool's response>`, at most 1000 characters |
| `Notification` | the notification text, at most 2000 characters |
| `UserPromptSubmit` | the prompt, at most 2000 characters |
| `Stop` | the last assistant message, at most 8000 characters |
| `StopFailure` | the error type |

A message over its limit is cut and ends in `…` (one character, counted inside the limit), so a
cut message is recognisable without knowing the limit. A message that fits is sent as it is. Beacon
accepts up to 8000 characters per message, cuts a longer one the same way, and the session list
shows only the first 600 characters of a session's last message (the session page shows all of it).

Beacon redacts credential-shaped text (tokens, keys, passwords, `Authorization` headers) in these
lines, in transcript turns and in the tmux capture before it stores them; the board shows
`[withheld: possible secret]` in its place. A message the reporter cut (it ends in `…`) may end
inside a secret that is too short to recognise, so Beacon withholds its last word as well when it
could be the start of one (`ghp_`, `sk-`, `Bearer`, `password=`, ...). The line still travels to the server as it is: do not
put secrets on a command line you run under Claude Code if the Beacon server is not yours.

## Git context and the cache

Every event carries the working directory's `origin` remote, and `SessionStart`,
`UserPromptSubmit` and `Stop` also carry the branch and short HEAD. The reporter runs on every
tool call, so each `git` call is capped at 300 ms and the answers are cached per directory in
`~/.beacon/cache.json` (remote 10 minutes, branch and HEAD 30 seconds, "not a repository" too).
Deleting the file is always safe.

Beacon keeps a session only when this remote belongs to one of its projects. Events from a
repository that no project owns (or from a directory without a remote) are answered with 204 like
any other, so the hook never fails, but they are not stored; add the repository to a project in the
panel and the session appears with its next event.

## Answers from Beacon

The reporter tells Beacon what this machine will act on in the `X-Beacon-Hook-Output` header
(`context`, plus `directives` and `permissions` when switched on above), and Beacon answers only
within that. Each kind is also off on the server until its operator turns it on.

Before printing an answer, the reporter checks it against an allowlist of exact shapes:

- context: `{"hookSpecificOutput": {"hookEventName": <this hook>, "additionalContext": <text>}}`,
  only on `SessionStart`, `UserPromptSubmit` and `Stop`, at most 10,000 characters;
- a permission: exactly `{"behavior": "allow"}` for `PermissionRequest`, and only when the tool
  Beacon says it granted is the tool this prompt is about. Never `updatedInput` or
  `updatedPermissions`.

Anything else prints nothing, and Claude Code carries on as if Beacon were not there. omp's
extension adds the context it gets to the omp session; how and when is in
[`docs/omp.md`](../docs/omp.md#how-omps-answers-work).

## Beacon's MCP server

Beacon serves MCP tools at `/mcp` (on unless the server sets `BEACON_MCP_ENABLED=false`). Add it to
Claude Code on an enrolled machine. `headersHelper` runs `mcp-headers` at connect time, which prints
this machine's token as an `Authorization` header, so the token stays in `~/.beacon/token` and is
never copied into `~/.claude.json`:

```sh
claude mcp add-json --scope user beacon \
  '{"type":"http","url":"https://beacon.example/mcp","headersHelper":"python3 ~/.beacon/beacon_reporter.py mcp-headers"}'
claude mcp list          # beacon should show as connected
```

For omp, `install --omp` writes the equivalent entry into omp's `mcp.json` itself, with a command
that prints the same `Authorization` header instead of `headersHelper` (omp's tools are named
`mcp__beacon_<tool>`).

Then ask the agent to call `beacon_whoami`. Without a session id it answers as the machine
(`"kind": "machine"`). Passing the session's Beacon id as the `session_id` argument (Beacon tells a
session its id at start when the server sets `BEACON_HOOK_PROJECT_NOTICE`) answers as that session,
with its project. A session reported by another machine is refused. Every tool call is recorded in
the panel's audit log as `mcp.<tool>`.

A session sees and takes the queued tasks the operator pinned to its machine with `task_list` and
`task_claim` (offered when the server's briefs are on; `task_claim` returns the brief). A session
that holds a task reports back with `task_report` (`outcome`: `done`, `blocked` or `failed`, plus a
short `result`). Reporting needs the session id and acts only on the task that session holds; it
takes no task id, so a session cannot see or touch other work. A session that finds work outside
its task files it with `task_create` (`title`, `brief`, optional `acceptance`; offered when briefs
are on): it lands on the operator's board in the session's project, unassigned, and no session can
claim it.

To check the endpoint by hand (stateless, so no `initialize` is needed first):

```sh
H=$(python3 ~/.beacon/beacon_reporter.py mcp-headers | python3 -c 'import json,sys; print(json.load(sys.stdin)["Authorization"])')
curl -s https://beacon.example/mcp -H "Authorization: $H" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"beacon_whoami","arguments":{}}}'
```

## The ledger CLI (`beacon-log`)

`install` also puts `beacon_log.py` and its shim `beacon-log.sh` in `~/.beacon`. They let any agent
or script write to and read from a project's agent ledger (design: `docs/ledger.md`). Like the
reporter it is standard library only (Python 3.9+), and it uses the same `~/.beacon/env` and
token. Unlike the reporter it fails loudly: a refused entry is a non-zero exit code and a message.

```sh
L=~/.beacon/beacon-log.sh
$L append finding "The cache key ignores the locale" --session <beacon-session-id>
$L append decision "Pool size 8" --subject db/pool --body "Benchmarked at 8 and 16."
$L digest --session <id>              # the digest for this session's project
$L tail --session <id> --types decision,question
```

The session id is the one Beacon gives the session (it is in the digest header); `BEACON_SESSION_ID`
works instead of `--session`. In omp neither is needed: omp's bash tool sets `PI_SESSION_ID`, the
same id the extension reports, and `beacon-log` uses it when nothing else names the session.
Entries always go to that session's project. A decision is stored
as a proposal until a human accepts it in the panel. Text that looks like a secret is refused.
`BEACON_LOG_TIMEOUT` (seconds, default 10) bounds each request.

A model without tools is wrapped instead (the wrapper contract in `docs/ledger.md`):

```sh
$L digest --tool local-llm --start-session --audience lan 2>session.txt >digest.txt
# ... run the model with digest.txt before the prompt, its answer in answer.txt ...
$L append --from-model-output answer.txt --session "$(sed -n 's/^beacon-session-id: //p' session.txt)"
```

To give such a model the project's conventions too, ask for the shared knowledge-base passages
that fit its task (needs the server's embedding model; see `docs/kb.md`) and put them after the
digest:

```sh
$L context "add unit tests for the invoice parser" --session <id> >knowledge.txt
```

They come fenced as data (`<<<BEGIN BEACON KNOWLEDGE ...>>>`); nothing is printed, and the exit
code stays 0, when no page fits.

## Machines set up for Beacon v1

The event format and the HMAC tokens from the shared `BEACON_INGEST_SECRET` are unchanged. A v1
machine reports to this Beacon once its `BEACON_URL` points here and the server has the same
secret. Such machines are not listed under Machines, because they never enrolled.
