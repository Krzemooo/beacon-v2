---
description: Create an Alembic migration for the current models.py change
argument-hint: "<short_slug>"
---

Follow skill `add-migration` for slug `$ARGUMENTS`: inspect `git diff backend/src/beacon/models.py`,
create `backend/migrations/versions/NNNN_<slug>.py` with exact-inverse `upgrade()`/`downgrade()`, run
`cd backend && uv run pytest tests/test_migrations.py -q`, report the result.
