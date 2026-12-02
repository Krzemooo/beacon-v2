# LLM traces: seeing every model call (Arize Phoenix)

Beacon's AI chat, its alert one-liners and its embeddings all go through one OpenAI-compatible
endpoint, usually a model proxy such as LiteLLM. If that proxy exports its calls as
OpenTelemetry traces to an [Arize Phoenix](https://arize.com/docs/phoenix) server, you can see
each call: which model, how long, how many tokens, why it stopped, and (if you allow it) the
prompt and the answer. Beacon adds a read-only **Audit → LLM calls** tab that lists them.

Without the settings below nothing changes: no Phoenix, no extra traffic, no tab content. The
tab then says tracing is off.

Code: `backend/src/beacon/llm/` (the Phoenix client and the span reader), `api/llm.py` (the
endpoints), the panel's `views/audit/LlmCallsTab.tsx`. Setup files: the `tracing` profile in `compose.yaml`,
`docker/phoenix-db-init.sql` and `docker/phoenix-keys.sh`.

```mermaid
flowchart LR
  C[Beacon chat, jobs<br/>other clients] -->|OpenAI API| L[LiteLLM proxy]
  L -->|OTLP/HTTP spans<br/>export key| P[(Phoenix)]
  B[Beacon panel] -->|GET /api/llm/*| A[Beacon API]
  A -->|REST, read-only key| P
```

Phoenix is where you dig deeper (full traces, datasets, experiments, comparing models or
prompt versions); the Audit tab is the short list that sits next to the audit log, with a link to
the trace in Phoenix.

## Off unless configured (fail closed)

| Setting | Effect |
|---|---|
| none of the below | No Phoenix traffic at all. `GET /api/llm/status` answers `{"configured": false}`; the list and detail endpoints answer 409. |
| `BEACON_PHOENIX_URL` | The tab lists the calls Phoenix holds. |
| `+ BEACON_PHOENIX_API_KEY` | Sent as a bearer token (a Phoenix with login needs one). Use the read-only key from `docker/phoenix-keys.sh`. |
| `+ BEACON_PHOENIX_PROJECT` | The Phoenix project to read; default `default`. Set it to the project your proxy exports to. Beacon asks for it by name, so a name with a `/` in it is refused at start (Phoenix's REST API cannot reach such a project). |
| `+ BEACON_PHOENIX_BROWSE_URL` | Where a human opens Phoenix (it can differ from the address Beacon's containers use). Gives each call an "Open in Phoenix" link. |

Only `http://` and `https://` URLs are accepted. The key is never logged and never part of a
response.

## Quick start: Phoenix in the same compose file

Phoenix is an optional compose service (`profile: tracing`), so one file still starts
everything, and a plain `docker compose up -d` is unchanged.

1. Create the three secrets the profile needs: `docker/phoenix-keys.sh --init-secrets`. It writes
   whichever of these is not in `.env` yet (each one `openssl rand -hex 32`), never changes one
   that is set, and prints none of them:

   | Variable | What it is |
   |---|---|
   | `PHOENIX_SECRET` | Phoenix signs its login tokens with it. |
   | `PHOENIX_DB_PASSWORD` | The password of Phoenix's own Postgres role (next section). It goes into a URL, so keep to hex. |
   | `PHOENIX_ADMIN_PASSWORD` | The first password of the built-in admin (`admin@localhost`). |

   You can also set them by hand (avoid `$`: compose reads it). The profile refuses to start
   Phoenix when one is missing, when the admin password is Phoenix's own default (`admin`, which
   would let anyone on the network take the admin account) or the same as one of the other two,
   or when the database password has a character other than letters, digits, `.`, `_`, `~`, `-`.
2. Start it: `docker compose --profile tracing up -d`. First a one-shot service,
   `phoenix-db-init`, checks the secrets and prepares Phoenix's database role; then Phoenix
   starts. It uses Beacon's Postgres server in a schema of its own (`phoenix`), keeps traces for
   30 days (`PHOENIX_RETENTION_DAYS`), sends no usage data to Arize and asks for a login. The UI,
   the REST API and the trace collector are one port, `6006` (`PHOENIX_PORT`). If Phoenix does not
   start, `docker compose logs phoenix-db-init` says why.
3. Create the keys: `docker/phoenix-keys.sh`. It logs in as the built-in admin
   (`admin@localhost`, with `PHOENIX_ADMIN_PASSWORD`), creates a read-only user and a key for it,
   creates a key for exporting traces, and writes both into `.env` without printing them:
   `BEACON_PHOENIX_API_KEY` (Beacon reads with it) and `PHOENIX_EXPORT_API_KEY` (your proxy
   exports with it). Run it in your own terminal. Running it again **rotates** both keys: the
   old ones stop working, which is also how you replace a leaked one.
4. Tell Beacon where Phoenix is, in `.env`, then `docker compose up -d` to apply it:

   ```
   BEACON_PHOENIX_URL=http://phoenix:6006
   BEACON_PHOENIX_PROJECT=<the project your proxy exports to>
   BEACON_PHOENIX_BROWSE_URL=http://localhost:6006
   ```

5. Point the proxy at Phoenix (next section).

The first time you sign in to Phoenix's own page, it asks the built-in admin to choose a new
password (that is Phoenix's rule for a password that came from configuration). Put the new one
in `PHOENIX_ADMIN_PASSWORD` too: `docker/phoenix-keys.sh` logs in with it. The keys it made
keep working either way.

Phoenix on another machine works the same way without the profile: set `BEACON_PHOENIX_URL` to
its address and use keys you created there.

### Phoenix's database role

Phoenix does not connect as Beacon's database user (a superuser). `phoenix-db-init`
(`docker/phoenix-db-init.sql`) gives it a role of its own, `phoenix`: it can log in, owns the
`phoenix` schema and everything in it, and nothing more. It cannot read or change Beacon's
tables, create tables outside its schema, create schemas, roles or databases, or read password
hashes. The service runs before every start of the profile and changes nothing when all is in
place, except the role's password: change `PHOENIX_DB_PASSWORD` and run
`docker compose --profile tracing up -d` again to rotate it.

Phoenix finds its schema through the role's `search_path` instead of its
`PHOENIX_SQL_DATABASE_SCHEMA` setting. With that setting Phoenix creates its schema on every
start, which needs the right to create schemas in Beacon's whole database; the role does not
get that right.

### Moving an existing install to its own role

An install that ran the profile before this change has Phoenix's tables in the `phoenix` schema,
owned by Beacon's database user. To move it:

1. `docker/phoenix-keys.sh --init-secrets` (adds `PHOENIX_DB_PASSWORD` and, unless you set
   one, `PHOENIX_ADMIN_PASSWORD`; `PHOENIX_SECRET` stays).
2. `docker compose --profile tracing up -d`. `phoenix-db-init` creates the role and hands it the
   schema and everything in it; Phoenix restarts as that role and keeps its traces, projects,
   users and keys. The keys in `.env` keep working.
3. If the admin's password is not `PHOENIX_ADMIN_PASSWORD` (for example, it is still
   `PHOENIX_SECRET`, which the old setup used when no admin password was set), run
   `docker/phoenix-keys.sh --set-admin-password`. It signs in with the old password
   (`PHOENIX_SECRET`, or `PHOENIX_CURRENT_ADMIN_PASSWORD` if you set that in your shell) and
   changes it through Phoenix's API; run it again and it reports that there is nothing to do.
   Until the password matches, `docker/phoenix-keys.sh` cannot log in; nothing else depends on
   it. Phoenix answers `429` to logins for a while after several failed ones (restarting it
   clears that), so do not retry in a loop.

## Exporting from LiteLLM

LiteLLM is not part of this compose file. Its `arize_phoenix` callback sends one span per call.
With a recent LiteLLM (the OpenTelemetry v2 path, `LITELLM_OTEL_V2`):

```yaml
# config.yaml
litellm_settings:
  callbacks: ["arize_phoenix"]   # next to any callback you already use
```

```
# the proxy's environment
LITELLM_OTEL_V2=true
PHOENIX_COLLECTOR_HTTP_ENDPOINT=http://<phoenix host>:6006/v1/traces
PHOENIX_API_KEY=<PHOENIX_EXPORT_API_KEY from .env>
PHOENIX_PROJECT_NAME=<project name>
```

The proxy's Python environment needs the OpenTelemetry SDK and the OTLP/HTTP exporter
(`opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`, the same version as the
`opentelemetry-api` it already has). Phoenix must be reachable from the proxy: with compose
that means the published port, and a firewall rule if the proxy is on another network segment.

Check that it works end to end rather than trusting the log: make one call through the proxy and
look for a `chat <model>` span in Phoenix (or in Audit → LLM calls). An older LiteLLM release was
reported to drop spans from the proxy silently (BerriAI/litellm#27388, closed without a fix);
the OpenTelemetry v2 path in 1.109 delivered them.

## What the tab shows, and what it never shows

The list is metadata only: time, the model the client asked for, the upstream model, how long it
took, tokens in and out, why it stopped, which route and which client address called. Opening a
row asks for that one call and shows the prompt and the answer as plain text, clipped to 8,000
characters each; text from sessions, repositories and models is data, never markup.

Whether a prompt and answer exist at all is decided where the span is made: LiteLLM records no
message content unless you set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` (for
example `span_only`). Without it the tab shows the metadata and says no content was captured.

## Privacy

A trace holds what the model was shown. For Beacon's chat that includes session text and, with
`BEACON_AI_LEDGER_AUDIENCE=lan`, ledger entries marked `lan-only` or `private`. That setting is only
safe because every model behind the endpoint runs on your network, and the same reasoning applies
to the trace store:

- **Keep Phoenix on your network**, behind its login, and keep its keys private.
- **With a hosted model, leave content capture off** (`no_content`, the default) or redact before
  export. Never send traces with content to a service you do not run.
- **The panel masks secrets.** The call detail passes every prompt, answer and tool argument
  through the same scanner as the session events; a key or `password=...` shows as
  `[withheld: possible secret]`. Phoenix keeps the original, so the privacy rules above still apply.
  A call with a very large amount of text is masked up to a limit and the messages after it are
  not shown (Phoenix has them).
- Traces are deleted after `PHOENIX_RETENTION_DAYS` (30). Shorten it if you can.
- Beacon never writes to Phoenix: its key is a viewer's, which can list and read but not
  change or delete.

## Resources and limits

- Phoenix idles at about 470 MiB of memory, more than the rest of the compose stack together,
  and its image is about 1.4 GB. It runs on arm64 and amd64.
- It shares Beacon's Postgres server and database, as its own role (`phoenix`). That role cannot
  read or change Beacon's tables or create roles or databases. It can still connect to Beacon's
  database, and Postgres has no permission for what comes with that: it can `LISTEN` on Beacon's
  live-update channel, whose messages carry session summaries; `NOTIFY` on Beacon's channels,
  which puts made-up live updates in open panels and closes machine agents' connections; and
  hold the advisory locks Beacon's ledger and AI chat take. A fully separate Phoenix needs a
  database of its own, a possible later step.
- A very high trace volume would compete with Beacon for that server; the alternative is a
  Phoenix of its own (leave the profile off and set `BEACON_PHOENIX_URL`), or SQLite on a volume.
- The image tag is pinned (`22.1.0`). Move it on purpose: a new Phoenix version migrates its
  schema, so back up the database first.
- Phoenix is under the Elastic License 2.0: free to self-host and to use, not to offer as a
  managed service. Beacon only talks to it over HTTP and does not ship it.
- The panel does not poll: open the tab again, or use its refresh, to see newer calls.

## API

All need a panel login. See the OpenAPI schema (`/openapi.json`) for the exact models.

| Endpoint | Answer |
|---|---|
| `GET /api/llm/status` | `configured`, `reachable`, a `detail` (why it is unreachable, or that the project has no calls yet), the project and the browse URL. 200 even when off. |
| `GET /api/llm/calls?limit=&cursor=` | One page of calls, newest first, and `next_cursor`. 409 when off; 422 for a cursor Phoenix rejects; 502 when Phoenix does not answer. |
| `GET /api/llm/calls/{span_id}` | One call with its prompt and answer text (when captured), secrets masked. 409 when off; 422 for an id that is not 16 hex characters; 404 for an unknown call; 502 when Phoenix does not answer. |
