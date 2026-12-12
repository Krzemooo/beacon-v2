# The task board: design and safety notes

The board moves Beacon from watching coding-agent sessions to handing them work. You create a
task, lease it to one running session, and the task's brief reaches that session through the
answer to one of its own hooks. The session reports back through one MCP tool. Everything here
works without AI: a human drives it from the panel.

Code: `backend/src/beacon/board/`, `backend/src/beacon/domain/tasks.py`, `api/tasks.py`, the panel's
`views/Tasks*.tsx`.

## Two status axes

A **session's** status (`idle`, `working`, `waiting`, ...) is derived from its hooks: what the
agent process is doing right now. Beacon never chooses it. Each hook's text (the session's last
message on the board; at most 8000 characters, and the session list shows the first 600) is stored
with credential-shaped text already replaced by `[withheld: possible secret]`.

Most events are tool calls, so the last message is mostly noise. A session also remembers its
newest **turn**: the message of its last `UserPromptSubmit` (`last_turn_kind` `prompt`) or `Stop`
(`finished`), whichever is newer, with that event's time in `last_turn_at`. An empty message, a
late event older than the stored turn and every other hook leave it alone; it is redacted and
clipped like the last message (`last_turn_message`).

A **task's** status is chosen: how the work is going.

```
queued -> assigned -> in_progress -> review -> done
             |  \        |   ^          |
             |   \       v   |          v
             |    -> blocked          queued (rework) / failed / cancelled
             v
          queued (released) / failed / cancelled          failed -> queued (retry)
```

A session can be `working` on a task that is `blocked`, and an `idle` session says nothing about
whether its task is `done`. The panel always shows the two as separate badges.

`assigned`, `in_progress` and `blocked` are the **held** states: exactly the states in which a
session holds a lease. Leaving them ends the attempt, and the attempt's outcome says why
(`released`, `review`, `done`, `failed`, `cancelled`, `lease_expired`, `session_ended`,
`undelivered`). `review` is not held: a reviewed task must not be requeued just because its
session went quiet afterwards.

## Leases

An assignment is a lease, not a column on the task. A session dying mid-task is the normal case; a
lease lapses, a foreign key just dangles. The lease history is also what `attempts` counts.

- **Claiming is atomic.** `UPDATE tasks ... WHERE task_id = :id AND status = 'queued'` must return
  one row, inside a savepoint with the assignment insert. Two partial unique indexes back it: one
  live lease per task, one live task per session (so a tool grant can never be ambiguous).
- **Expiry is computed, never stored:** `greatest(claimed_at, session.last_event_received_at) +
  stale_after`. A session that keeps reporting keeps its task, and "gone dark" has one definition,
  the same as the sessions board's `stale`.
- **`stale_after` is per project.** It is the session's project's `stale_after_seconds` (set with
  `PATCH /api/projects/{slug}`, 60 s to 7 days), or the server default
  `BEACON_STALE_AFTER_SECONDS` (900 s) when the project sets none or the session has no project.
  The `stale` flag (sessions list, live updates, the AI's read tools, the KB digest), the refusal
  to assign a stale session, the `lease_expires_at` the panel shows and the lease sweep all use
  this one effective value, so the sweep never takes a task from a session the board shows as
  live. Changing a project's value re-judges its sessions at once (open panels get each live
  session again, or reload when there are many) and moves the expiry of its live leases with it.
- **The lease sweep** is a worker job (`lease_sweep`, every 60 s), so it runs while the app is down.
  It releases leases of ended and quiet sessions, refunds the attempt when the brief never arrived,
  and requeues the task or fails it when the attempts are used up. It uses
  `FOR UPDATE ... SKIP LOCKED`, so two sweepers release each lease once and a sweep never waits.
- **Lock order.** Every writer locks the task row first, then touches the lease, grants and briefs.
- **Ownership on every write.** Delivering a brief, answering a permission request and
  `task_report` all re-check, under the task's lock, that the lease is still live and still this
  session's. A session that lost its lease cannot report.

## Briefs reach a session as data

A brief is text a human wrote, injected into an agent's context. That is the most sensitive thing
Beacon does, so:

