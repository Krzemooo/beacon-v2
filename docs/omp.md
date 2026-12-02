# Reporting omp sessions to Beacon

[omp](https://github.com/can1357/oh-my-pi) (oh-my-pi) has no shell hooks, so it cannot run Beacon's
`beacon-hook.sh` the way Claude Code does. It has an extension API instead. Beacon ships one
extension, `reporter/beacon-omp.ts`, that listens to omp's events, turns each one into the
Claude-Code-shaped hook payload Beacon already understands and runs the machine's own
`~/.beacon/beacon-hook.sh` with it. From there the path is the one Claude Code uses: the same
reporter, the same machine token, the same `POST /events`. The events carry `tool = "omp"`.

Setting omp up is opt-in. Nothing below happens unless you ask for it with `--omp`.

## What you get

- **The session on the board**, next to your Claude Code sessions, with the same states: working
  while a prompt or a tool runs, waiting when omp asks you something, error when a tool or the
  model fails, idle when the turn is finished, done when the session ends. The **Last message**
  (the prompt, then the tool in use, then the finished answer) is shown as for Claude Code.
- **Needs you and stale.** A session that is waiting or failed counts as *needs you* until you
  acknowledge it; one that stops reporting turns *stale*.
- **History search** (when the operator enabled it): prompts and finished answers are searchable
  like those of any other session.
- **The ledger and the task tools.** The installer also adds Beacon's MCP server to omp, so the
  agent can use `ledger_append`, `ledger_digest`, `task_report` and the other
  [MCP tools](../reporter/README.md#beacons-mcp-server). omp names them after the server, for
  example `mcp__beacon_ledger_append`.
- **Notes from Beacon.** On by default, a session gets the project digest and ledger notes at its
  start, at each prompt and when it finishes, as extra context. See the switches below.

## What it cannot do

- **No permission grants and no answers to omp's approval prompts.** omp keeps its own approval
  modes (`yolo`, `always-ask`, ...). A prompt it shows is reported as *waiting*; Beacon never
  answers it, and a task's tool grant does nothing for omp.
- **A killed omp is not noticed at once.** On a normal exit, SIGINT or SIGTERM omp tells Beacon the
  session ended. On SIGKILL (or a crash of the machine) it tells nothing: the session stays as it
  was, then turns *stale* after the project's stale threshold.
- **No remote control.** The optional [machine agent](agent.md) starts and feeds Claude Code
  sessions only.
- **Task briefs are off by default** for omp (see `BEACON_OMP_DIRECTIVES`).

## Install

On the machine, run the command from **Machines → Add machine** and put `--omp` after the token:

```bash
curl -fsSL https://beacon.example/install.sh | sh -s -- be_xxxxxxxx --omp
```

This does what the plain install does (see [`reporter/README.md`](../reporter/README.md)), and in
addition:

1. keeps `beacon-omp.ts` in `~/.beacon`, which is the copy that counts;
2. copies it to `<omp agent dir>/extensions/beacon.ts`, where omp discovers it. It is a copy, not a
   link, and running the install again overwrites it;
3. adds an MCP server called `beacon` to `<omp agent dir>/mcp.json`:
   `{"type": "http", "url": "<Beacon>/mcp", "headers": {"Authorization": "!<command>"}}`. omp
   runs a header value that starts with `!` as a command, and the command prints
   `Bearer <token>` from `~/.beacon/token`, so **the token is never written to `mcp.json`**. Other
   servers and keys in that file are kept as they are, as are its indentation and mode. A backup,
   `mcp.json.beacon-backup-<time>`, is made before the file changes. Running the install again
   changes nothing if the entry is already right.

Then **start a new omp session**: omp loads extensions when it starts.

The install refuses, before it changes anything or uses up the enrollment token, if `mcp.json` is
not valid JSON (the installer reads strict JSON, so comments count as invalid), if its
`mcpServers` is not an object, or if it already has a `beacon` server that this installer did not write. A Beacon
that is older than omp support does not offer `beacon-omp.ts`; `--omp` then says so, and a plain
install keeps working.

### Where omp keeps its files

`~/.omp/agent` is omp's agent directory unless one of these changes it, and the installer follows
omp's own rules:

| You use | The directory is |
|---|---|
| nothing | `~/.omp/agent` |
| `PI_CODING_AGENT_DIR=/path` in the environment of the install | that path (only in the default profile, as in omp) |
| `OMP_PROFILE=work` (or the older `PI_PROFILE`) | `~/.omp/profiles/work/agent` |
| `PI_CONFIG_DIR=.other` | `~/.other/agent`, and `~/.other/profiles/<name>/agent` for a profile |
| `--omp-dir /path` after the token | exactly that path; it beats everything above |

The install configures **one** agent directory, the one it resolves when it runs. A profile you
use only some of the time needs its own install run with that profile selected, for example
`OMP_PROFILE=work curl … | sh -s -- <token> --omp`. A profile sees only its own extensions and MCP
servers, never the default profile's. A project's own `.omp/` is not touched. omp's XDG
relocation moves its data, state and cache but not this directory, so it needs no handling.

## How sessions map

- **One omp session is one Beacon session**, and its id is omp's session id (the UUID in the
  session file's name). A session that is resumed (`omp -c`, `-r`) keeps its id, so it is the same
  row on the board.
- **`/new`, a fork, a branch or switching sessions** start a new Beacon session under the new omp
  id; the one that was replaced ends.
- **Subagents are not separate sessions.** omp runs them in the same process, and only the main
  session reports. What a subagent does shows up as the `Task` tool of the main session.
- **Same machine, same token.** omp reports under the machine's name and token from the plain
  install. The `tool` of a session (`omp` or `claude-code`) tells them apart; it is a label the
  machine reports, not something that gives it more rights.

How omp's events become Beacon's hooks:

| omp | Beacon hook |
|---|---|
| a session starts (start of omp, `/new`, resume, fork, branch) | `SessionStart` |
| a prompt is submitted | `UserPromptSubmit` |
| a tool is about to run / has run / failed or was refused | `PreToolUse` / `PostToolUse` / `PostToolUseFailure` |
| omp asks to approve a tool; omp waits for your answer | `PermissionRequest`; `Notification` |
| the session settles after a turn | `Stop` (`StopFailure` when the model failed) |
| the process ends, or the session is replaced | `SessionEnd` |

Tool names and inputs are translated to the names Beacon already knows (`bash` to `Bash`, `read`
to `Read`, an MCP tool to `mcp__<server>__<tool>`, ...). A call to an MCP tool is reported once,
as the MCP tool, not also as the `bash` call omp wraps it in.

## Switches

Beacon's own, in `~/.beacon/env` (the file the plain install writes; see
[`reporter/README.md`](../reporter/README.md#other-agents-omp)):

| Variable | Meaning |
|---|---|
| `BEACON_OMP_CONTEXT=0` | do not accept notes and digests from Beacon (on by default) |
| `BEACON_OMP_DIRECTIVES=1` | accept task briefs from the board (off by default; the server has its own switch too) |
| `BEACON_TRANSCRIPT=1` | also send the last few turns of omp's session file on the hooks a human looks at |
| `BEACON_GIT=0` | do not send the git remote, branch and HEAD |

`BEACON_OMP=0` in the environment omp starts with turns the extension off completely: it reports
nothing and runs nothing. The Claude Code switches (`BEACON_HOOK_CONTEXT`, `BEACON_DIRECTIVES`,
`BEACON_PERMISSIONS`) are not read for omp.

To stop reporting omp without uninstalling, set `BEACON_OMP=0`; to stop it for good, uninstall.

## Privacy

What leaves the machine is what Claude Code's hooks send, from omp's session:

- the working directory's name and path, and the git remote (credentials in its URL are stripped),
  branch and HEAD;
- each prompt (up to 2000 characters), each tool's name with the first of its command, path, pattern
  or query (up to 1000 characters), the text of a failed tool's error, and the finished answer (up
  to 8000 characters);
- the last 20 lines (at most 2000 characters) of the tmux pane omp runs in, if it runs in tmux;
- with `BEACON_TRANSCRIPT=1`, the last six turns of omp's session file (prose only, 600 characters
  each).

What a tool returned is sent only when it failed. Everything goes to your Beacon, is stored there
and, when history search is on, goes into its search index. **Redaction happens on the server**:
Beacon replaces text that looks like a credential before it stores it, but the text does travel to
the server first, so do not put secrets on a command line you run under omp if the Beacon server
is not yours. The machine token never appears in omp's files: it stays in `~/.beacon/token`
(mode 0600).

## Update

Run the install command again with a fresh token and `--omp`. The extension in `~/.beacon` and the
copy in omp's `extensions` directory are replaced, a new omp session uses it, and `mcp.json` is
left alone when its entry is right. If you edited `extensions/beacon.ts` yourself, your file is
kept next to it as `beacon.ts.beacon-backup-<time>` (omp loads only `.ts` and `.js` files there,
so the backup is never loaded).

## Uninstall

```bash
python3 ~/.beacon/beacon_reporter.py uninstall
```

removes Beacon's hook entries from Claude Code's settings and, in omp's agent directory (add
`--omp-dir` if it is not the default one), only what it can recognise as its own:

- `extensions/beacon.ts`, when it is byte for byte the copy kept in `~/.beacon`;
- the `beacon` server in `mcp.json`, when it is exactly the entry the install wrote (the same
  three keys and this machine's token command; a backup of `mcp.json` is made).

A changed extension file, an edited entry or a different server named `beacon` stay, and the
uninstall says so. `~/.beacon` is left in place; delete it to remove the credential, and revoke the
machine in the panel.

## If nothing shows up

- Start a **new** omp session after installing; a running one keeps what it loaded.
- `/mcp list` and `/mcp test beacon` in omp show whether the MCP server connects.
- `~/.beacon/env` must name this Beacon (`BEACON_URL`); the install checks the credential when it
  runs, but not that omp loads the extension.
- Use `--omp-dir` if you installed for another profile or agent directory than the one omp
  started with.
