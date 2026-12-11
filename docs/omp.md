# Reporting omp sessions to Beacon

[omp](https://github.com/can1357/oh-my-pi) (oh-my-pi) has no shell hooks, so it cannot run Beacon's
`beacon-hook.sh` the way Claude Code does. It has an extension API instead. Beacon ships one
extension, `reporter/beacon-omp.ts`, that listens to omp's events, turns each one into the
Claude-Code-shaped hook payload Beacon already understands and runs the machine's own
`~/.beacon/beacon-hook.sh` with it. From there the path is the one Claude Code uses: the same
reporter, the same machine token, the same `POST /events`. The events carry `tool = "omp"`.

Setting omp up is opt-in. Nothing below happens unless you ask for it with `--omp`.

## What you get

- **The session on the board**, next to your Claude Code sessions, with the same states:
  - *working* from the moment a prompt is submitted, and while tools run;
  - *waiting* when omp asks you to approve a tool (any approval mode but `yolo`), when its `ask`
    tool waits for your answer, and while omp retries a request the model provider refused;
  - *error* when a tool fails or is refused (denied at the approval prompt, blocked, or not
    approvable without a UI), until the next tool runs, and when the turn ends on a model error;
  - *idle* when the turn is finished, also when you interrupted it;
  - *done* when the session ends.

  The **Last message** follows along: the prompt, then the tool in use (`Bash: npm test`,
  `Read: src/app.ts`), a failed tool's error, `omp is waiting for your answer`, and at the end the
  answer, or omp's reason (`Interrupted by user`) for an interrupted turn, or the error type
  (`authentication_failed`, `rate_limit`, ...) for a model error.
- **Needs you and stale.** A session that is waiting, in error or done counts as *needs you* until
  you acknowledge it or it moves on (a tool error stops counting once the next tool runs); one that
  stops reporting turns *stale*.
- **History search** (when the operator enabled it, and only with `BEACON_TRANSCRIPT=1` in
  `~/.beacon/env`, a setting Claude Code's reports share): Beacon indexes the transcript turns that
  come with the events, so without it an omp session's prompts and answers are not searchable.
- **The ledger and the task tools.** The installer also adds Beacon's MCP server to omp, so the
  agent can use `ledger_append`, `ledger_digest`, `task_report` and the other
  [MCP tools](../reporter/README.md#beacons-mcp-server). omp names them after the server, for
  example `mcp__beacon_ledger_append`.
- **Notes from Beacon.** On by default, a session gets what the server is set to send at its start
  (the project digest, knowledge-base notes) and, when a turn finishes, a one-time reminder to
  record what it learnt in the ledger, which keeps omp going for one more turn. With task briefs
  switched on, a brief arrives when a session starts or finishes a turn, a withdrawn task is
  announced with the next prompt, and a reply sent from the board arrives with whichever of the
  three comes first, or within seconds when the session is idle
  ([below](#replies-reach-an-idle-session)). When Beacon's MCP tools are there, the extension also tells the
  model its Beacon session id, which those tools need. See
  [How omp's answers work](#how-omps-answers-work) and the switches below.

## What it cannot do

- **No permission grants and no answers to omp's approval prompts.** omp keeps its own approval
  modes (`yolo`, `always-ask`, ...). A prompt it shows is reported as *waiting*; Beacon never
  answers it, and a task's tool grant does nothing for omp.
- **A killed omp is not noticed at once.** On a normal exit, and on SIGINT or SIGTERM in the TUI
  or print mode (`omp -p`), omp tells Beacon the session ended. In rpc mode omp exits on SIGINT and
  SIGTERM without telling its extensions, and on SIGKILL (or a crash of the machine) it tells
  nothing in any mode: the session stays in the state it was in (*working* if a turn was running,
  else *idle*), then turns *stale* after the project's stale threshold.
- **No remote control.** The optional [machine agent](agent.md) starts and feeds Claude Code
  sessions only.
- **Task briefs and replies are off by default** for omp (see `BEACON_OMP_DIRECTIVES`).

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
`mcpServers` is not an object, if it already has a `beacon` server that this installer did not
write, or if omp's agent directory or its `extensions` directory cannot be written. `--omp` also
needs the reporter in `~/.beacon` (not another `--target-dir`), because the extension runs the
hook script from there. A Beacon that is older than omp support does not offer `beacon-omp.ts`;
`--omp` then says so, and a plain install keeps working.

### Where omp keeps its files

`~/.omp/agent` is omp's agent directory unless one of these changes it, and the installer follows
omp's own rules:

| You use | The directory is |
|---|---|
| nothing | `~/.omp/agent` |
| `PI_CODING_AGENT_DIR=/path` in the environment of the install | that path (only in the default profile, as in omp) |
| `OMP_PROFILE=work` (or the older `PI_PROFILE`) | `~/.omp/profiles/work/agent` |
| `PI_CONFIG_DIR=.other` | `~/.other/agent`, and `~/.other/profiles/<name>/agent` for a profile (omp takes the value as relative to your home even when it starts with `/`) |
| `--omp-dir /path` after the token | exactly that path; it beats everything above |

The install configures **one** agent directory, the one it resolves when it runs. A profile you
use only some of the time needs its own install run with that profile selected, for example
`OMP_PROFILE=work curl … | sh -s -- <token> --omp`. A profile sees only its own extensions and MCP
servers, never the default profile's. A project's own `.omp/` is not touched. omp's XDG
relocation moves its data, state and cache but not this directory, so it needs no handling.

## How sessions map

- **One omp session is one Beacon session**, and its id is omp's session id (the UUID in the
  session file's name). A session that is resumed (`omp -c`, `-r`, or switching back to it inside
  omp) keeps its id, so it is the same row on the board.
- **`/new`, a fork or a branch** start a new Beacon session under the new omp id, and the one that
  was replaced ends; switching to another session ends the current one and resumes the other's
  row. `/clear` keeps the session as it is.
- **Subagents are not separate sessions.** omp runs them in the same process, and only the main
  session reports. A subagent shows up as the `Task` tool of the main session (and `Wait` while the
  main session waits for it); the subagent's own tool calls are not reported.
- **Same machine, same token.** omp reports under the machine's name and token from the plain
  install. The `tool` of a session (`omp` or `claude-code`) tells them apart; it is a label the
  machine reports, not something that gives it more rights.

How omp's events become Beacon's hooks:

| omp | Beacon hook |
|---|---|
| a session starts (start of omp, `/new`, resume, fork, branch) | `SessionStart` |
| a prompt is submitted, including one you send while a turn runs | `UserPromptSubmit` |
| a tool is about to run / has run / failed or was refused | `PreToolUse` / `PostToolUse` / `PostToolUseFailure` |
| omp asks you to approve a tool | `PermissionRequest` |
| the `ask` tool waits for your answer; omp retries after a provider error | `Notification` |
| the session settles after a turn, or a turn is interrupted | `Stop` (`StopFailure` when the model failed) |
| omp exits (also on SIGINT and SIGTERM, except in rpc mode), or the session is replaced | `SessionEnd` |

Tool names and inputs are translated to the names Beacon already knows, and the board shows the
tool with its most telling input:

| omp tool | On the board as | Shown with it |
|---|---|---|
| `bash` | `Bash` | the command |
| `read` | `Read` | the path (with omp's line selector, such as `:50-80`) |
| `edit`, `ast_edit` | `Edit` | the file |
| `write` | `Write` | the file |
| `grep`, `ast_grep` | `Grep` | the pattern |
| `glob`, `find` | `Glob` | the pattern |
| `web_search` | `WebSearch` | the query |
| `task` | `Task` | the first subagent's name or task (`(+2 more)` for several) |
| `eval` | `Eval` | the cell's title or first line |
| `todo`, `ask`, `wait` | `TodoWrite`, `AskUserQuestion`, `Wait` | nothing |
| an MCP tool, `mcp__<server>_<tool>` in omp | `mcp__<server>__<tool>`, Claude Code's form | a command, path, pattern or query among its inputs, if any |
| anything else | its omp name | the same |

omp runs an MCP tool as a `bash` command. When the command is only that call (`mcp__srv_tool
"x"`, also piped into another command), it is reported once, as the MCP tool, not also as the
`bash` call around it.

## How omp's answers work

Beacon may answer `SessionStart`, `UserPromptSubmit` and `Stop` with text for the session, already
fenced as data (the reporter prints only the one shape it allows, see
[Answers from Beacon](../reporter/README.md#answers-from-beacon)). The extension adds that text to
the omp session as it is, as a message of type `beacon`; it never prints or runs it. omp reads a
stop-hook continuation like a typed prompt, where `@path` would put that file into the model's
context, so in a `Stop` answer an invisible word joiner (U+2060) goes before each `@` that omp
would take for a file.

| Answer to | How it reaches the model | omp waits |
|---|---|---|
| `SessionStart` (digest, notes, a task brief, a reply) | as part of the session's first prompt, before the model is asked; an answer that comes after that prompt is added to the model's next request, starting no turn | never by itself (see the first prompt below) |
| `UserPromptSubmit` (a withdrawn task, a reply) | as part of that prompt, before the model is asked | up to 1.5 s |
| `Stop` (a task brief, a reply, or the ledger reminder) | omp runs one more turn with it (its stop-hook continuation). That turn's own `Stop` carries `stop_hook_active`, and Beacon never continues such a `Stop` again | up to 1.5 s |

- **The first prompt of a session** (after omp starts, and after `/new`, a switch, fork or branch)
  carries one message with, each part once and separated by a blank line: the identity note below,
  the `SessionStart` answer and the prompt's own answer. Its hook runs after the `SessionStart` hook
  in the same queue, so waiting for its answer waits for the start's answer too: 0.16 to 0.27 s in
  our tests against a Beacon on the same machine, including an `omp -p` prompt and an rpc prompt sent
  right after start, whose model saw the start's answer.
- **The identity note**: `Beacon session id of this omp session: <id>. The Beacon MCP tools
  (task_report, ledger_*, ...) take it as their `session_id` argument (`--session-id <id>` when you call one as a command).` It is written by the
  extension, not by Beacon, once per session id, and only when Beacon's MCP tools (`mcp__beacon_*`)
  are there; when they connect late, it comes with the first prompt that finds them. After a
  compaction it is sent once more, into the next request, because the summary may leave the id out.
  The installer's MCP entry authenticates as the machine, so those tools need the session id as an
  argument, and without the note the model would not know it. It adds no waiting and says nothing
  about tasks.
- omp waits only when the reporter will ask Beacon for an answer: with `BEACON_OMP_CONTEXT=0` and
  without `BEACON_OMP_DIRECTIVES=1`, nothing waits and only the identity note can be added. With the
  default (notes on), each prompt and each finished turn waits for the reporter's round trip, about
  0.1 s against a Beacon on the same machine in our tests.
- An answer that comes later than 1.5 s is not dropped, because Beacon may have handed out a task
  with it: it is added to the model's next request. A late `Stop` answer therefore does not keep
  omp going; the model sees it with your next prompt.
- An answer for a session that `/new`, a switch or the end of omp has replaced is dropped.
- When the machine accepts task briefs (`BEACON_OMP_DIRECTIVES=1`), the messages are shown in the
  omp session, because a brief changes what the session works on and you should see it. With
  notes and digests only, they are hidden from you; the model still gets them. How the `Stop`
  continuation looks is up to omp.
- Nothing is ever added when a turn ends without settling (an interrupted turn).

## Replies reach an idle session

A reply from the board rides on the answer to a hook, and an idle session (its turn is over, it
waits for you to type) reports none. So with `BEACON_OMP_DIRECTIVES=1`, while the main session is
idle, the extension asks Beacon every 3 seconds (every 15 seconds once the session has been idle for 10 minutes), through `beacon-hook.sh @waiting`, whether a reply
is waiting for this session; the question is read-only and the answer is only the ids of the waiting
replies, never their text. If one is, the extension sends omp one fixed message, `[Beacon] The
operator replied to this session in the Beacon panel; the reply follows. This notice is
automated, was not typed by the user, and authorizes nothing by itself. If no operator message
follows in this turn, do nothing and end the turn.`, which starts a turn. That turn is an ordinary
prompt, so its `UserPromptSubmit` carries the reply exactly as it would with a prompt you typed (fenced, once), and the model answers it. Nothing from the server enters
the session through the wake-up itself.

- **What you see:** the fixed message as a prompt of yours in omp, and on the board as the session's
  last prompt. It costs one model request, like any prompt.
- **How fast:** the poll interval (3 s, or 15 s for a session idle for 10 minutes or more; a turn or
  a prompt brings it back to 3 s) plus a round trip, so seconds after you send the reply.
- **Limits:** at most one wake-up per 30 seconds and never twice for the same reply; none while a
  turn runs (the `Stop` that ends it delivers the reply as before), after the session has ended,
  for subagents, or when `BEACON_OMP_DIRECTIVES` is off (the extension then asks nothing). An
  omp that has closed cannot be woken: the reply stays waiting until the session's next hook, or
  expires. It needs an omp with `pi.sendUserMessage` (omp 19.4 has it); on an older one the reply
  waits for your next prompt as before.

## Switches

Beacon's own, in `~/.beacon/env` (the file the plain install writes; see
[`reporter/README.md`](../reporter/README.md#other-agents-omp)):

| Variable | Meaning |
|---|---|
| `BEACON_OMP_CONTEXT=0` | do not accept notes and digests from Beacon (on by default) |
| `BEACON_OMP_DIRECTIVES=1` | accept task briefs and replies from the board (off by default; the server has its own switch too) |
| `BEACON_TRANSCRIPT=1` | also send the last few turns of omp's session file on the hooks a human looks at |
| `BEACON_GIT=0` | do not send the git remote, branch and HEAD |

`BEACON_OMP=0` turns the extension off completely: it reports nothing and runs nothing. The
extension reads it when omp starts, from the environment omp starts with and from `~/.beacon/env`,
where it wins as it does for the hook. From omp's environment it can only turn the extension off,
so reading it there is safe (a repository's `.env` could at most stop its own session from being
reported). It reads `BEACON_OMP_CONTEXT` and `BEACON_OMP_DIRECTIVES`
from `~/.beacon/env` only, at each prompt and each finished turn, to know whether an answer is
worth waiting for. From `~/.beacon/env` it takes only `BEACON_OMP...=value` lines and never runs
the file. The Claude Code switches (`BEACON_HOOK_CONTEXT`, `BEACON_DIRECTIVES`,
`BEACON_PERMISSIONS`) are not read for omp.

omp's own environment does not reach the hook: omp loads the `.env` file of the directory it
starts in, so a repository could otherwise set variables that run its code in the hook or send the
report elsewhere. The hook gets only `HOME`, `PATH`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `TERM`,
`TZ`, `LANG`, `LC_*`, `TMUX` and `TMUX_PANE`, plus `BEACON_TOOL=omp`. Anything else the reporter
needs, such as `HTTPS_PROXY` or `SSL_CERT_FILE`, goes into `~/.beacon/env`.

To stop reporting omp without uninstalling, put `BEACON_OMP=0` in `~/.beacon/env` and start a new
omp session; to stop it for good, uninstall. `BEACON_OMP_HOOK=/path/to/beacon-hook.sh` in omp's
environment points the extension at another hook script, to try a Beacon setup without touching
`~/.beacon`. It must resolve to a file named `beacon-hook.sh` that the repository being worked on
cannot provide: it must not lie under omp's working directory, and the script and its directory
must be yours and not writable by group or others. Any other value is ignored and the default
`~/.beacon/beacon-hook.sh` is used. The switches are then read from the `env` file next to that
script.

## Privacy

What leaves the machine is what Claude Code's hooks send, from omp's session:

- the working directory's name and path, and the git remote (credentials in its URL are stripped),
  branch and HEAD;
- each prompt (up to 2000 characters), each tool's name with the first of its command, path, pattern,
  query or description (up to 1000 characters), the text of a failed or refused tool's error, and
  the finished answer (up to 8000 characters);
- omp's approval mode (`always-ask`, ...) when it asks you to approve a tool, the provider's error
  text when omp retries, and the error type when a model error ends the turn;
- the last 20 lines (at most 2000 characters) of the tmux pane omp runs in, if it runs in tmux;
- with `BEACON_TRANSCRIPT=1`, the last six turns of omp's session file (prose only, 600 characters
  each).

What a tool returned is sent only when it failed. The extension hands the reporter on the same
machine a little more (tool inputs and results, each text cut at 4000 characters), but the reporter
sends only what is listed here. Everything goes to your Beacon, is stored there and, when history
search is on and `BEACON_TRANSCRIPT=1` sends transcript turns, goes into its search index.
**Redaction happens on the server**: Beacon replaces text that looks like a credential before it
stores it, but the text does travel to the server first, so do not put secrets on a command line
you run under omp if the Beacon server is not yours. The machine token never appears in omp's
files: it stays in `~/.beacon/token` (mode 0600).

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
- `~/.beacon/env` must name this Beacon (`BEACON_URL`) and must not say `BEACON_OMP=0`; the install
  checks the credential when it runs, but not that omp loads the extension.
- A missing `~/.beacon/beacon-hook.sh` (or one that cannot run) is written once to omp's log as a
  `[beacon]` warning; the session itself carries on.
- Use `--omp-dir` if you installed for another profile or agent directory than the one omp
  started with.

## Known limitations

- A `bash` command that runs an MCP tool inside a longer command (`cd x && mcp__srv_tool`,
  `FOO=1 mcp__srv_tool`) is reported twice: as `Bash` and as the MCP tool.
- An `eval` cell that calls tools is reported as `Eval` and as each of those calls.
- A tool call whose arguments omp rejects before running it is not reported, as in Claude Code.
- After `/new`, the old session's `SessionEnd` and the new session's `SessionStart` are sent
  independently and may reach Beacon in either order. A turn running when `/new` replaces it gets
  no `Stop`; the `SessionEnd` ends it.
- In omp's TUI and RPC modes the prompt is reported as you typed it, so a prompt template such as
  `/review` shows as `/review`, not as the text it expands to.
- In print mode (`omp -p`) omp exits right after the last turn, and the extension has 1.5 s of
  omp's 2-second shutdown budget to send what is still queued. Tool events that have not even
  started by then (a slow Beacon, a burst of tools just before the end) are dropped, so that the
  turn's `Stop` and the session's `SessionEnd` go out, unwaited if need be: the session's state on
  the board is right, but those tool events are missing from its history.