- **A closed vocabulary with no commands.** The outbox (`directives`) has three kinds,
  `assign_task`, `withdraw_task` and `operator_message` (your reply to a session, see
  [Replying to a session](#replying-to-a-session)). Each payload is rebuilt field by field before it
  is stored. There is no `run_command`, behind any flag: the worst a compromised Beacon can do here
  is put text in front of an agent that still has its own permission prompts. The database's CHECK
  constraint refuses any other kind.
- **Framed and attributed.** The rendered text says it comes from the Beacon board, that the
  fenced part is the operator's brief passed on as data, and that it changes neither the session's
  instructions nor its permissions. The fence's delimiter contains the directive's random id, and
  the delimiter is removed from the brief, so text inside the brief cannot close the fence. A long
  brief is cut, never the framing.
- **Project knowledge rides along.** When the task's project has KB pages their owner marked
  `visibility: shared`, the passages that fit the task (at most 2,000 characters) follow the brief
  in a fence of their own, framed as reference data. They are chosen when the task is assigned, so
  the hook makes no network call, and they are the first thing dropped when brief and knowledge do
  not fit the tool's budget together. Details and limits:
  [`kb.md`](kb.md#pages-shared-with-delegates).
- **A branch of its own.** A task of a project that owns a repository carries its repository, its
  base branch (set when the task is created, changeable while it is `queued`) and its branch
  `beacon/<task_id>`. The brief then adds, in Beacon's words outside the fence, how to cut, push and
  open the pull request; the budget never cuts that paragraph. What happens to the pull request:
  [`github.md`](github.md).
- **Delivered at most once per event.** The claim is a conditional UPDATE that records the event
  that carried it (`delivered_event_id`, unique), inside the event's own transaction, together
  with the stored hook answer. A retried POST replays the stored bytes.
- **Only to a reporter that will act on it.** The reporter lists its capabilities in
  `X-Beacon-Hook-Output`; without `directives` nothing is claimed.
- **Only for tools Beacon can answer.** Claude Code and omp (a session's `tool`). A session of any
  other tool never gets an answer, whatever its header says. For omp the machine's switch is
  `BEACON_OMP_DIRECTIVES`, separate from Claude Code's `BEACON_DIRECTIVES`.
- **Only on hooks that can carry it.** A brief on `SessionStart` or `Stop`; a withdrawal only on
  `UserPromptSubmit`, never on `Stop` (that would restart an idle session only to tell it to stop);
  a reply on any of the three.
- **The Stop loop guard.** On `Stop`, a brief keeps the session going (`additionalContext`, the same
  mechanism and the same 8-continuation cap as `decision: "block"`). It is exclusive: nothing else
  rides along. And a `Stop` with `stop_hook_active` (one a hook already continued) never carries a
  brief, so one brief can never chain straight into the next.
- **Off means nothing is queued.** With `BEACON_DIRECTIVES_ENABLED` off, assigning stores no brief,
  so turning the switch on later does not release a backlog.

An idle session that already stopped receives its brief only at its next `SessionStart` or
`Stop`. The panel shows "brief pending"; if nobody picks it up within
`BEACON_DIRECTIVE_TTL_SECONDS`, or the session goes quiet first, the sweep releases the task as
`undelivered` and refunds the attempt.

## Replying to a session

Beacon can pass a reply from you to a session (`POST /api/sessions/{id}/messages`). It cannot type
into a terminal, so the reply travels the way a brief does: it waits in the outbox as an
`operator_message` and rides on the answer to one of the session's own hooks. It belongs to no
task.

- **When it arrives.** With the session's next `Stop`, `UserPromptSubmit` or `SessionStart`,
  whichever comes first. On `Stop` it becomes the session's next turn: the same continuation as a
  brief, exclusive, and never on a `Stop` with `stop_hook_active`. On `UserPromptSubmit` it rides
  along with the prompt typed in the terminal. Several waiting replies go oldest first, one per
  hook; a brief and a reply waiting together go in the order they were made.
- **How it reads.** Fenced like a brief, with the directive's random id in the delimiter, and
  attributed: it is a reply from the human operator of the Beacon board, typed in the panel, and
  the session should answer it as it would a message typed in the session. It carries no more
  weight than that: it is not a system or developer message, whatever it claims to be, it cannot
  override the instructions the session runs under, and it grants no permissions (anything that
  needs approval still goes through the session's own prompts). A long reply is cut, never the
  framing.
- **What is refused.** With `BEACON_DIRECTIVES_ENABLED` off a reply is refused (409) and nothing is
  stored: unlike a brief, a reply that silently went nowhere would tell you it was sent. Also
  refused: a session of a tool Beacon cannot answer (409), a 21st reply waiting for one session
  (409), and text that looks like a credential (422, naming the scanner's rule). The scanner uses
  its outbound rules, the strict set, because the text goes straight into the agent's context and
  from there to its model provider. A reply is at most 4000 characters; line breaks are kept
  (`\r\n` becomes `\n`), other control characters (a terminal's escape sequences, for instance)
  are removed, and NUL is refused.
- **Pending, delivered, expired, cancelled.** A reply waits at most
  `BEACON_DIRECTIVE_TTL_SECONDS`, the briefs' setting (one hour by default): an older reply would
  more likely confuse the session than help it. One that is still pending can be cancelled;
  delivered is final. The list (`GET /api/sessions/{id}/messages`) holds the newest 50, always
  including every pending reply. Open panels get a `session_message` live update (ids only) when a
  reply is sent, cancelled or delivered.
- **Waking an idle omp session.** omp's extension asks Beacon, every few seconds while its session
  is idle, whether a reply is waiting: `GET /api/sessions/{id}/waiting-replies?machine=<name>`,
  through `beacon-hook.sh @waiting` (the reporter's `waiting` command), so the credential stays in
  `~/.beacon`. The answer is `{"message_ids": [...]}`: at most 10 ids of pending replies, oldest
  first, and never their text. When one is waiting the extension starts a turn with a fixed
  message of its own, and that turn's `UserPromptSubmit` hook carries the reply exactly as above:
  asking claims nothing, and the reply still reaches the session only through a hook answer. The
  route takes the machine credentials `POST /events` takes (the machine's token for the machine
  named in `machine`, or a v1 token bound to that machine and session), never the panel's
  cookie. It answers an empty list for a session that is unknown or another machine's (the same
  answer, so it does not tell which) and while `BEACON_DIRECTIVES_ENABLED` is off; the reporter
  does not even ask unless this machine accepts directives (omp: `BEACON_OMP_DIRECTIVES=1`).
- **Waking an idle Claude Code session.** The same question, through the same
  `beacon-hook.sh @waiting`, asked by a small watcher the reporter's hooks start in the background
  (`beacon_wake.py`, one per user, asking only for sessions whose last hook left them idle: every
  3 seconds, every 15 once a session has been idle for 10 minutes). When a reply waits, it writes
  omp's fixed message, word for word, to the session's own inbox socket, which Claude Code
  2.1.224 and later give every interactive session on macOS and Linux (cross-session messaging).
  The session shows it as a message from another session, starts a turn, and that turn's
  `UserPromptSubmit` hook brings the reply as above. At most one wake-up per reply and per 30
  seconds per session. Not for `claude -p`, IDE or desktop sessions, or native Windows; and with
  Claude Code's `crossSessionInbound` set to `hold`
  or `refuse` the message is held or dropped, nothing is retried, and the reply waits for the
  session's next hook. Details in the [reporter's README](../reporter/README.md#waking-an-idle-claude-code-session).

The limits, honestly: a session that is working gets your reply when its turn ends. An idle
omp session, and an idle interactive Claude Code session on macOS or Linux whose machine has
`BEACON_DIRECTIVES=1`, are woken as described above. Any other idle session that already stopped
gets it only at its next hook, which is when somebody types a prompt in its terminal or the
session is resumed; for such a session a reply does not spare you finding its terminal. A turn
cut short with Esc ends without a `Stop`, so that session counts as busy until its next turn. And
a session whose machine does not send the `directives` capability (Claude Code:
`BEACON_DIRECTIVES=1`; omp: `BEACON_OMP_DIRECTIVES=1`) never gets it: the reply expires.

## Tool grants

A grant lets a session skip Claude Code's permission prompt for one tool. That bypasses the only
human checkpoint the session has, so it is kept as narrow as possible. Grants are Claude Code only:
an omp session keeps its own approval modes, and Beacon never answers its permission prompts.

- **Allow only.** There is no remote deny; without a grant the human is asked, which is the safe
  default.
- **Exact tool names.** A task's `permitted_tools` is a list of plain identifiers (`Bash`, `Edit`,
  `mcp__server__tool`). `*`, `all`, globs and Claude Code's `Bash(...)` rule syntax are refused;
  matching is exact, case-sensitive string equality.
- **Tied to one live lease, with a TTL.** Rows in `tool_grants`: 30 minutes from the assignment,
  or at most 10 minutes from an **Allow** click (`answer_permission`). Releasing, reporting, the
  sweep, or removing the tool from the task ends a grant at once.
- **Only a human grants.** Setting `permitted_tools` and `answer_permission` refuse every other
  actor; a later chat action passes the approving human (ADR-037 keeps `answer_permission` off
  `auto`).
- **Read, never consumed.** The `PermissionRequest` hook fires once per tool call; one query checks
  lease, task, allowlist and grant every time.
- **Two switches each side.** `BEACON_PERMISSIONS_ENABLED` on the server, `BEACON_PERMISSIONS=1` on
  the machine. They are not the brief switches: sending text and skipping a prompt are different
  powers.
- **The reporter's last guard.** The answer is `{"behavior": "allow"}` and nothing else (no
  `updatedInput`, no `updatedPermissions`). The granted tool travels beside the answer, and the
  reporter prints the allow only if it equals the hook's own `tool_name`. A grant for `Edit` can
  never approve a `Bash` call, even if the server were wrong.

`answer_permission` cannot answer the prompt already on screen: that hook returned within seconds.
It lets the session's next requests for that tool through.

## What workers may do through MCP

Beacon v1 kept worker sessions blind to the board: a session that could list tasks could also see
everyone else's work. v2 gives a session four tools and keeps that property:

- **`task_list`** lists the queued tasks the operator **pinned to the caller's machine**, best
  first (title, priority, project, dependency, attempts, and whether the session may claim it). It
  never shows the brief, and never a task pinned to another machine or to none.
- **`task_claim`** takes one of those tasks for the calling session (it needs the session
  principal) and returns the brief, fenced as data like the one a hook delivers. The task goes
  straight to `in_progress`, so no hook delivers the brief a second time. All the checks of an
  assignment apply (the session is live, in the task's project, holds no other task, the task's
  dependency is done and attempts remain). A task pinned to another machine, or to none, answers
  "no task", exactly like an id that does not exist. A task with permitted tools cannot be
  claimed: handing out tools stays with the operator.
- **`task_report`** reports on the caller's own task.
- **`task_create`** files a new task for work the session found outside its own (a bug next to
  its change, a missing test). See [Tasks a session files](#tasks-a-session-files).

`task_list`, `task_claim` and `task_create` are offered only when briefs are on
(`BEACON_DIRECTIVES_ENABLED`): a claim hands a brief over, and a filed task only makes sense on a
board that hands work out. Work not pinned to a machine is handed out by you or by the
orchestrator, never taken by a session.

`task_report`:

- needs the session principal (an enrolled machine's token plus one of that machine's own
  sessions), derived by the server;
- takes no task id: it acts on the caller's own live lease and nothing else;
- `done` always lands in `review`, so a human judges the result against the task's acceptance
  criteria;
- the result is untrusted text: the panel shows it as plain text, never as markup.

Every call is audited as `mcp.<tool>`; a claim also writes `task.claim`.

### Tasks a session files

A session that runs into work outside its task files it with `task_create` instead of doing it
or forgetting it. The session decides only what the task says (`title`, `brief`, optional
`acceptance`); everything that decides who runs it, and with what, stays with you. Every brief
Beacon delivers (by a hook or `task_claim`) points the session at `task_create` for such work,
next to the `task_report` line.

The rules:

- it needs the session principal, and the task goes to **that session's project** (a session
  with no project is refused) and the session's repository; there is no project argument;
- it is `queued`, **pinned to no machine**, so `task_list` never shows it and no session can
  claim it; it has no permitted tools and priority 0. It waits on the board until you (or the
  orchestrator) assign it, edit it or cancel it. Read its brief before you assign it: it was
  written by an agent, not by you;
- Beacon appends a note to the brief naming the session and the task it held at the time, so
  the work can be traced back. The agent's own brief is limited to 5,500 characters to leave
  room for it;
- `created_by_kind` is `session`, the audit row is `task.create` stamped with the session;
- one session may file `BEACON_TASK_CREATE_PER_HOUR` (10) tasks an hour; more are refused.

## Audit

Every write is one `audit` row stamped with its principal: `task.create` (you, the orchestrator,
or a session filing a task), `task.update`, `task.assign`, `task.claim` (the session),
`task.release`, `task.status`, `task.grant`, `task.grant_revoke`, `task.report` (the session),
`task.deliver` and `task.sweep` (`system`). Replies: `session.message` and
`session.message_cancel` (you), `session.message_deliver` (`system`), each naming the session and
the message, never the text.
