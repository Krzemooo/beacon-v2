---
description: Run the panel checks (lint, typecheck, vitest, build)
---

Run in `frontend/`: `npm run lint && npm run typecheck && npm test && npm run build`. Report counts and the first
failure with file:line. If the API changed, also run `/api-sync` first. While iterating on one test
file: `npx vitest run src/views/TasksView.test.tsx`.
