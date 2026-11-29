# Agents — Routing and Precedence

Canonical definitions live in `.ai/agents/`; `.claude/agents` is a symlink to it. Edit only here.

## Routing

| Task | Agent | Companion skill / gate |
|---|---|---|
| Implement an approved backend change | `backend-implementer` | `tdd-workflow`, `add-endpoint`, `async-sqlalchemy-patterns`, `verify-before-complete` |
| Schema change | `migration-writer` | `add-migration` (after the model edit) |
| Close test gaps / characterise before refactor | `test-writer` | `tdd-workflow`, `rules/testing.md` |
| Pre-merge review (any non-trivial PR) | `python-reviewer` | `python-clean-code` |
| Auth, tokens, ingest, MCP, KB fetch/paths, AI actions, Docker/shell | `security-reviewer` | `python-security-review` (run together with `python-reviewer`) |
| Race / transaction / state-machine hunt | `logic-reviewer` | `async-sqlalchemy-patterns` |
| Test-suite audit | `test-auditor` | `rules/testing.md` |
| Whole-repo audit | all four reviewers in parallel | `code-audit`, command `/audit` |

## Which model

The `model:` in an agent's front matter is only its default. Choose the model and effort for each
task from its difficulty (`rules/model-selection.md`): Haiku for mechanical work, Sonnet for
scoped implementation, Opus for review and design-bearing work, Fable only when Opus at high effort
fell short. Reviewers of auth, tokens, ingest, KB visibility and AI actions start at Opus.

## Precedence

- Process skills beat agent defaults: `tdd-workflow` (test first), `verify-before-complete` (evidence
  before "done"), `brainstorming` (design before non-trivial code).
- `rules/constitution.md` beats everything; the specific rule files beat general advice.
- Reviewers are **read-only**; implementers/test-writers edit only the files they were given.

## Operational notes

- One writer per file at a time; run reviewers in parallel, implementers sequentially unless their
  file sets are disjoint.
- Prompts are self-contained: goal, files, constraints, acceptance check, "read-only" where it applies.
- Subagents start blank: point them at `CLAUDE.md` and the specific `.ai/rules` they need.
