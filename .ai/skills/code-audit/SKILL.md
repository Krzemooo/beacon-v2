---
name: code-audit
description: >
  Use when asked to audit the repository (or a slice of it): "analyse the repo", "audit the code",
  "security/logic/clean-code/test-coverage review", or before a release. Runs the read-only
  reviewers in parallel (security, logic, Python style, test coverage, and the panel when it is in
  scope), merges their findings into one ranked report and turns recurring problems into rules. Not
  for single-PR review (use python-reviewer / security-reviewer / frontend-reviewer).
---

# code-audit

## Steps

1. **Scope**: whole repo or named paths. Read `CLAUDE.md`, `docs/roadmap.md`, `context/architecture.md`.
2. **Fan out the read-only agents in one batch** (no overlapping writes — they edit nothing):

   | Agent | Finding prefix | Focus |
   |---|---|---|
   | `security-reviewer` | `SEC-n` | `skills/python-security-review` checklist, public-repo leaks |
   | `logic-reviewer` | `LOG-n` | races, transactions, state machines, async pitfalls, migrations drift |
   | `python-reviewer` | `PY-n` | typing, layering, size, errors, idioms, duplication |
   | `test-auditor` | `TST-n` | module→test map, untested branches, weak assertions, CI gaps |
   | `frontend-reviewer` | `FE-n` | only when the scope includes `frontend/`: contract drift, server state, effects, accessibility, missing states |

   Models (see `rules/model-selection.md`): `security-reviewer`, `logic-reviewer` and
   `python-reviewer` start on Opus at `high` effort, `test-auditor` and `frontend-reviewer` on Sonnet
   at `high`. If a slice stays unresolved on Opus at `max`, say so in the report and offer Fable to
   the owner; do not start it unasked. Do not downgrade the security reviewer.

   Give each: scope, the repo rules to read first, "read-only", evidence format (`path:line`, why,
   fix), and a ≤1800-word cap with a "patterns worth codifying" section.
3. **Merge**: dedupe across agents, re-verify every CRITICAL/HIGH yourself (on the same or a stronger tier than the reviewer that found it) by reading the cited lines
   (drop what does not reproduce), rank by *impact × likelihood*, group into fix batches that touch
   disjoint files.
4. **Write the report to the KB, not to the repo.** The repository is public, so a list of open
   weaknesses must not be committed. Use the KB tools available in the session (the project's KB
   space, a page such as `audits/YYYY-MM-DD`); if none is reachable, give the report in the chat and
   save it only as an untracked, git-ignored file under `.ai/audits/` (the folder is in `.gitignore`)
   and tell the owner it still has to be copied into the KB. Never `git add` it.
5. **Codify**: add each recurring pattern to `.ai/rules/audit-lessons.md` as the rule and its
   one-line why (no finding id, no location, nothing about what is still open), so it is prevented,
   not just fixed once.
6. **Fix in batches** (owner decides which): each batch = tests first → fix → `verify-before-complete`
   → one commit. Never mix a structural refactor with a behaviour fix.

## Report skeleton

```
# Audit YYYY-MM-DD — scope, commit sha
Verdict (5 lines) · Counts by severity and category
Top findings (CRITICAL/HIGH) — id, path:line, impact, fix, test to add
Fix batches — B1 (files…), B2…
Medium/Low — table
Verified non-issues
Rules added to audit-lessons.md
```

## Hygiene

- The audit is a snapshot: record the commit sha it covers (in the KB page).
- Commit messages and PR descriptions of fixes say what was fixed and why it is safe now, not how to
  exploit the old behaviour, and do not list what is still open.
- A finding without `path:line` and a concrete scenario is noise; delete it.
- Do not "fix while auditing".
