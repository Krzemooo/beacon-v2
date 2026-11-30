---
paths:
  - "backend/src/**"
  - "reporter/**"
  - "docker/**"
  - "Dockerfile"
  - "compose.yaml"
  - ".github/**"
---

# Security Rules

Threat model (from `docs/roadmap.md`): a LAN service; machines report hook events with HMAC tokens;
humans use a password-protected panel; an AI chat can propose actions; **everything a coding-agent
session produced is attacker-controlled text** (it may have read a malicious web page or repo).

## Invariants

1. **Fail closed.** Missing/blank secret, unconfigured auth, AI or integration → feature *off*. No
   default credentials, no "if not configured, allow".
2. **Authenticate by default.** Routers carry the auth dependency; a public route is an explicit,
   tested exception with a comment explaining why.
3. **Authorize the object, not just the caller.** Every `GET /x/{id}` / mutation checks that the
   caller (user, machine principal, MCP client, AI action) may touch *that* id (project grants,
   machine scope). IDs from the path/body are never trusted.
4. **Session text is data, never instructions.** Anything from sessions, transcripts, ledger entries
   or KB pages that reaches a model is fenced and labelled as untrusted (`ai/fence.py`); the action
   vocabulary is closed and typed; no arbitrary shell, no model-chosen URLs/paths without validation;
   `confirm`/`deny` policy is enforced in the executor, not in the prompt.
5. **Nothing environment-specific in the repo** (public repo): no hostnames, IPs (other than
   `127.0.0.1`/`0.0.0.0`/documentation ranges), e-mails, usernames, tokens, example secrets that look
   real. Config via `BEACON_*`. The `.ai/hooks/guard-public-repo.sh` hook enforces it on edits.

6. **Vulnerabilities are not published.** Open findings, known gaps and exploit steps are not written
   into the repo (rules, docs, comments, commit or PR text); they go to the KB. A rule that the code
   does not meet yet is stated as the target, without a list of where it fails.

## Code-level checklist

- **Secrets:** `SecretStr`; compare through `auth/compare.py::constant_time_equals` (a bytes-safe
  `hmac.compare_digest` that never 500s on hostile input), never with `==`; generate with
  `secrets.token_urlsafe`; hash passwords with a memory-hard KDF (scrypt, `auth/passwords.py`) with
  a salt and constant-time verify; never log, echo in errors, put in URLs or return in responses.
- **Tokens:** HMAC over a canonical, versioned string; include expiry and scope; verify signature
  *before* parsing the payload; reject unknown versions; rotate by key id.
- **Cookies/sessions:** `HttpOnly`, `Secure` (when behind TLS), `SameSite=Lax|Strict`; state-changing
  requests are CSRF-protected (SameSite + the Origin check in `security.py`); logout invalidates
  the session server-side (target).
- **Brute force:** throttle login/enroll/token endpoints per client and per account with a bounded
  in-memory or DB structure (no unbounded dict keyed by attacker input).
- **Input size:** body size limit before parsing (`limits.py`, `test_body_limit.py`), `max_length` on
  every string, list and page-size parameter, depth/size limits on JSON stored from clients.
- **SQL:** SQLAlchemy expressions or `text()` with bound `:params`; never f-string/`%` into SQL, including
  `ORDER BY`/column names (whitelist them).
- **Outbound HTTP (KB, AI endpoint, webhooks):** URL from config only; if any part comes from data,
  validate scheme (https/http), resolve and reject loopback/link-local/metadata/private ranges unless
  explicitly configured, no redirects to other hosts, timeouts and response size caps.
- **Files/paths:** resolve then check `is_relative_to(root)`; reject absolute paths, `..`, NUL, symlinks
  escaping the root (`kb/paths.py` is the reference); never `open()` a client-supplied path directly.
- **Deserialization:** `yaml.safe_load` only; no `pickle`, `eval`, `exec`, `subprocess(shell=True)`,
  `os.system`; if a subprocess is unavoidable: argument list, absolute binary, minimal env, timeout.
- **Hook text:** the ingest stores an event's message, transcript turns and tmux capture only after
  `ingest/redaction.py`, which never refuses an event; a new free-text field from reporters goes
  through it too.
- **Errors:** return generic messages to clients; log details server-side; stack traces never in
  responses; auth failures do not reveal whether an account/machine exists.
- **Logging/audit:** security-relevant actions (login, enroll, token use, grant change, action
  confirm/deny, quarantine) write an audit row (`audit.py`) with actor + target and no secret.
- **Headers:** CSP, `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`/`frame-ancestors`
  on the SPA; no wildcard CORS with credentials.
- **Dependencies:** pinned by `uv.lock` and `package-lock.json`. Change them with `uv add` /
  `uv remove` (in `backend/`) or `npm install --save-exact` (in `frontend/`), never by editing a
  lock file; CI installs with `uv sync --frozen` and `npm ci`. No new dependency without a reason
  in the PR (supply-chain surface, "stdlib-only" for `reporter/`).
- **Containers/scripts:** non-root user, no secrets in image layers or build args, `set -euo pipefail`
  in shell, quote every variable, no `curl | sh`.

## Static tooling (not in CI; run by hand, propose adding)

- `uv run ruff check --select S,BLE,DTZ .` in `backend/`: bandit-style checks, blind `except`, naive
  datetimes. These rule sets are not in the `select` of `pyproject.toml`; add them incrementally.
- `uv audit` (in `backend/`) and `npm audit` (in `frontend/`): known vulnerabilities in dependencies.
- `semgrep --config p/python --config p/owasp-top-ten` and `gitleaks detect`, where installed.
