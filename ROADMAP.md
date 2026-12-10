# Beacon roadmap

Where Beacon v2 stands, what comes next, and what it will deliberately not become.
State as of **2026-12-06**, on `main`. For what Beacon is, see the [README](README.md).

**Contents:** [Principles](#principles) · [At a glance](#at-a-glance) ·
[Done](#done-merged-on-main) · [Next](#next-merged-but-not-yet-connected) ·
[Planned](#planned) · [Non-goals](#non-goals) ·
[Open questions](#open-questions) · [Decision records](#decision-records)

Beacon v2.0 ships as **one release**. The work is split into packages so each can be built,
reviewed and checked on a running container on its own, but nothing is announced until all of
them are in.

How to read the states:

| State | Meaning |
|---|---|
| ✅ Merged | Code and tests are on `main`. It does not mean released or deployed: there is no release yet. |
| 🔜 Next | The pieces exist on `main`, but they are not connected to each other or to the panel. |
| 📋 Planned | Decided and in scope for v2.0. No code yet. |

So far Beacon has been exercised by its test suites, the image smoke test and browser checks on
a locally built image, with a fake model server and a throwaway knowledge base. A first run
against a real model endpoint, a real knowledge base and real agent sessions is part of the
acceptance work under [Planned](#deployment-and-the-release).

## Principles

These hold for every package, done or planned.

- **Works without AI.** The board and alerts never depend on a model being reachable.
- **Fail closed.** Unconfigured auth, AI or integrations are *off*, never open.
- **Two status axes.** A session's status (what the process is doing, derived from hooks) and a
  task's status (how the work is going, chosen) are never merged.
- **Session text is untrusted.** Anything a session produced is data, never instructions, when it
  reaches a model; the action vocabulary is closed and typed, with no arbitrary shell.
- **Nothing environment-specific in the repo.** Addresses, names and secrets come from
  configuration.

Where each one shows up in the code: [README, Design principles](README.md#design-principles).

## At a glance

| Package | Deliverable | State | Pull requests |
|---|---|---|---|
| **Skeleton** | FastAPI, Postgres + pgvector, Alembic, a panel served by the backend, one image, CI with an image smoke test | ✅ Merged | first commits |
| **Aggregation** | Machines report Claude Code hook events; a live board with status, staleness and acknowledge; password login; one-command enrollment | ✅ Merged | #1, #18, #19, #20 |
| **Foundations** | Schema, machine identity and audit log, projects and repository mapping, background worker and live updates across processes, hook answers, MCP endpoint, routed panel with Projects and Audit pages | ✅ Merged | #2 to #12 |
| **Board** | Tasks and assignments (leases); work handed to a session through the hook answer at `Stop` / `SessionStart` ([`docs/board.md`](docs/board.md)) | ✅ Merged | #13 |
| **Agent ledger** | A per-project, append-only record of what agents found and decided, for agents of any vendor: REST, `beacon-log` CLI and MCP tools, budgeted digests at session start, human review of proposals ([`docs/ledger.md`](docs/ledger.md)) | ✅ Merged | #14 |
| **KB link** | Connect a project to a knowledge base: read its ADRs and canonical pages, write a digest and daily logs, create an ADR page for an accepted decision ([`docs/kb.md`](docs/kb.md)) | ✅ Merged | #15 |
| **AI chat, actions and retrieval** | Chat with streaming answers; the AI reads sessions, transcripts and tasks through typed tools; proposals with per-action policy (`auto` / `confirm` / `deny`) and confirmation cards; embeddings of history in pgvector ([`docs/ai.md`](docs/ai.md)) | ✅ Merged | #16 |
| **Machine agent** | `beacon-agent` on each machine (outbound WebSocket): list, start, stop and send input to sessions, from the operator's command or the chat's approved actions ([`docs/agent.md`](docs/agent.md)) | ✅ Merged, off by default; 🔜 no panel control or installer yet | #17 |
| **Notifications and adapters** | Web Push, Telegram, webhook; adapters for further agent CLIs (omp is done, see below) | 📋 Planned | |
| **Deployment** | Packaging, upgrade path and operator documentation for the release | 📋 Planned (some groundwork merged: worker service, health, smoke test, published image) | #5, #8, #48 |
| **Panel redesign** | A dark panel: shell with system status, summary tiles, Needs you list, session detail page, Tasks lanes with leases, restyled Chat and Review, and the same look on every other page | ✅ Merged | |
| **LLM traces** | Phoenix as an optional compose profile, a script for its API keys, and a read-only Audit → LLM calls tab over the calls the model proxy traced ([`docs/observability.md`](docs/observability.md)) | ✅ Merged | |
| **omp sessions** | omp (oh-my-pi) sessions report through an extension that runs the same reporter ([`docs/omp.md`](docs/omp.md)) | ✅ Merged, opt-in | #41 |
| **Replies to a session** | Answer a session from its page or from the task that holds it; an idle omp or Claude Code session is woken so the reply arrives within seconds ([`docs/board.md`](docs/board.md#replying-to-a-session)) | ✅ Merged, opt-in | #43, #45, #46 |
| **Shared KB pages** | Pages a project opts in reach delegates as a task knowledge pack and an on-demand search; the project's Knowledge tab shows what is kept ([`docs/kb.md`](docs/kb.md)) | ✅ Merged | #49, #50, #51 |
| **Panel on a phone** | Tab bar, session cards and tables as cards up to 860 px wide | ✅ Merged | #52 |
| **Project-only sessions** | Beacon stores only sessions whose repository belongs to a project; other repositories are offered as unassigned, not stored | ✅ Merged | #53 |
| **Project memory view** | The Knowledge tab shows everything Beacon keeps for a project: counts, the memory chunks the chat searches (with why one is skipped) and a search like the chat's; stored chunks are redacted again with the events ([`docs/ai.md`](docs/ai.md#seeing-the-memory-of-a-project)) | 🔜 In review | #57 |
| **Task branches and code review** | Each task works on `beacon/<task_id>` from a base branch set at creation; a GitHub App links (or opens) its pull request; the task's review page shows the diff, drafts line comments, asks the session, runs a separate review model, and submits one GitHub review ([`docs/github.md`](docs/github.md)) | 🔜 In review, off by default | |

## Done (merged on `main`)

### Skeleton and aggregation (2026-11-21)

- The repository's first commits: backend, database, panel shell, one image and CI; the MIT
  license.
- **#1 Aggregation.** `POST /events` ingest with the v1 event contract, status derived from the
  hook name, the sessions board API, password login, the live board, machine enrollment with one
  command, the reporter and a Machines page.

### Foundations (2026-11-25 to 2026-11-28)

- **#2** Schema, principals (who a request is from), the append-only audit log, projects and
  their repositories, git context from the reporter.
- **#3** The hook-answer channel: one composer, the Claude Code renderer, stored answers so a
  retried event replays the same bytes.
- **#4** The reporter asks for hook answers and prints only answers whose shape it has checked.
- **#5** The worker process, with a job queue in Postgres.
- **#6** Live updates across processes with Postgres `LISTEN` / `NOTIFY`.
- **#7** Context managers annotated as generators (typing).
- **#8** Worker: job timeouts, lease renewal, claim ownership.
- **#9** Fixes from a backend review.
- **#10** The MCP endpoint at `/mcp`: authentication wrapper and tool registry.
- **#11** Panel: React Router and TanStack Query, no new features.
- **#12** Panel: Projects and Audit pages.

### Board, ledger, knowledge base, chat (2026-11-28)

- **#13 Board.** Tasks, leases with computed expiry, the lease sweep, briefs delivered in hook
  answers, tool grants, the `task_report` MCP tool, the Tasks pages.
- **#14 Agent ledger.** Append-only entries with server-stamped provenance, secret refusal,
  partitions per project, digests, the review queue, `beacon-log`, the ledger MCP tools.
- **#15 KB link.** SilverBullet and folder adapters, the poller, the `80-Agents/` writer with its
  write guard, ADR pages for accepted decisions, knowledge pointers at session start, `kb_search`.
- **#16 AI chat, actions and retrieval.** The chat loop over any OpenAI-compatible endpoint, read
  tools, nonce fences, the seven typed actions as proposals, per-action policies with the hard
  floor, the executor, chat summaries, embeddings and hybrid history search.

### Hardening and review fixes (2026-11-29, commits on `main`)

- Authentication: byte-safe constant-time comparisons, the Origin check, security headers, no
  public API docs.
- Ledger: exactly one verdict per proposal; the reader's audience pinned to its machine and
  chosen at enrollment; data derived from `lan-only` entries held back from `cloud` readers.
- Secrets: one scanner module, used on whole texts, with more shapes; credentials kept away from
  the model.
- Knowledge base: edits made in the knowledge base get their own trust level (`kb`); external
  writes commit page by page; a write-ahead marker lets Beacon recognise its own interrupted
  write.
- Chat: an approved proposal is never left stranded; a handler's refusal text is fenced.
- Races closed in verdicts, the lease sweep and the task list; ingest liveness and NUL handling
  fixed.
- Tests and CI: stronger guard tests, tests for housekeeping jobs and the reporter's fail-open
  contract, panel linting, per-test timeouts, dependency audits (report only).

### Machine agent and follow-ups (2026-11-30)

- **#17 Machine agent.** The gateway at `/api/agent/ws`, presence, dispatch with expiring
  actions, the per-machine switch, the `beacon-agent` program with its on-machine checks, the
  operator's `beacon-agent-dispatch` command, tests on Linux, macOS and Windows.
- **#18** Each project can set its own staleness threshold (API; 60 s to 7 days).
- **#19** The reporter keeps the tool's command or path in the last message after the tool
  finishes.
- **#20** Credential-shaped text in hook messages, transcript turns and tmux captures is
  redacted before it is stored, with a hand-run job for rows stored earlier.

### Panel, tracing, omp and replies (2026-12-02 to 2026-12-03)

- **#29 Dark panel**, then #34 (control borders at 3:1 contrast). **#30 LLM traces** with Phoenix as
  a compose profile, #36 (secrets masked in the stored text of a call) and #38 (Phoenix has its own
  database role and a separate admin password).
- **#31 to #37 Session events made readable**: a session message keeps up to 8000 characters,
  the panel shows prompts and final answers by default, and a failed tool call is paired with its
  start.
- **#41 omp sessions** report to Beacon through an extension ([`docs/omp.md`](docs/omp.md)).
- **#42** A task's result and the chat's answers are shown as Markdown (text only: no HTML, no
  links). **#44** The orchestrator describes how it works in the first person and truthfully.
- **#43 Replies to a session.** The operator answers from the session's page or from the task
  that holds it; the reply is delivered on the session's next hook. **#45, #46** An idle omp or
  Claude Code session is woken with one constant message, so the reply arrives within seconds
  ([`docs/board.md`](docs/board.md#replying-to-a-session)).

### KB sharing, phone panel and project-only sessions (2026-12-04 to 2026-12-06)

- **#49 Shared KB pages for delegates.** Pages a project opts in are imported, handed to a task as
  a knowledge pack and searchable on demand, for hosted and local models alike
  ([`docs/kb.md`](docs/kb.md)). **#50** The pack hands over whole chunks and matches a long brief by
  any of its words. **#51** The project's **Knowledge** tab shows what Beacon keeps.
- **#48** The image is published for amd64 and arm64 to the GitHub container registry.
- **#52 The panel on a phone.** Up to 860 px wide: a tab bar, session cards, tables as cards.
- **#53 Only sessions of a project are kept.** An event whose repository belongs to no project is
  answered with 204 and not stored; the repository is remembered in `seen_remotes` and offered under
  **Unassigned repos**. `GET /api/sessions` hides sessions without a project unless
  `?include_unlinked=true`. The migration deletes the sessions stored earlier without a project.
  The install command can carry another address than `BEACON_PUBLIC_URL` (an IP, say).

### Deployment groundwork already in

- The `worker` Compose service; the worker refuses to run against an older schema (#5, #8).
- `/api/health` reports the version, the database and when the worker was last seen.
- `docker/smoke-test.sh` starts the built image with Compose and checks it, in CI and locally.
- `.github/workflows/image.yml` publishes the image for amd64 and arm64 to the GitHub container
  registry after CI is green on `main`, and for version tags, so Compose can pull instead of build.
- `docker/backup.sh` and `docker/restore-test.sh` dump the database and prove the dump restores,
  `scripts/acceptance.sh` runs the automated acceptance items, and Compose rotates the logs
  ([`docs/operations.md`](docs/operations.md)). The smoke test runs all three.

## Next: merged but not yet connected

These are the gaps between what exists on `main` and what the panel can do with it.

| Gap | Today | To do |
|---|---|---|
| **Panel control for the agent** | A machine's agent switch is an API call (`PATCH /api/machines/{id}/agent`); actions are sent with `beacon-agent-dispatch` in the container. | A switch and an action list in the Machines page. |
| **Agent installer** | The agent is installed and run as a service by hand ([`agent/README.md`](agent/README.md)). | An installer and service files. |
| **Agent credential** | The agent logs in with the reporter's machine token. | A credential of its own. |
| **Agent housekeeping** | `agent_actions` rows are kept forever. | A retention job. |
| **Stale threshold in the panel** | A project's threshold is set through the API only. | An input in the project's settings. |

The known limits of the machine agent are listed in [`docs/agent.md`](docs/agent.md#known-limits).

## Planned

### Notifications

Today Beacon reaches you only through an open panel: the *needs you* count on the board and in
the browser tab's title. Planned, each channel off unless configured:

- **Web Push** from the panel, which needs HTTPS.
- **Telegram**, send-only: a notification links to the panel, and confirmations always happen
  in the panel, never in a chat app.
- **A generic webhook**, so anything else can be plugged in.

One piece is merged already: `ai/alerts.one_line_summary`, a one-line "why" from the fast model
for a notification. It never delays or blocks an alert.

### Adapters for other agent CLIs

Claude Code and omp ([`docs/omp.md`](docs/omp.md)) are wired: the reporter reports as `claude-code`
or `omp`. The ledger already takes entries from any agent through `beacon-log` and MCP.
Planned: adapters so sessions of further agent CLIs appear on the board, each with what its hook
system can support.

### Deployment and the release

- A changelog. A release workflow and the version number (`2.0.0`) are in; a version tag publishes
  the image and a GitHub release ([`docs/operations.md`](docs/operations.md#cut-a-release)).
- The manual part of the acceptance checklist, run once on the whole system against the running
  image, with a real model endpoint, a real knowledge base and real agent sessions. The release
  tag waits for it.

## Non-goals

Things Beacon v2 is not meant to do. Some of these are lessons from v1, whose scope drifted once.

- **No arbitrary shell**, from the AI, from a task brief or from the machine agent. Every way of
  acting on a session is a closed, typed list.
- **No autonomous mode.** Every write the AI asks for is a proposal under a per-action policy,
  `confirm` by default, and three actions can never be `auto`. An unattended mode would need its
  own decision.
- **No fallback between models.** A model that is down is shown as offline; Beacon never quietly
  asks another one.
- **No SSH from Beacon into machines**, and no inbound port on a machine. Machines connect out.
- **No approvals outside the panel.** A notification may link to the panel; it will not carry an
  Approve button.
- **No internet-facing service.** Beacon is built for a local network and one operator.
- **No multi-user or multi-tenant model.** One password, one owner.
- **No hardware.** The Raspberry Pi device of v1 is dropped; v2 is software only.
- **No voice assistant, no home automation.**
- **Not a community project.** The repository is published for reading; see
  [README, License and contributions](README.md#license-and-contributions).

## Open questions

- **A credential for the machine agent.** It reuses the reporter's machine token today. What
  should replace it?
- **Windows.** Whether the standard-library reporter works on native Windows is not verified.
  The agent offers no interactive sessions there, and stopping a headless run ends only its main
  process.
- **Which agent CLIs come first**, and how much each adapter can support (status only, or also
  briefs and digests).
- **The dark-only redesign** forces dark on people whose system is set to light. Accepted for
  now; it may be revisited.
- **Pages without a mock-up** (Machines, Projects, Audit, Settings, Login) get the new shell and
  tokens only. Some may need a design of their own first.
- **Defaults taken while building** the board, ledger, KB link and chat (budgets, TTLs, intervals)
  are still to be confirmed on a real run.

## Decision records

Code comments and docs cite decisions as `ADR-0xx` and build plans as `PLAN-0xx`. The records
themselves are kept in the author's private notes; this is what each one decided.

| Record | Decision |
|---|---|
| ADR-008 | The event a reporter posts and the hook-to-status mapping. A v1 decision that v2 keeps, so v1 reporters still work. |
| ADR-032 | v2 is a control room for agent sessions, rewritten in a new repository; it may act on sessions, but only through a closed vocabulary. |
| ADR-033 | The AI backend is any OpenAI-compatible endpoint. No fallback between models; never a refusal-removed model. |
| ADR-034 | The AI acts only through a closed, typed action vocabulary: reads run, writes become audited proposals. |
| ADR-035 | Machines are controlled by a per-machine agent over an outbound WebSocket. SSH from Beacon was rejected. |
| ADR-036 | Docker Compose with Postgres and pgvector. |
| ADR-037 | Every write action runs under a per-action policy (`auto` / `confirm` / `deny`, default `confirm`), with a hard floor for three actions. |
| ADR-038 | The Raspberry Pi device is dropped; v2 is software only. |
| ADR-039 | Panel login is one password, for one owner. |
| ADR-040 | Notification channels: Web Push, Telegram (send-only) and a webhook. Not implemented yet. |
| ADR-041 | The agent ledger: per project, append-only; agents propose, only a human accepts. |
| ADR-042 | Projects link to knowledge-base spaces; accepted decisions become ADR pages. |
| ADR-043 | Review reports and lists of open findings are kept out of the public repository; the repository gets the fix and its test. |
| ADR-044 | The panel redesign: dark only, gold as an accent. Implemented in the panel. |
| ADR-045 | Machine-agent safeguards: the machine re-checks and caps everything, and only a human dispatches for now. |
| ADR-046 | The stale threshold is per project, with the server setting as the default. |
| ADR-047 | Credential-shaped text in hook events is redacted on the server before it is stored. |

| Plan | Package |
|---|---|
| PLAN-003 | Board |
| PLAN-004 | The v2.0 master plan: shared contracts and build order |
| PLAN-005 | Foundations |
| PLAN-006 | Agent ledger |
| PLAN-007 | KB link |
| PLAN-008 | AI chat, actions and retrieval |
| PLAN-009 | Machine agent |
| PLAN-010 | Notifications and adapters |
| PLAN-011 | Deployment, acceptance and release |
| PLAN-012 | Panel redesign |
