---
name: add-migration
description: >
  Use for any schema change: new table/column/index/constraint, enum-like check constraint, data
  backfill, partitioning, or edits to backend/src/beacon/models.py. Creates the Alembic revision with
  a working downgrade(), keeps models and migrations in sync and passes test_migrations.py.
---

# add-migration

Rule: **every schema change is an Alembic migration with a working `downgrade()`**; `models.py` and
the migration land in the same commit. `tests/test_migrations.py` enforces a full downgrade-to-base /
upgrade-to-head round trip and a metadata-vs-database drift check.

## Steps

1. Edit the model in `backend/src/beacon/models.py` (SQLAlchemy 2 `Mapped[...]` / `mapped_column`).
   Timestamps `DateTime(timezone=True)`; text bounds explicit; closed value sets as a named `CHECK`
   constraint (names are significant — see migration `0006`); FKs with an explicit `ondelete`.
2. Create the revision file by hand in `backend/migrations/versions/` following the existing naming:
   `NNNN_short_slug.py`, `revision = "NNNN"`, `down_revision = "<previous>"`, a module docstring
   saying *why* (link the plan/ADR). (`uv run alembic revision -m "..."` in `backend/` works too;
   then rename to the repo's `NNNN_` scheme.)
3. Write `upgrade()` **and** `downgrade()` as exact inverses, in reverse order for dependent objects
   (drop indexes/constraints before columns, child tables before parents).
4. Data changes: do them in SQL inside the migration, batch large tables, and keep them idempotent.
   Never import application code (models, services) into a migration — schemas drift; inline the SQL.
5. Zero-downtime thinking (two processes, `app` and `worker`, may briefly run different versions):
   add nullable column/default first; backfill; tighten in a later migration. Dropping or renaming
   in the same release as the code change that stops using it is a bug.
6. Indexes: every FK used in a join/filter and every `ORDER BY` + `WHERE` of a list endpoint or job
   scan gets one; partial/unique indexes express invariants (`UNIQUE ... WHERE state = 'active'`).
   `CREATE INDEX CONCURRENTLY` needs `autocommit_block()` — avoid unless the table is large.
7. Run: `cd backend && uv run pytest tests/test_migrations.py -q`, then the full backend check.
8. If the change is visible via the API, follow skill `add-endpoint` for schema/types sync.

## Traps

- `op.create_check_constraint` names must match what `models.py` declares or the drift test fails.
- Downgrade that drops data is acceptable only for data created by that migration; say so in the
  docstring.
- Enum-like columns: prefer `text` + `CHECK` (easy to alter) over native PG `ENUM` (hard to alter).
- `server_default` values in the model and migration must match textually.
- pgvector: dimension is part of the type (`Vector(1024)`); changing it is a re-embed, not an ALTER.
