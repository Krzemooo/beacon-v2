---
name: brainstorming
description: >
  Use before implementing any non-trivial change: new module or package, schema change, new endpoint
  family, new dependency, cross-cutting refactor, anything that touches auth, ingest, the AI action
  vocabulary or the worker. Produces a short approved design before code is written. Skip for typo
  fixes, small bug fixes with an obvious cause, and docs-only edits.
---

# brainstorming

Design before code. The owner is learning Python on this project, so the design step is also where
the trade-offs get explained.

## Steps

1. **Read first**: `CLAUDE.md`, `docs/roadmap.md`, the relevant `docs/*.md`, and the code you will
   touch (`context/architecture.md` for the map). Do not propose what already exists.
2. **State the problem** in two sentences and the constraints that matter here: fail closed, works
   without AI, session text untrusted, public repo, services never commit, Python 3.12 (3.9 for
   `reporter/`).
3. **Offer 2–3 approaches** (one is "do less"). For each: sketch (modules, data flow, schema), what it
   costs, what could break, how it is tested. Recommend one and say why.
4. **List the decisions that are the owner's** (new dependency, new table, public API shape, naming)
   and ask them in a single batch; decide the rest conservatively and say so.
5. **Write the plan** as an ordered checklist where each step is one verifiable commit (tests first).
6. **Wait for a clear yes.** Silence or an unrelated reply is not approval.
7. Hand over to `tdd-workflow`; finish with `verify-before-complete`.

## Output template

```
Problem / constraints
Options: A (recommended) / B / C(do less) — one short paragraph + trade-off each
Decisions for you: 1… 2…
Plan: [ ] test… [ ] implement… [ ] migrate… [ ] docs… [ ] verify
Python notes: features used that a beginner may not know, and why
```
