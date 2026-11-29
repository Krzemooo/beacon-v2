---
description: Pre-merge review of the current branch with python-reviewer (and security-reviewer when relevant)
argument-hint: "[base branch, default main]"
---

1. `git diff ${ARGUMENTS:-main}...HEAD --stat` to scope the change.
2. Spawn the `python-reviewer` agent on the diff.
3. If the diff touches `auth/`, `ingest/`, `mcp/`, `ai/`, `kb/`, `api/events.py`, `config.py`,
   `Dockerfile`, `compose.yaml`, `docker/`, or `reporter/*.sh`, also spawn `security-reviewer`
   (in parallel).
4. Merge the findings into one list: Blockers / Should fix / Nits, deduplicated; re-verify each
   Blocker by reading the cited line. Do not edit anything.
