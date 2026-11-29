---
name: update-docs
description: >
  Use at the end of any change that is user-visible or structural: new/renamed/removed module,
  endpoint, setting, job, page, CLI command, migration, or changed behaviour documented in README.md,
  docs/*.md, reporter/README.md or .ai/. Keeps docs in the same commit as the code.
---

# update-docs

## What to touch

| Change | Update |
|---|---|
| New `BEACON_*` setting | `.env.example`, `README.md` (setup/config section), `config.py` field description |
| New/changed endpoint, MCP tool, CLI command | feature doc in `docs/` (`board`, `ledger`, `kb`, `ai`), `reporter/README.md` for machine-side |
| New package/module or moved code | `.ai/context/architecture.md` table, doc "Code:" lines |
| New worker job | doc of the feature + `README.md` worker paragraph if operator-visible |
| New panel page | README feature list; screenshots only if the repo already has them |
| New panel module, script or convention | `.ai/context/architecture.md` (frontend layout), `.ai/rules/frontend.md` |
| Roadmap package finished | `docs/roadmap.md` state column |
| New rule learned from a bug/audit | `.ai/rules/*` or `.ai/rules/audit-lessons.md` |
| Added, renamed or removed file under `.ai/` | `.ai/README.md`, `.ai/index.md`; for an agent also `.ai/agents/README.md` |

## Rules

- Document behaviour and decisions (*why*, limits, defaults, failure mode), not implementation.
- Never include real hostnames, IPs, e-mails, tokens — use `example.com`, `127.0.0.1`, `<token>`.
- English, present tense, short; tables for settings; fenced commands that actually work.
- Verify every path, command and setting name you mention exists (`rg`, run `--help`).
- No changelog narration ("we changed…"); no work logs.
