# Roadmap

Each phase is useful on its own and is accepted on a running container, not only on a green test
suite.

| Phase | Deliverable |
|---|---|
| **0. Skeleton** ✅ | uv project, FastAPI `/api/health`, Postgres + pgvector in Compose, Alembic, panel shell served by the backend, CI including an image smoke test |
| **1. Aggregation** ✅ | Machines report Claude Code hook events; sessions and their status (`idle` / `working` / `waiting` / `error` / `done`) on a live board; staleness; acknowledge; password login; one-command machine enrollment |
| **2. Board** | Tasks and assignments (leases); work handed to a session through the hook response at `Stop` / `SessionStart` |
| **3. Chat, read-only** | Chat page with streaming answers; the AI reads sessions, transcripts and tasks through typed tools |
| **4. Chat with actions** | Proposals, per-action policy (`auto` / `confirm` / `deny`), confirmation cards, audit log |
| **5. Machine agent** | `beacon-agent` on each machine (outbound WebSocket): list, start, stop and send input to sessions |
| **6. Retrieval** | Embeddings of session history and task results in pgvector; optional external search tool |
| **7. Notifications & more** | Web Push, Telegram, webhook; adapters for other agent CLIs |

## Principles

- **Works without AI.** The board and alerts never depend on a model being reachable.
- **Fail closed.** Unconfigured auth, AI or integrations are *off*, never open.
- **Two status axes.** A session's status (what the process is doing, derived from hooks) and a
  task's status (how the work is going, chosen) are never merged.
- **Session text is untrusted.** Anything a session produced is data, never instructions, when it
  reaches a model; the action vocabulary is closed and typed, with no arbitrary shell.
- **Nothing environment-specific in the repo.** Addresses, names and secrets come from
  configuration.
