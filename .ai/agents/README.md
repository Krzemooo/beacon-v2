# Agents — Routing and Precedence

Canonical definitions live in `.ai/agents/`; `.claude/agents` is a symlink to it. Edit only here.

## Routing

| Task | Agent | Companion skill / gate |
|---|---|---|
| Implement an approved backend change | `backend-implementer` | `tdd-workflow`, `add-endpoint`, `async-sqlalchemy-patterns`, `verify-before-complete` |
| Schema change | `migration-writer` | `add-migration` (after the model edit) |
| Close test gaps / characterise before refactor | `test-writer` | `tdd-workflow`, `rules/testing.md` |
| Pre-merge review (any non-trivial PR) | `python-reviewer` | `python-clean-code` |
| Implement a panel change (`frontend/`) | the main session (no dedicated agent) | `rules/frontend.md`, `tdd-workflow`, then `frontend-reviewer` |
| Pre-merge review of a panel change | `frontend-reviewer` | `rules/frontend.md` |
| Auth, tokens, ingest, MCP, KB fetch/paths, AI actions, Docker/shell | `security-reviewer` | `python-security-review` (run together with `python-reviewer`) |
| Race / transaction / state-machine hunt | `logic-reviewer` | `async-sqlalchemy-patterns` |
| Test-suite audit | `test-auditor` | `rules/testing.md` |
| Whole-repo audit | `security-reviewer`, `logic-reviewer`, `python-reviewer`, `test-auditor` in parallel, plus `frontend-reviewer` when the panel is in scope | `code-audit`, command `/audit` |

## Which model

The `model:` in an agent's front matter is only its default. Choose the model and effort for each
task from its difficulty (`rules/model-selection.md`): Haiku for mechanical work, Sonnet for
scoped implementation, Opus for review and design-bearing work. **Fable only when the owner asks
for it** for that task; if Opus at its highest effort falls short, say so and offer Fable instead
of starting it. Reviewers of auth, tokens, ingest, KB visibility and AI actions start at Opus.

## Precedence

- Process skills beat agent defaults: `tdd-workflow` (test first), `verify-before-complete` (evidence
  before "done"), `brainstorming` (design before non-trivial code).
- `rules/constitution.md` beats everything; the specific rule files beat general advice.
- Reviewers and the test auditor are **read-only**. They keep `Bash` for `git diff`/`git log`, `rg`,
  `ruff check`, `mypy`, `npm run typecheck` and collecting tests; never for a formatter, `--fix`, a
  write or a commit. Implementers and the test writer edit only the files they were given.

## Operational notes

- One writer per file at a time; run reviewers in parallel, implementers sequentially unless their
  file sets are disjoint.
- Prompts are self-contained: goal, files, constraints, acceptance check, "read-only" where it applies.
- Subagents start blank: point them at `CLAUDE.md` and the specific `.ai/rules` they need.
