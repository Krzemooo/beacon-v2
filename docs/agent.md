# Machine agent: design, protocol and safety notes

`beacon-agent` is a small program that runs on a machine you have connected to Beacon. It opens one
outbound WebSocket to Beacon and, when Beacon asks, lists, starts, feeds and stops Claude Code
sessions on that machine. Beacon never opens a connection to a machine and holds no shell credential
for any host: it can only send one of four typed actions down a socket the machine opened itself,
and the agent checks each one again against its own configuration before it does anything.

Code: `agent/` (the agent: its own Python project, see [`agent/README.md`](../agent/README.md)),
`backend/src/beacon/agents/` (gateway, presence, dispatch, listener, protocol, CLI),
`backend/src/beacon/domain/agents.py` (the closed vocabulary), `api/agents.py`, migration `0016`.
The shared protocol fixtures are in `agent/protocol/`.

## Off unless switched on twice (fail closed)

| Switch | Default | Effect |
|---|---|---|
| `BEACON_AGENT_ENABLED` (server) | `false` | Off: `/api/agent/ws` refuses every agent and nothing can be dispatched, whatever a machine's own switch says. |
| A machine's agent switch | off | Off: that machine's agent is refused (HTTP 403) and nothing is dispatched to it. A newly enrolled machine only reports. |
| The agent's `allowed_roots` | none | None configured: every `start_session` is refused on the machine itself. |
| The agent's `allowed_tools` | none | A tool rule Beacon sends must be on this list, exactly; none listed: every start that asks for one is refused. |

The per-machine switch is `PATCH /api/machines/{machine_id}/agent` with `{"enabled": true}`, for
the logged-in panel user only (a machine token cannot call it), audited as `machine.agent_enable` /
`machine.agent_disable`. A revoked machine cannot be enabled. The panel does not have a control for
it yet; from a shell, log in and call it with the panel's cookie:

```bash
curl -c jar -H 'Content-Type: application/json' -d '{"password":"<panel password>"}' \
  https://beacon.example/api/auth/login
curl -b jar https://beacon.example/api/machines          # find the machine_id
curl -b jar -X PATCH -H 'Content-Type: application/json' -d '{"enabled":true}' \
  https://beacon.example/api/machines/<machine_id>/agent
```

`GET /api/machines` shows each machine's `agent`: the switch, whether this Beacon accepts agents
at all (`available`), and presence (`not_installed`, `connected`, `offline`) with the agent's version,
platform, capabilities and number of running sessions.

Disabling a machine's agent, revoking the machine, or enrolling a new machine under its name closes
its socket as soon as the change commits (`NOTIFY beacon_agent_dispatch`), and every action still
waiting for it ends `expired` (audited). Every heartbeat checks the machine again, in case that
notice was missed.

## Who can send an action

In this release: an operator with a shell in the Beacon container, and the chat's session actions
once the operator approves them.

```bash
docker compose exec app beacon-agent-dispatch <machine> list_sessions
docker compose exec app beacon-agent-dispatch <machine> start_session \
  '{"mode": "headless", "cwd": "/home/<user>/src/app", "prompt": "Run the tests"}'
```

It is audited as `human` / `cli`, prints the action's row once it is final (or after `--wait`
seconds, 30 by default) and exits 0 when the action succeeded, 1 when it did not, 2 when Beacon
refused to send it. `GET /api/machines/{machine_id}/agent/actions` lists a machine's latest actions.

### From the chat

The chat's `start_session`, `send_to_session` and `stop_session` proposals go through the chat's
policy like every other action; `start_session` and `send_to_session` (and `answer_permission`) can
never be `auto` (the hard floor in `domain/actions.py`). Once approved, the handler in
`ai/handlers.py` queues one action for the machine's agent through the same dispatch the command
uses, audited as the approving person (or `policy` for an `auto` stop), with the proposal's id:

| Chat action | Agent action | Parameters Beacon fills in |
|---|---|---|
| `send_to_session` | `send_input` | the session id and text; the machine is the session's own |
| `stop_session` | `stop_session` | the session id; `grace_s` 10 |
| `start_session` | `start_session` | `cwd`: the folder of the project's most recent session on that machine that reported one (never a path the model chose); `mode`: `interactive` when the agent can (tmux), else `headless`, which needs a prompt |

So `start_session` needs a project, and a session of that project must have run on that machine
once. The proposal stays `approved` (the card says "approved, running") until the agent answers:
then it becomes `executed` with the agent's result, or `failed` with its refusal or error, or
`failed` when the action expired undelivered or without an answer. Either way a notice goes to the
conversation; the agent's words in it are fenced as data. The stranded-proposal sweep leaves a
proposal alone while its action is open. With `BEACON_AGENT_ENABLED` off, or no agent connected
for the machine, the proposal fails with "no machine agent connected" and nothing is queued.

## The actions

