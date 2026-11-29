---
paths:
  - "backend/**"
  - "reporter/**"
  - ".github/**"
---

# Audit Lessons

Recurring problems found by audits, as rules that prevent them. Source: the audit reports in the KB
(finding ids in brackets). Add a line whenever an audit or review finds a pattern, not a one-off.

## Preserve (done well today — do not regress)

- Services never commit; the caller commits once; the audit row and notification ride in the same
  transaction.
- Fail closed: blank secret ⇒ `None` ⇒ feature off. Principals are derived from credentials, never
  from a body field.
- Closed vocabularies enforced in code *and* DB (`ActionName`, `TaskStatus`, `HARD_FLOOR`, CHECKs,
  append-only triggers). A turn that read untrusted text never auto-runs (`read_untrusted`).
- Atomic claims (`UPDATE … RETURNING`, `SKIP LOCKED`, partial unique indexes); a `now` seam on every
  time-dependent job; NOTIFY on commit + resync after reconnect.
- Real Postgres in tests, fakes only at the network edge, injected `now=`, one race test per
  race-prone write, golden files for rendered output.

## Security

1. **Self-reported identity never grants privilege.** `tool`, `git_remote`, `machine`, `timestamp`,
   `session_id` content must not decide audience, project scope, trust or liveness; bind them to an
   operator-set attribute or treat them as untrusted strings. [SEC-1, SEC-9, SEC-10]
2. **`trust="human"` means a click by the logged-in owner in the panel** — never an edit in an
   external store (KB, webhook, file import). External writers get their own trust tier. [SEC-2]
3. **Compare bytes in `compare_digest`, and malformed credentials are 401, never 500.** Add hostile
   inputs (non-ASCII, NUL, oversized, empty) to every credential test. [SEC-7, TST-1]
4. **Every unsafe-method route has CSRF protection beyond `SameSite`** (Origin check or custom header),
   with a test per body-less route. [SEC-4]
5. **Secret-scanner regexes are tested with prefixed names** (`DB_PASSWORD=`, `X_API_KEY=`,
   `Authorization: Basic …`); no `\b` around `_`-joined identifiers. Scan every free-text field and
   everything sent to a model/embedding endpoint through one egress function. [SEC-3, SEC-12, TST-9]
6. **Any string built from DB/session data that reaches a model or agent is fenced or `clean()`ed** —
   including error messages and header lines outside the fence. [SEC-10, SEC-11]
7. **Rules must match code.** If `rules/security.md` requires a control the code lacks, either build it
   or state it as the target without claiming it exists. [see security.md]
8. **Bound everything a client can grow**: ingest quotas, retention for `events`, `max_length` on
   credential fields, streamed size checks for remote reads. [SEC-15]
9. **Defaults are loopback-bound and TLS-fronted; docs/openapi routes are off or gated.** [SEC-5, SEC-13]

## Logic and transactions

10. **"Decided once" actions** (accept, approve, redeem, claim) check "already decided" *under the
    lock* and have three tests: replay, conflicting action, concurrent pair. Append-only rows cannot
    carry state — derive it from supersession. [LOG-1, TST-2]
11. **Two-phase claim → execute flows need a recovery path**: every intermediate state has a sweeper or
    a catch-all that moves it to a terminal state; catch broadly inside the savepoint, then log. [LOG-2]
12. **Never hold a transaction or advisory lock across a network or model call.** Prepare off-transaction,
    then lock, re-check, write. [LOG-5]
13. **Several external side effects ⇒ one commit per effect** (or a re-discoverable marker); never one
    big DB transaction around many KB/HTTP writes. [LOG-3]
14. **Never silently cap a list.** A `limit(N)` that can hide live data needs paging or terminal-state
    exclusion, and ordering that favours live rows. [LOG-4]
15. **Timestamp cursors tolerate late commits** (lagging window + idempotent insert) and every
    `WHERE ts >= cursor` scan has an index. [LOG-7, LOG-8]
16. **Untrusted clocks never gate liveness**: staleness and leases use server receive time. [LOG-6]
17. **`ON DELETE SET NULL` where NULL means "unrestricted" is fail-open** — use `RESTRICT` or cancel
    dependants. Cross-validate related settings (TTL ≤ retention). [LOG-11, LOG-13]
18. **Reject control characters (NUL) in text that is stored** at the schema layer (422), not at the DB (500). [LOG-14]

## Structure and style

19. **Layers:** `domain` imports nothing from `beacon.*` outside `domain`; `models`, `ledger`, `board`,
    `kb`, `ai`, `mcp`, `worker` never import `beacon.api`; `HTTPException` only under `api/`. Enforce with
    an import test. [PY-1]
