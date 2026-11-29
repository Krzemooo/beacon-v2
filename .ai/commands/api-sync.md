---
description: Regenerate the committed OpenAPI schema and TypeScript types after an API model change
---

1. `cd frontend && npm run api:schema && npm run api:types`
2. `git diff --stat -- src/api` (still in `frontend/`) — both `openapi.json` and `schema.d.ts` must show only the
   changes you expect. Unexpected churn means the backend model changed in a way you did not intend.
3. `npm run typecheck && npm test` in `frontend/` — fix any panel code broken by the new types.
4. Remind the user to commit both generated files (CI fails on a stale schema).
