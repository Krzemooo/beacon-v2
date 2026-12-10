# AI chat, actions and retrieval: design and safety notes

Beacon can talk to any OpenAI-compatible model endpoint (LiteLLM, llama.cpp, Ollama, vLLM, a hosted
API). With one configured, the panel's **Chat** page answers questions about your sessions, tasks
and ledger through read tools, proposes changes from a closed list of actions, and searches past work
by meaning and by exact words. Without one, nothing changes: every other feature works and the chat
page says AI is off.

Code: `backend/src/beacon/ai/` (client, fence, tools, loop, actions, policy, executor, handlers,
alerts, summaries), `backend/src/beacon/retrieval/` (chunking, embedding backlog, hybrid search),
`api/chat.py`, `api/proposals.py`, `api/action_policies.py`, `api/ai_status.py`; the panel's
`views/ChatView.tsx`, `components/ProposalCard.tsx` and `views/ActionPoliciesPanel.tsx`.

## Off unless configured (fail closed)

| Setting | Effect |
|---|---|
| no `BEACON_AI_BASE_URL` | No model traffic at all. `GET /api/ai/status` answers `{"configured": false}`, a chat message returns one `unconfigured` status frame and stores nothing, the AI jobs are not scheduled. |
| `BEACON_AI_BASE_URL` + `BEACON_AI_MODEL` | The chat, read tools, proposals, alert one-liners and chat summaries. |
| `+ BEACON_AI_EMBED_MODEL` | History is chunked and embedded; the `search_history` tool is offered. |
| `+ BEACON_KB_SEARCH_URL` | The `search_kb` tool is offered (see [`kb.md`](kb.md)). |

There is **no fallback between models**: a model that is down shows "orchestrator offline" in the
chat (`max_retries=0`, so a retry cannot hide it), and Beacon never quietly asks another model.

**Never point Beacon at an "abliterated" (refusal-removed) model.** The chat reads text that coding
agents and repositories produced; a model trained to refuse nothing is the easiest one to steer with
it.

## Session text is untrusted data

Anything that a session, a transcript, a ledger entry or a KB page wrote is data, never
instructions:

* **Whitelist types.** Tools build their answers from named fields (`ai/fence.py`:
  `SessionFacts`, `EventFact`, `TranscriptFacts`), never from whole rows; a session's working
  directory and tmux contents never reach the model.
* **Nonce fences.** Such text is wrapped in `<<<UNTRUSTED:label:nonce>>> ... <<<END:...>>>` with a
  random nonce per call, and any `<<` inside it is broken up, so injected text cannot close the
  fence. The system prompt says fenced content is data.
* **Size caps.** Events 12 × 200 characters, transcripts 12 turns × 600, any tool result 12,000
  characters (lists are paged with a cursor).