| Kind | Parameters | What the agent does |
|---|---|---|
| `list_sessions` | none | Lists the 100 most recent sessions it started, running or ended. |
| `start_session` | `mode` (`headless` or `interactive`), `cwd` (absolute), `prompt` (required for headless), `permission_mode` (`default`, `acceptEdits` or `plan`), `allowed_tools` (up to 50 permission rules), `model`, `name` | Headless: `claude -p --session-id <new uuid> --output-format stream-json --verbose --permission-mode <mode> [--permission-prompts none] [--model] [--allowedTools ...]`, the prompt on stdin, output to a file, in its own process group. Interactive (macOS, Linux; tmux 3 or newer): the same claude without `-p` in a detached `tmux` session `beacon-<first 8 of the id>`, then the prompt is pasted in. |
| `send_input` | `session_id`, `text`, `submit` (default true) | Headless: resumes the finished session with `text` as its next turn (`busy` while a run is going). Interactive: pastes `text` with bracketed paste and presses Enter if `submit`; refused with `busy` while Claude Code shows a dialog (its Enter would answer it), and with `not_found` once the session has ended or when the tmux session is not the one the agent started. Typing into a session can do anything typing at that terminal can do. |
| `stop_session` | `session_id`, `grace_s` (0-30, default 10) | Headless: SIGINT to the run's group, SIGTERM after `grace_s`, SIGKILL 5 s later (Windows: Ctrl-Break, then terminate). Interactive: Escape, `/exit` and Enter, then `kill-session` after `grace_s`. |

Prompts and typed text are at most 10,000 characters and may not hold control characters other
than tab, newline and carriage return. A tool rule or model may not start with `-`. Beacon refuses
such parameters at dispatch (422) and the agent refuses them again. `bypassPermissions` (or any
mode other than the three above) is refused on both sides.

The session id is chosen by the agent and passed to claude, so the hook events the reporter sends
carry it: `GET /api/sessions` marks a session `started_by_beacon` when a `start_session` on the
same machine chose its id.

An interactive start with a prompt does not type the prompt into a dialog Claude Code shows at start
(trusting the folder, say): the result then says `prompt_sent: false` and the dialog is left to the
user.

Only a person (the operator) may dispatch catch-all tool rules: a bare `Bash` or `PowerShell`, a
specifier made only of wildcards (`Bash(*)`), or a wildcard in the tool name. Anything acting for a
person (the chat, a policy) is refused with 422. The agent's own `allowed_tools` applies to everyone.

## What the agent checks on its own

Whatever Beacon sends, on the machine:

