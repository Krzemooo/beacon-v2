---
description: Full read-only repository audit by four parallel agents (security, logic, Python style, tests)
argument-hint: "[path or package to scope the audit, default: whole repo]"
---

Follow skill `code-audit` for scope `${ARGUMENTS:-whole repo}`: spawn `security-reviewer`,
`logic-reviewer`, `python-reviewer` and `test-auditor` in one parallel batch (read-only), merge and
re-verify the findings, write the report to the KB (never to a tracked file; see skill `code-audit`), and propose additions to
`.ai/rules/audit-lessons.md`. Do not fix anything until the owner picks the fix batches.
