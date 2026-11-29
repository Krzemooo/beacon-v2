---
paths:
  - "frontend/**"
---

# Panel Rules (React + TypeScript)

Stack: React 19, React Router, TanStack Query 5, Vite, Vitest + Testing Library, TypeScript `strict`
with `noUnusedLocals`/`noUnusedParameters`. Two static checks run: `tsc` (`npm run typecheck`) and
ESLint (`npm run lint`: `typescript-eslint`, `react-hooks` rules-of-hooks and exhaustive-deps,
`jsx-a11y`). What no tool sees (server state, derived state, test ids, loading and error states) is
checked in review (`frontend-reviewer`).

## API contract

- Request and response types come from `src/api/schema.d.ts`, generated from the backend's OpenAPI.
  Alias them where they are used (`export type Project = components["schemas"]["ProjectOut"]` in
  `src/api/client.ts`); never hand-write a type for something the API returns or accepts, because a
  hand-written copy drifts without a compile error.
- `openapi.json` and `schema.d.ts` are generated and committed. Never edit them (a hook blocks it and
  CI fails on a stale copy); run `npm run api:schema && npm run api:types`. The backend model change
  and both regenerated files land in the same commit.
- Every HTTP call is a named function on `api` / `kbApi` / `ledgerApi` / `chatApi` (`src/api/`) built
  on `request` / `requestText` (`client.ts`) or `postSse` (`sse.ts`, streamed answers). No `fetch` in
  a component: the wrapper is what turns a non-2xx answer into `ApiError` with the server's `detail`.
  Path and query values go through `encodeURIComponent` / `URLSearchParams`.

## Server state

- Server data lives in the TanStack Query cache, never copied into `useState`. Reads are `useQuery`
  hooks defined next to their exported key constants (`queries.ts`, `tasks.ts`, `ledger.ts`, `kb.ts`,
  `chat.ts`); keys are hierarchical (`["tasks", id]`) so invalidating a prefix refreshes everything
  under it. No key literals inside components.
- Writes are `useMutation`. On success invalidate (the `useRefresh…` helpers) or `setQueryData`;
  disable the control while `isPending` so a double click is not a double request; show
  `mutation.error` next to the control.
- Live updates come from the one `EventSource` on `/api/stream`, owned by `PanelLayout`. Frames
  carry ids, not content: the handler invalidates the matching key. A view never opens its own
  stream. `hello` and `resync` mean "re-read everything".
- An expired login (401) is handled once, in the `QueryCache`/`MutationCache` `onError` of `App.tsx`;
  views do not special-case it.
- `useEffect` is for synchronising with something outside React (the stream, a timer, the document
  title) and returns a cleanup that undoes it. Not for fetching and not for deriving state: compute
  derived values during render. Every value the effect reads is in its dependency array
  (`react-hooks/exhaustive-deps` enforces this); a value that must not re-subscribe goes in a `useRef`, with a
  comment saying why.

## Components and types

- Function components, named exports, typed props. One view per file in `views/`, shared pieces in
  `components/`. Pure logic (sorting, grouping, formatting) is a plain function in a `.ts` module
  (`sessions.ts`: `sortSessions`, `ago`) with its own test and no rendering.
- No `any`, no `@ts-ignore` / `@ts-expect-error`. `as` only at a parse boundary (`JSON.parse`,
  `response.json()`). Prefer narrowing to the non-null `!`.
- A closed set is a union type taken from the schema (`TaskStatus`), not a `string`.
- Session, ledger and KB text is untrusted: render it as text (React escapes it). Never
  `dangerouslySetInnerHTML`; never put such a value in an `href` or `src` without checking the
  scheme. Nothing secret goes into `localStorage`: the login is an `HttpOnly` cookie.

## What every view shows

- Four states: loading, error (`<p role="alert">{error.message}</p>`), empty (a sentence saying what
  to do next, `className="empty"`, not a blank table) and populated.
- Accessibility is what makes the tests possible: a real `<button type="button">` with a visible
  name, a `<label>` for every input, `role="dialog"` + `aria-label` on dialogs, `<time dateTime>` for
  timestamps, status never by colour alone. If a test needs `data-testid` to find an element, the
  markup is missing a role or a label.

## Tests

Conventions are in `rules/testing.md` (Frontend). One file while iterating:
`npx vitest run src/views/TasksView.test.tsx` (in `frontend/`).

## Build and dependencies

- `npm run lint` and `npm run build` (`tsc -b && vite build`) must pass: the build is what the image
  ships. Fix a lint finding in the code; a `eslint-disable-next-line` needs a one-line reason and is
  only for code that is correct where the rule cannot express why.
- Versions in `package.json` are exact (no `^` or `~`): add with `npm install --save-exact <pkg>`
  and commit `package-lock.json`; never edit the lock by hand. CI installs with `npm ci` on Node 22.
- A new runtime dependency is a design decision (ask first). Prefer the platform (`fetch`,
  `EventSource`, `URLSearchParams`, `Intl`) and what is already installed.
- Styles are plain class names in `src/styles.css`.
- Comments explain *why*, as in the backend; English only.
