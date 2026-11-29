---
name: add-endpoint
description: >
  Use when adding or changing an HTTP route in backend/src/beacon/api/ (or an MCP tool): new
  resource, new field on a request/response model, new status code. Walks through service → route →
  tests → OpenAPI schema → frontend types so CI's "stale generated schema" check stays green.
---

# add-endpoint

Pattern in this repo (see `api/projects.py`): **routes are thin** — parse → call a service → `commit`
→ response model. Rules live in a service module (`projects.py`, `board/service.py`, …) that takes an
`AsyncSession`, never commits, writes its audit row and notification in the caller's transaction, and
raises `DomainError` subclasses (`Invalid`, `Forbidden`, `NotFound`, `Conflict`).

## Steps

1. **Design in one paragraph**: resource, verb, who may call it (human cookie / machine token / MCP),
   request/response shape, error cases, limits. Get a yes for anything non-trivial.
2. **RED** — write tests first (skill `tdd-workflow`): happy path; 401 unauthenticated; 403/404 for the
   wrong principal or an id outside the caller's scope; 422 invalid input; 409/413/429 if applicable.
   A pure domain rule gets a pure test first.
3. **Domain/service** — add the rule where it belongs. Pure decision → `domain/`. DB work → service
   function taking `db: AsyncSession`; no `fastapi` import; `await db.flush()` if you need the id;
   emit audit row (`beacon.audit`) and notify (`hub`/bus) there.
4. **Models** — a new column/table? Skill `add-migration` (same commit).
5. **Route** in the resource's router file:
   - `router = APIRouter(tags=[...], dependencies=[CurrentUser])` already protects the file; a public
     route is an explicit exception with a comment, a test and an entry in `PUBLIC_PATHS`
     (`tests/test_route_auth.py`).
   - Request model: `BaseModel` with `Field(max_length=...)`, `min_length`, `ge/le`; no unbounded
     strings or lists; `extra="forbid"` when Beacon owns the shape (not for payloads other tools send).
   - Response model: explicit `BaseModel`; never ORM objects, never secrets/hashes; use
     `response_model=` or a return annotation and `status_code=` (201 for create, 204 for delete).
   - Use the `Db`, `SettingsDep`, `HumanPrincipal` aliases from `api/deps.py`.
   - Authorize the *object* (scope/grants), not only the caller.
   - Commit once, after the service call: `await db.commit()`.
   - Collections: `limit`/`offset` (or cursor) with a max, deterministic `ORDER BY` with tiebreaker.
6. **Register** a new router in `create_app()` (`main.py`) — and confirm unknown `/api/*` still 404s.
   A route outside `/api` also goes into `API_PATHS` / `API_PREFIXES` in `spa.py`, or the panel
   fallback swallows it.
7. **Sync the contract**: in `frontend/` run `npm run api:schema && npm run api:types`; commit
   `src/api/openapi.json` and `src/api/schema.d.ts`.
8. **Panel**, when it consumes the endpoint (`rules/frontend.md`): a function on `api` in
   `src/api/client.ts` typed from the generated schema, a query hook with its key (or a mutation
   that invalidates), the view's loading/error/empty states, and a Vitest test.
9. **Docs** — user-visible behaviour: update the matching `docs/*.md` / `README.md`.
10. **Verify** — skill `verify-before-complete` (backend check + frontend check). Security-sensitive?
    run `security-reviewer`.

## Checklist before review

- [ ] No business rule in the route; no `HTTPException` for a domain rule (raise a `DomainError`).
- [ ] Every string/list input has a bound; every list output has a limit.
- [ ] Authz on the object; negative tests exist.
- [ ] One commit per request, in the route; service has none.
- [ ] Audit row for state-changing, security-relevant actions.
- [ ] Generated OpenAPI + TS types committed.
- [ ] No secrets or environment-specific values in code, tests or docs.
