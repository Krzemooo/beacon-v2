---
description: Pre-merge review of the current branch with python-reviewer (plus security-reviewer and frontend-reviewer when the diff calls for them)
argument-hint: "[base branch, default main]"
---

Base branch: `$ARGUMENTS` (use `main` when that is empty).

1. `git diff <base>...HEAD --stat` to scope the change.
2. Spawn the `python-reviewer` agent on the diff when it touches `backend/` or `reporter/`.
3. Also spawn `security-reviewer` (in parallel) if the diff touches, under `backend/src/beacon/`:
   `auth/`, `ingest/`, `mcp/`, `ai/`, `kb/`, `hookout/`, `board/grants.py`, `board/hookout.py`,
   `domain/audience.py`, `api/auth.py`, `api/deps.py`, `api/events.py`, `api/machines.py`,
   `api/install.py`, `security.py`, `secret_scan.py`, `limits.py`, `spa.py`, `config.py`; or
   `reporter/`, `Dockerfile`, `compose.yaml`, `docker/`, `.github/`.
4. Also spawn `frontend-reviewer` (in parallel) if the diff touches `frontend/`.
5. Merge the findings into one list: Blockers / Should fix / Nits, deduplicated; re-verify each
   Blocker by reading the cited line. Do not edit anything.