- `cwd` is first checked as text: network and device paths (`\\server\share`, `\\?\`) are
  refused, control characters too, and the path with `..` collapsed must sit under an allowed root.
  Only then is it resolved (symlinks followed) and checked again: it must be an existing directory
  under one of the resolved `allowed_roots`.
- Every tool rule must be on the machine's `allowed_tools` list, exactly, or the start (or a later
  resume) is refused with `invalid_params` and claude is never run.
- At most `max_concurrent` sessions run (default 2); a start or resume is counted under a lock.
- `claude_path` is an absolute path to an executable (on Windows only a native `.exe`: `.cmd` and
  `.bat` shims are refused because `cmd.exe` re-parses their arguments).
- Only sessions it started can be fed or stopped (`not_managed` otherwise).
- Every process is started from an argument list; nothing goes through a shell. The prompt is on
  stdin, never in the command line.
- An action past its expiry (with 30 s of clock-skew tolerance) is refused.
- Every action is written to `actions.jsonl` (0600) before it runs, refusals included. An action
  id seen again gets its stored result, and one that was running when the agent died is reported as
  failed: nothing runs twice.
- `beacon_url` must be `https://`, except for a loopback address or with `allow_insecure_http =
  true` (the connection carries the machine token and the commands that start sessions).

## Protocol (version 1)

JSON text frames, at most 64 KiB (`uvicorn --ws-max-size 65536` in the image), each an envelope:

```json
{"v": 1, "type": "heartbeat", "id": "<unique>", "ts": "2026-11-28T12:00:00Z", "data": {}}
```

| Direction | Type | Data |
|---|---|---|
| agent → Beacon | `hello` | version, protocols, platform, capabilities, `max_concurrent`, the sessions it runs |
| Beacon → agent | `welcome` | the chosen protocol, the machine's name, `heartbeat_s` (30) |
| agent → Beacon | `heartbeat` | number of running sessions |
| Beacon → agent | `action` | `action_id` (uuid), `kind`, `expires_at`, `params` |
| agent → Beacon | `action_ack` | `action_id`, `accepted` |
| agent → Beacon | `action_result` | `action_id`, `ok`, `result` or `error` (`code`, `message`) |
| agent → Beacon | `session_exited` | `session_id`, `exit_code`, and for headless runs `result_text`, `cost_usd`, `is_error` |

Error codes: `unsupported`, `invalid_params`, `not_found`, `not_managed`, `busy`, `cwd_not_allowed`,
`limit_reached`, `expired`, `claude_missing`, `tmux_missing`, `spawn_failed`, `internal`.

`agent/protocol/examples/` holds one valid frame of each kind and `agent/protocol/invalid/` frames
that must be refused (a skipping permission mode, a relative cwd, a flag as a tool rule, control
characters in text, NUL, unknown types and fields, ...). Both test suites load the same files, so the
two implementations cannot drift apart: Beacon validates with Pydantic, the agent by hand (it has no
dependency but `websockets`).

**Connecting.** The agent sends its machine token (`~/.beacon/token`, the reporter's) as
`Authorization: Bearer`. Beacon refuses before the upgrade: 401 for an unknown or revoked token, 403
when agents are off or the machine is not enabled. A valid `hello` must arrive within 10 s. One
socket per machine: a newer one closes the older (4409, and that agent stops for good).

**Close codes.** 4400 protocol error, 4401 revoked, 4403 disabled, 4409 superseded, 4426 no common
protocol version, 4429 more than 600 messages a minute, 1001 Beacon shutting down or the agent not
reading what it is sent (a write that takes over 10 s). After 401/403/4401/4403 the agent waits 5
minutes before it tries again; after 4409 (another agent of the same machine took over) it logs that
and waits 1 to 2 minutes, doubling up to 30, before trying again; otherwise it reconnects after a random wait that grows to at
most 60 s.
`beacon-agent reconnect` makes a waiting agent try at once.

## An action's life

`dispatch()` checks the server switch, the machine (live, enabled, its agent connected) and the
agent's capabilities, validates the parameters, writes an `agent_actions` row (`queued`), an
`agent.dispatch` audit row and a `NOTIFY` in one transaction. The app process holding the machine's
socket marks the row `sent`, commits, and only then writes the frame: no transaction waits on a
socket. The agent's ack makes it `accepted`; its result makes it `succeeded`, `failed`, or `rejected`
(refused before running). A session's exit is merged into the result of the action that started or
last resumed it. Every ack, result and exit is applied only to rows of the socket's own machine.

| State | Meaning |
|---|---|
| `queued` | Stored, not on the wire yet. |
| `sent` | Handed to the machine's socket. |
| `accepted` | The agent acked it and is running it. |
| `succeeded` / `failed` | The agent ran it and said how it went. |
| `rejected` | The agent refused it before running it. |
| `expired` | Not delivered before `expires_at`, or no result 10 minutes after it; never run later. Final: an answer that arrives later is only recorded in the audit log (`agent.late_result`). |

Write actions expire after `BEACON_AGENT_ACTION_TTL_SECONDS` (60), `list_sessions` after
`BEACON_AGENT_LIST_TTL_SECONDS` (15); the worker's `agent_action_expiry` job runs every 15 s. On
every agent connect, and whenever the app's dispatch listener reconnects, open actions are sent
again; the agent answers a repeat from its record. A dispatch locks the machine's row, so a disable
or revoke at the same moment expires the new action too, and an action is never sent to a machine that
is disabled or revoked by then. Audit actions: `agent.connect`, `agent.superseded`,
`agent.dispatch`, `agent.result`, `agent.late_result`, `agent.session_exited` (once per run),
`agent.expired`, plus the switch's `machine.agent_enable` / `machine.agent_disable`. Panels get an `agent` message on the live stream for presence and action
changes.

## Session text is data

`result_text` and anything else a session produced that comes back in a result is stored as data:
the panel must show it as text, and a model must only ever read it fenced (`UNTRUSTED_RESULTS` in
`ai/executor.py`). The agent strips control characters from it before sending.

## Known limits

- No panel control yet for the per-machine switch or for sending actions by hand.
- The chat starts a session only in a folder a session of the project already reported from that
  machine.
- No installer or service files: the agent is installed and run as a service by hand
  ([`agent/README.md`](../agent/README.md)).
- Interactive sessions need tmux and are not offered on Windows. Stopping a headless run on
  Windows ends its main process, not processes it started.
- Sessions run with the agent's own environment (Claude Code needs the user's).
- `agent_actions` rows are kept; there is no retention job for them yet.
- The agent uses the machine's reporter token; it has no credential of its own.
- When the agent restarts, it takes over a headless run an earlier agent started only if the
  process with the recorded id still names that session on its command line (`ps`). On Windows
  there is no such check: a live process with the recorded id is taken to be the run.
- At start, the app marks every agent connection recorded in the database as closed. This assumes
  a single app process holds the agent sockets, which is how the image runs.
- A dialog is recognised by Claude Code's numbered `1. Yes` choice at the bottom of the pane; the
  agent also refuses to type when it cannot read the pane.