20. **Define each closed vocabulary once** (in `domain/`, as `StrEnum` for stored columns or `Literal`
    for payloads) and derive CHECK lists, runtime sets and schemas from it; add a test comparing CHECK
    definitions to the enum (`compare_metadata` does not). [PY-2, PY-3]
21. **One helper per concern** (`utcnow`, `new_id`, `one_line`, `sha256_hex` in one module); import
    constants (`EMBED_DIMENSIONS`) instead of redefining them. [PY-12]
22. **No `get_settings()` in handlers or at import time**; pass `Settings` in so wiring is testable. [PY-6, TST-6]
23. **Budgets:** function ≈ 60 lines / 6 params, module ≈ 500 lines, route handler without multi-statement
    SQL. Split before adding the next feature. [PY-4…PY-8]
24. **Pydantic output models use `from_attributes=True`** + `model_validate`; hand-map only derived
    fields; no `response_model=` that duplicates the return annotation. [PY-9]
25. **Typed internal payloads** (`dataclass(slots=True)`, `TypedDict`, per-job Pydantic payload) instead of
    `dict[str, Any]`; `Any` only for JSON blobs at the edge. [PY-5, PY-14]
26. **`assert` only narrows types**; runtime preconditions raise a real exception. [PY-15]
27. **One registry helper** for decorator registries that rejects duplicates and documents the import-time
    load list. [PY-11]
28. **One logging setup** for app and worker. [PY-17]

## Tests

29. **Every new route has an unauthenticated test**; a route-enumeration test with an explicit public
    allowlist enforces it. [TST-3]
30. **Never assert elapsed time or sleep for ordering**: backdate in SQL or inject `now`; if a real
    delay is unavoidable use ≥10× margin. [TST-8]
31. **Fail-open components (reporter) get a failure matrix** asserting exit 0 and empty stdout, run on
    the real minimum Python. [TST-4]
32. **Tests that mutate shared infrastructure (migrations) use their own database and restore it in
    `finally`**; add one data-carrying upgrade test. [TST-7]
33. **Specific assertions**: no `in (403, 409)`; a comment that promises a check must be backed by that
    exact assert. [TST-10]
34. **Pure parsers/normalisers get `hypothesis` tests**; state machines get a stateful property test. [TST-14]
35. **CI gates:** branch coverage floor (ratchet), `pytest-timeout`, `filterwarnings = error`,
    `--strict-markers`, `pip-audit`, secret scan. [TST-7, SEC-14]

## Lessons from round 2 (KB: audits, round 2)

36. **Every consumer of data derived from a restricted source needs the same restriction.** When
    visibility/audience is added to a source, grep every reader of what is built from it (KB pages,
    pointers, search, "current" views, entries written by pollers) and give derived writes the source's
    visibility. [S2-1, S2-2, S2-3]
37. **Scan the whole text before splitting it.** A scanner that runs on chunks or windows is not
    "applied everywhere"; add end markers for multi-line secrets; do not exempt placeholders with a
    prefix lookahead (`$`, `{`, `*` start real values too). [S2-4, S2-5]
38. **Middleware that parses headers catches `ValueError`** (`urlsplit`, `int`, decoding) and refuses
    (403/400), never 500; URL settings are validated at start, not silently ignored. [S2-6]
39. **Take the lock first, then read everything the decision depends on.** A check before the lock
    (e.g. "retracted") can be stale by the time the lock is granted. [L2-1]
40. **A "visible" filter is not a "does a decision exist" query.** Retracted or hidden rows still count
    for uniqueness and single-verdict checks. [L2-2]
41. **A recovery sweep needs a matching guard on the original writer** (conditional UPDATE or
    `FOR UPDATE` + status check), so a late finisher cannot undo it. [L2-4]
42. **A flag with long-lived side effects (`untrusted` on a stored message) is set only when untrusted
    text is actually present.** [L2-3]
43. **A recovery keyed on "state equals what I am about to write" assumes the content is stable between
    attempts:** persist the attempted digest and test with changed content. [T2-1]
44. **A "did nothing" assertion counts rows in the table the action writes**, and a negative security
    test uses raw ASGI input plus a positive control (httpx/Starlette normalise paths and Host). [T2-2…T2-4]
45. **A route-enumeration test has an independent oracle (the OpenAPI paths) and a credential matrix**
    (anonymous, machine token, HMAC token), not only anonymous callers. [T2-6]
46. **An append-only relabelling fix ships its backfill** (migration with the trigger bypass), or old
    rows keep the wrong label. [S2-8]
47. **Capped lists order each partition explicitly** (live first, finished newest-first) and say when
    they were cut. [L2-5]

