# `.ai` — Vendor-Neutral AI Context

Canonical home of everything an AI assistant needs to work well in Beacon: rules, skills, agents,
commands, hooks and settings. Tool-specific folders (`.claude/`) are symlinks into here
(see `mapping/legacy-path-map.md`). `CLAUDE.md` at the root stays the short entry point.

## Layout

| Path | What | Loaded |
|---|---|---|
| `rules/` | Non-negotiables and conventions (constitution, Python style, async/FastAPI/SQLAlchemy, the React/TypeScript panel, security, testing, audit lessons, model selection) | automatically; scoped rules via `paths:` front matter |
| `skills/<name>/SKILL.md` | Step-by-step workflows (+ optional `references/`) | on demand, by `description` |
| `agents/` | Subagent roles (reviewers are read-only) and `README.md` routing | when spawned |
| `commands/` | Slash commands: `/check`, `/check-frontend`, `/api-sync`, `/review`, `/audit`, `/new-migration`, `/new-endpoint`, `/explain-python` | when invoked |
| `hooks/` | Shell guardrails wired up in `settings/` | automatically |
| `settings/claude.settings.json` | Permissions and hook wiring | automatically |
| `context/architecture.md` | Module map, runtime shape, commands | read when orienting |
| `mapping/` | How legacy tool paths map to `.ai/` | reference |
| `audits/` | Local scratch for a report that could not reach the KB; git-ignored | never committed |

## Hooks

| Hook | Event | Effect |
|---|---|---|
| `session-start.sh` | SessionStart | injects branch, gates and the check command |
| `protect-files.sh` | PreToolUse Edit/Write | blocks `.env`, lock files, generated OpenAPI/TS schema |
| `guard-bash.sh` | PreToolUse Bash | blocks `--no-verify`, force push, reading `.env`, `curl \| sh` |
| `python-format.sh` | PostToolUse Edit/Write | sorts imports and formats the file with ruff, feeds the remaining `ruff check` errors back |
| `guard-public-repo.sh` | PostToolUse Edit/Write | flags private IPs, e-mails, token shapes, internal hostnames in the text just written (public repo) |
| `stop-lint.sh` | Stop | refuses to finish while changed Python files fail ruff or changed panel files fail `tsc` (once, no loop) |

Hooks need `jq` and `uv` on the PATH (and `npm` for the panel type check, which is skipped without
`frontend/node_modules`). Exit code 2 = block / report to the model. Try one by piping sample JSON
into it: `echo '{"tool_input":{"command":"cat .env"}}' | .ai/hooks/guard-bash.sh; echo $?`.

## Model use

Delegated work picks its model per task, not per agent type: Haiku for mechanical work, Sonnet for
scoped implementation, Opus for review and design-bearing work (`rules/model-selection.md`).
**Fable agents only when the owner asks for Fable** for that task. Without such a request the
established tiers apply, and a task that Opus cannot settle is reported with an offer of Fable, not
handed to it.

## Maintenance

- English only. Keep content aligned with the code; update `.ai/` in the same change as the structure
  it describes (skill `update-docs`).
- A recurring audit/review finding becomes a line in `rules/audit-lessons.md`. The reports
  themselves go to the KB, not the repo (the repository is public).
- Loosening a rule in `rules/constitution.md` needs the owner's explicit approval.