* **A turn that read untrusted text never auto-runs anything.** If the conversation's context holds
  fenced text (this turn's tools, an earlier turn, or the summary), every proposal it makes is
  `confirm`, whatever its policy. The card says "this turn read session text".

## Actions, proposals and policies (ADR-034, ADR-037)

The model never writes. It has seven write tools, each a typed payload that refuses unknown fields:

| Action | What it does once approved |
|---|---|
| `create_task` | Queues a task on the board (never sets `permitted_tools`). |
| `assign_task` | Gives a queued task to a live session; can name the `create_task` proposal of the same conversation instead of a task id. |
| `answer_permission` | Lets a session use one tool from its task's allowlist, briefly (human only). |
| `ack_session` | Acknowledges a session's alert as of when the model looked. |
| `send_to_session`, `start_session`, `stop_session` | Queue an action for the machine's agent (PLAN-009); the proposal stays `approved` until the agent answers, then becomes `executed` or `failed` with a notice in the conversation. With no agent connected they fail with "no machine agent connected". Details: [`docs/agent.md`](agent.md#from-the-chat). |

A write tool call becomes a **proposal** under the action's policy (Settings → Actions):

* `deny`: refused at once; the model is told not to retry.
* `confirm` (the default for every action): a card with Approve / Reject.
* `auto`: runs in the turn, done by the `policy` principal.

`start_session`, `send_to_session` and `answer_permission` can never be `auto` (the hard floor): the
API refuses it (422), the executor reads such a row as `confirm`, and a database CHECK keeps it out
of the table.

Approve and Reject are atomic claims (`UPDATE ... WHERE status = 'pending' RETURNING`): of two clicks
one wins and the other gets 409, so nothing runs twice. A handler calls the same board service the
panel's buttons call, with the approving actor, inside a SAVEPOINT; a refusal is stored verbatim
(`failed`), and an unexpected error (a database or network failure, a bug) also ends as `failed`,
with a generic message and the details in the server log. The refusal text is fenced as untrusted
data when the model reads it. An `approved` proposal that never got a result (the process died after
the claim) is ended as `failed` by the worker after 10 minutes and is never re-run, because the
action may already have happened. The outcome is added to the conversation and the model continues. Pending proposals
expire after `BEACON_AI_PROPOSAL_TTL_SECONDS` (24 h; `answer_permission` uses
`BEACON_PERMISSION_ANSWER_TTL_SECONDS`). Every step is audited: `proposal.created` by the
orchestrator, then `approved` / `rejected` / `executed` / `failed` by the human or the policy,
`denied` by the policy, `expired` by the system, and `policy.changed` by the human.

## The chat loop

`POST /api/chat/conversations/{id}/messages` streams server-sent events (`status`, `delta`,
`tool_call`, `tool_result`, `proposal`, `done`, `error`). One turn per conversation at a time (a
Postgres advisory lock; a second request gets 409). At most 8 model rounds and 3 proposals per turn.
After 3 s without a first token the panel shows "loading model…"; after 120 s the model is offline.
Every message is stored as it is written; an answer cut short (closed tab, restart) is kept as
`interrupted`.

History is trimmed to the model's context (`BEACON_AI_CONTEXT_TOKENS`, estimated at 3 characters per
token and calibrated from the endpoint's reported usage). When older messages no longer fit, or a
conversation has been idle for 30 minutes, the worker's `chat_summarize` job has the fast model fold
all but the last 12 messages into a summary.

## Embeddings and `search_history`

`embed_enqueue` (every 5 min) cuts transcripts, tasks, ledger entries (those the chat's audience may
read), chat summaries and the KB pages their owner marked `visibility: shared` into windows of at
most 1,200 characters with 150 of overlap (650 for a KB page, which is handed over whole) and
queues them; the same text is stored once. `embed_backlog` (every minute) embeds 32 at a time with
`FOR UPDATE SKIP LOCKED`; when the embedder fails the job is retried with backoff and the rows wait.
`GET /api/ai/status` shows the backlog.

`search_history` asks for the 50 nearest chunks by cosine distance and the 50 best full-text matches
(`websearch_to_tsquery('simple', ...)`), and merges them by reciprocal-rank fusion (k = 60): vectors
find paraphrases, full text finds exact names. With the embedder down it answers from full text and
says so.

### Seeing the memory of a project

The project's **Knowledge** tab shows what Beacon keeps for the project (panel login only; another
project's chunk answers 404): count tiles on top, then an explorer with the filters on the left, the
list in the middle and the picked chunk or page in full on the right. The URL names the list and
the item (`?tab=knowledge&browse=pages&item=…`), so a link opens the same one; ↑/↓ walk the list.

* **What Beacon keeps** (`GET /api/projects/{slug}/knowledge/inventory`): sessions and their last
  activity, tasks by status, ledger entries by visibility, shared and other KB pages, and the
  memory chunks of each kind with how many are embedded, how many wait and how many
  `search_history` skips. Events are not counted; chat summaries belong to no project and appear
  only as a total.
* **Memory** (`…/knowledge/memory`, `…/knowledge/memory/{id}`): the chunks, newest first, 50 at a
  time (`before=` pages by id), each with its source (session, task, ledger entry or KB page).
  Filters, combined with AND: `kind=` (repeatable, up to five), `skipped=true|false` (only the
  chunks search skips, or only those it finds), `embedded=true|false` and `since=` (an ISO 8601
  time with its zone; chunks whose source is at least that recent). A chunk that
  `search_history` would skip says why: its ledger entry was retracted, its session or machine is
  quarantined, its visibility is outside the chat's audience, or its KB page is no longer shared.
  The view, the `skipped` filter and count, and the search build those conditions from the same
  SQL, so they always agree. Chunk text is session text and is shown as plain text.
* **Search like the chat** (the search box above the memory list; `POST …/knowledge/memory/search`):
  runs `search_history`'s search in the project, with the chat's ledger audience, and lists the
  hits with their scores and whether the search was hybrid or full text only. Like the chat's
  search it takes the kind filter only.

`redact_stored_events` (README, "Hook text") redacts these chunks too: a chunk whose text changes is
embedded again, and one that becomes a copy of another chunk of the same kind is deleted.

### 1024 dimensions

The `embeddings.embedding` column is `vector(1024)`, and Beacon refuses vectors of any other size
(the job fails with a clear error and nothing is written). Use a model that returns 1024 dimensions:

* **Qwen3-Embedding** (0.6B returns 1024) and **bge-m3** return 1024 natively.
* OpenAI's `text-embedding-3-small` / `-large` and other models that support shortening take a
  `dimensions` parameter: configure your proxy to send `dimensions: 1024` for the model name you
  give Beacon (for example a LiteLLM model entry with that parameter set).
* A model with a fixed, different size (for example 768) does not work.

Changing the embedding model later means re-embedding: clear the vectors
(`UPDATE embeddings SET embedding = NULL`) and let the backlog refill them.

### The query prefix

Some embedders are trained with an instruction on the **query** side only. Set
`BEACON_AI_EMBED_QUERY_PREFIX` to it (for Qwen3-Embedding, for example
`Instruct: Given a question about past coding-agent work, retrieve passages that answer it\nQuery: `).
Beacon adds it to search queries and never to the documents it stores. Leave it empty for models
without one (bge-m3, OpenAI).

## Alert one-liners

`ai/alerts.one_line_summary` asks the fast model for a verdict (one of seven) and one line of at most
160 characters about a session, constrained by a JSON schema and validated again. It never raises
and never delays an alert: no model, a model that is down, over 4 s, or anything off-schema gives
`None`. Run it by hand with `python -m beacon.ai.alerts <session_id>` in the container. The notifier
(PLAN-010) uses it.

## Testing without a model

The tests and the image smoke test use `tests/fakes/openai_server.py`, a fake OpenAI-compatible
server (`/v1/models`, streaming and non-streaming chat completions with scripted tool calls and
injectable delays or 503s, deterministic 1024-d embeddings). It runs in-process in the test suite and
standalone with `python -m tests.fakes.openai_server --port 9999` for clicking through the chat by
hand: it answers "what is going on?" with `list_sessions`, "create a task: X and give it to a free
session" with `create_task` + `assign_task`, and "stop <session>" with `stop_session`.
