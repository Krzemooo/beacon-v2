---
paths:
  - "backend/**/*.py"
  - "reporter/**/*.py"
---

# Python Style (backend + reporter)

Tooling enforces the mechanical part (`ruff` E,F,I,UP,B,ASYNC,SIM at line 100; `mypy --strict`).
This file is about what tools cannot check. The owner is learning Python on this project: choose the
plain, idiomatic form and add a one-line comment where the *why* is not obvious.

## Types

- Every function signature is fully annotated (`mypy --strict` already requires it). Use modern
  syntax only: `list[str]`, `X | None`, `type` aliases. No `typing.List/Optional/Union`.
- `Any` is a last resort at a trust boundary (parsed JSON, third-party untyped). Narrow it right away
  (Pydantic model, `TypedDict`, `isinstance`) and keep it from flowing into domain code.
- `# type: ignore` needs a specific code and a reason: `# type: ignore[arg-type]  # asyncpg stub gap`.
  `cast()` is a claim to the checker — prefer a runtime check (`isinstance`, `assert_never`).
- A closed set of values is a `StrEnum` or `Literal[...]`, never loose strings compared in several
  places. Exhaustive `match` ends with `case _: assert_never(x)`.
- Plain data inside the process: `@dataclass(frozen=True, slots=True)`. Data crossing a boundary
  (HTTP, DB JSON, config, LLM output): a Pydantic model. Do not mix: no Pydantic in `domain/`.
- Interfaces between packages: `Protocol` (structural) rather than an ABC hierarchy.
- Distinct ids that must not be mixed up (`MachineId` vs `SessionId`): `NewType`.

## Functions and modules

- One function = one level of abstraction; if you need a comment to label a block inside a function,
  extract it. Aim for at most 40 lines and 5 parameters; more parameters → a small dataclass.
- Keyword-only (`*,`) for any boolean flag or more than two same-typed arguments.
- Return early; avoid `else` after `return`/`raise`; avoid nesting deeper than 3.
- A module over ~400 lines or with more than one reason to change gets split by responsibility
  (e.g. `models.py` by aggregate, `api/ledger.py` into a router package). Split *before* adding the
  next feature to it, not after.
- No import-time side effects (no I/O, no env reads, no engine/client creation at import). Build
  objects in `create_app()` / lifespan and pass them in.
- No module-level mutable state. A constant is `Final` and immutable (`tuple`, `frozenset`,
  `MappingProxyType`).
- No mutable default arguments; use `None` + create inside, or `field(default_factory=...)`.
- Magic numbers and strings with meaning (limits, timeouts, statuses, header names) are named
  constants next to their owner (see `limits.py`), with the unit in the name
  (`REQUEST_TIMEOUT_SECONDS`, `job_lease_seconds`).

## Errors

- Raise specific exceptions that subclass the package's base (`DomainError`, `KbError`, ...). Map
  them to HTTP in one place (exception handlers), not with `try/except` in every endpoint.
- Never bare `except:`. `except Exception` only at a process boundary (worker job loop, request
  middleware, tool executor) and it must log with `log.exception(...)` and either re-raise or turn
  the failure into an explicit result. Never `except Exception: pass`.
- Catch the narrowest type around the narrowest statement. Use `raise NewError(...) from exc` to keep
  the cause; `from None` only to hide a secret-bearing cause.
- Do not use `assert` for runtime validation of input (stripped under `-O`); `assert` is for
  invariants the type checker cannot see.
- Validate at the edge, trust inside: parse into a typed object once, then pass the typed object.

## Naming, comments, logging

- Names say *what*, not *how*; booleans read as predicates (`is_stale`, `has_lease`); no abbreviations
  except established ones (`db`, `ctx`, `kb`).
- Comments explain *why* (a constraint, a past bug, an ADR number). Never narrate *what* the next line
  does; never leave commented-out code. Public functions get a docstring with a one-line summary;
  add `Raises:` when callers must handle something.
- Logging: `log = logging.getLogger(__name__)` per module, lazy formatting
  (`log.info("claimed %s", job_id)`, no f-strings), `log.exception` inside `except`. Level and
  handlers are set once for both processes, in `logs.py`; no `basicConfig` anywhere else. Never log
  tokens, passwords, cookies, `Authorization` headers, session transcripts or KB page bodies.
- Time: always timezone-aware UTC (`datetime.now(UTC)`); never `datetime.utcnow()` or naive values.
  Durations are `timedelta` or a number whose name carries the unit (`_SECONDS`), never a bare `5`.
- Paths: `pathlib.Path`, never string concatenation. Files: `with open(..., encoding="utf-8")`.
- Money-like/precision values: `Decimal`. Randomness for secrets: `secrets`, never `random`.

## Idioms to prefer

| Instead of | Use |
|---|---|
| `for i in range(len(xs))` | `for x in xs` / `enumerate(xs)` |
| manual accumulator loops | comprehension / generator / `sum`, `any`, `all` (but not nested 3 deep) |
| `dict.get(k) is None` + set | `dict.setdefault`, `collections.defaultdict` |
| `if x == True` / `len(xs) == 0` | `if x` / `if not xs` (but `is None` for None) |
| string `+=` in loops | `"".join(parts)` |
| `os.path.*` | `pathlib` |
| `try: ... finally: close()` | `with` / `async with` / `contextlib.AsyncExitStack` |
| hand-rolled retry/sleep loops | one shared helper with jitter and a cap |
| `isinstance` ladders on a closed set | `match` on a `StrEnum` / tagged union |
| `Optional` flags threaded through calls | split into two functions |

## Reporter (`reporter/`)

Stdlib only, Python 3.9 syntax (no `X | Y` at runtime in annotations without
`from __future__ import annotations`, no `match`, no `StrEnum`, no `tomllib`). It runs inside the
user's agent hooks: it must never raise to the caller, never block longer than its timeout, and never
write to stdout unless the hook protocol asks for it.
