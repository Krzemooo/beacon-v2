---
name: python-security-review
description: >
  Use when changing or reviewing anything that handles authentication, tokens, cookies, ingest,
  MCP, grants/authorization, KB fetching or file paths, outbound HTTP, AI tool calls/actions, SQL,
  secrets, or when asked for a "security review". Checklist-driven, Beacon-specific threat model.
---

# python-security-review

Rules: `.ai/rules/security.md`. This skill is the review procedure.

## Threat model in one paragraph

LAN service. Principals: **human** (password → signed cookie), **machine** (HMAC ingest token, one
enrolled machine), **MCP client** (machine token, optionally narrowed to a session), **AI executor**
(acts for the human under per-action policy). Untrusted data: anything a coding-agent session wrote
(events, transcripts, ledger entries), KB page bodies, model output, every request field, `Origin`.
Assets: panel access, ability to inject work into sessions (the hook response / task directives is a
**command channel into the user's agents**), machine tokens, transcripts (may contain secrets).

## Procedure

1. **Map the entry points touched** (routes, MCP tools, worker jobs, hooks, CLI) and for each name the
   principal and the trust of every input.
2. **Run the checklists below**; for each "no" write a finding with `path:line`, impact, fix.
3. **Write the negative test** for each fixed finding (skill `tdd-workflow`).
4. Output severity CRITICAL/HIGH/MEDIUM/LOW/INFO.

## Checklists

**AuthN/Z**
- [ ] Route/tool is covered by an auth dependency; unauthenticated test returns 401/403.
- [ ] Object-level check: ids are validated against the principal's scope/grants.
- [ ] Machine A cannot read/write machine B's sessions, tasks, leases, ledger.
- [ ] Throttling exists on login/enroll/token verification and is memory-bounded.
- [ ] `compare_digest` for every secret/MAC/hash comparison; no `==`.
- [ ] Failure responses are uniform (no account/machine existence oracle, no timing oracle).

**Tokens/cookies**
- [ ] Signature verified before payload parsed; versioned; expiry enforced with a clock injected in tests.
- [ ] Cookie flags `HttpOnly`/`SameSite`/`Secure`(TLS); CSRF defended on state changes; logout works.
- [ ] Key derivation separates purposes (cookie key ≠ ingest key).

**Input/output**
- [ ] Body size limited; strings/lists/JSON depth bounded; page sizes capped.
- [ ] Pydantic `extra="forbid"`; no mass assignment into ORM models.
- [ ] No secrets/hashes/internal paths in responses, logs, exceptions or audit rows.

**Injection**
- [ ] SQL: only bound parameters; identifiers from a whitelist.
- [ ] Paths: `resolve()` + `is_relative_to(root)`; symlink escape considered.
- [ ] Shell/subprocess: none, or list args + timeout + minimal env.
- [ ] YAML `safe_load`; no pickle/eval/exec; agent text is made inert before it is written to a KB
      page (`kb/sanitize.py`); the panel renders untrusted text as text, never as HTML.

**Outbound**
- [ ] URLs from config only, or validated (scheme, host, resolved IP not loopback/private/link-local);
      redirects limited; timeout + max response size.

**AI / prompt injection**
- [ ] Untrusted text fenced with a per-call nonce; whitelisted fields only.
- [ ] Tool args parsed with strict Pydantic models; unknown tool/action → rejected, not guessed.
- [ ] Policy (`auto`/`confirm`/`deny`) enforced in `executor`, default `confirm`, audited.
- [ ] No tool reads secrets/env/filesystem outside the data model; no tool returns raw rows.
- [ ] Output of the model is never used as code, SQL, path, URL or shell without validation.

**Supply chain / ops**
- [ ] New dependency justified, pinned via lock; `reporter/` stays stdlib-only.
- [ ] Container non-root, no secret in layers; shell scripts `set -euo pipefail` and quoted.
- [ ] Nothing environment-specific committed (hosts, IPs, e-mails, tokens).

## Quick scans

```bash
cd backend
uv run ruff check --select S,BLE,DTZ . --statistics   # bandit-style, blind-except, naive datetimes
rg -n "text\(f|execute\(f|\.format\(|%s.*execute" src          # SQL string building
rg -n "==\s*.*(secret|token|hash|digest|password)" src         # non-constant-time compares
rg -n "shell=True|os\.system|pickle|yaml\.load\(|eval\(|exec\(" src ../reporter
rg -n "create_task\(" src                                      # orphan tasks
rg -n "dangerouslySetInnerHTML|innerHTML|localStorage" ../frontend/src   # panel: raw HTML, stored secrets
rg -n "(\b10\.\d+\.\d+\.\d+|\b192\.168\.|\b172\.(1[6-9]|2\d|3[01])\.)" -g '!uv.lock' ..   # private IPs in repo
uv audit                                                       # known vulnerabilities in dependencies
```
