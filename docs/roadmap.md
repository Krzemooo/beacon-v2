# Roadmap

Beacon v2.0 ships as **one release**. The work is split into packages so each can be built, reviewed
and checked on a running container on its own, but nothing is announced until all of them are in.

| Package | Deliverable | State |
|---|---|---|
| **Foundations** | Schema, machine identity and audit log, projects and repository mapping, background worker and live updates across processes, hook answers, MCP endpoint, routed panel with Projects and Audit pages | Merged |
| **Board** | Tasks and assignments (leases); work handed to a session through the hook response at `Stop` / `SessionStart` | Merged |
| **Agent ledger** | A per-project, append-only record of what agents found and decided, for agents of any vendor: REST, `beacon-log` CLI and MCP tools, budgeted digests at session start, human review of proposals ([`ledger.md`](ledger.md)) | Merged |
| **KB link** | Connect a project to a knowledge base: show, search and link its pages | Merged |
| **AI chat, actions and retrieval** | Chat with streaming answers; the AI reads sessions, transcripts and tasks through typed tools; proposals with per-action policy (`auto` / `confirm` / `deny`) and confirmation cards; embeddings of history in pgvector ([`ai.md`](ai.md)) | Merged |
| **Machine agent** | `beacon-agent` on each machine (outbound WebSocket): list, start, stop and send input to sessions ([`agent.md`](agent.md)) | Merged; off by default, no panel control or installer yet |
| **Notifications and adapters** | Web Push, Telegram, webhook; adapters for other agent CLIs | Planned |
| **Deployment** | Packaging, upgrade path and operator documentation for the release | Planned |

Already shipped before Foundations: the skeleton (FastAPI, Postgres + pgvector,
Alembic, a panel served by the backend, CI with an image smoke test) and aggregation (machines report
Claude Code hook events; a live board with status, staleness and acknowledge; password login;
one-command enrollment).

## Principles

- **Works without AI.** The board and alerts never depend on a model being reachable.
- **Fail closed.** Unconfigured auth, AI or integrations are *off*, never open.
- **Two status axes.** A session's status (what the process is doing, derived from hooks) and a
  task's status (how the work is going, chosen) are never merged.
- **Session text is untrusted.** Anything a session produced is data, never instructions, when it
  reaches a model; the action vocabulary is closed and typed, with no arbitrary shell.
- **Nothing environment-specific in the repo.** Addresses, names and secrets come from
  configuration.
