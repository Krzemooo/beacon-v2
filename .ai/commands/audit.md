---
description: Full read-only repository audit by parallel reviewers (security, logic, Python style, tests, and the panel when in scope)
argument-hint: "[path or package to scope the audit, default: whole repo]"
---

Scope: `$ARGUMENTS` (the whole repository when that is empty). Follow skill `code-audit` for that
scope: spawn `security-reviewer`, `logic-reviewer`, `python-reviewer` and `test-auditor` in one
parallel batch (read-only), plus `frontend-reviewer` when the scope includes `frontend/`; merge and
re-verify the findings, write the report to the KB (never to a tracked file; see skill
`code-audit`), and propose additions to `.ai/rules/audit-lessons.md`. Do not fix anything until the
owner picks the fix batches.
