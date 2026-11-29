---
name: python-clean-code
description: >
  Use when writing, refactoring or reviewing Python in backend/ or reporter/: new modules,
  functions, classes, data models, error handling, or when a file feels too big or tangled.
  Also use when asked to "clean up", "split", "simplify" or "make it more Pythonic". Gives the
  decision tables and refactoring recipes that rules/python-style.md only summarises.
---

# python-clean-code

Goal: code a Python beginner can read top to bottom and a senior would not rewrite. Rules are in
`.ai/rules/python-style.md`; this skill is the *how*.

## Workflow

1. **Characterise first** (existing code): make sure tests pin current behaviour. None? write them
   (skill `tdd-workflow`). Structure change and behaviour change never share a commit.
2. **Measure**: `wc -l`, `rg -c "except Exception"`, `rg "type: ignore|: Any|cast\("` on the target.
3. **Pick one smell, one recipe** (below). Small steps; run `uv run pytest tests/<file> -q` + `uv run mypy`
   after each.
4. **Final check**: full backend check from `CLAUDE.md`.

## Pick the right data type

| You have | Use | Why |
|---|---|---|
| Fixed set of strings (status, kind, policy) | `StrEnum` | typo-proof, exhaustive `match`, JSON-friendly |
| Value taken from a closed set at a call site only | `Literal["a", "b"]` | no import needed, checker validates |
| Immutable record passed between functions | `@dataclass(frozen=True, slots=True)` | cheap, hashable, no accidental mutation |
| JSON/HTTP/DB-JSON/LLM payload | Pydantic `BaseModel` (`extra="forbid"`) | validates at the boundary |
| Dict with known keys from untyped lib | `TypedDict` | typed access without a class |
| "Anything with `.read()` and `.close()`" | `Protocol` | duck typing the checker understands |
| Two ids easily confused | `NewType("MachineId", str)` | wrong-argument bugs become type errors |
| Several return values | small frozen dataclass or `NamedTuple` | no positional-tuple guessing |
| Optional behaviour toggled by bool | two functions | no flag arguments |

## Refactoring recipes

**Split a big module** (`models.py`, `api/ledger.py`, `board/service.py`):
1. Group top-level names by the noun they are about. 2. Turn the module into a package
(`ledger/__init__.py` re-exports *only* the public surface, so callers don't change). 3. Move one group
at a time; run tests after each move. 4. Delete the re-export once callers are updated — no shims
left behind. Cycles mean the grouping is wrong, not that a lazy import is needed.

**Long function** → extract by *intent*, name the extracted function for the result (`_pick_lease`,
not `_part2`). Keep side effects (DB writes, notify) in the outer function; extract pure decision logic
so it can be tested without a DB.

**Deep nesting** → guard clauses (`if not x: return`), then extract the loop body.

**`except Exception`** → decide per site: (a) process boundary → keep, `log.exception`, return an
explicit failure result; (b) lazy → narrow to the real exception types; (c) hiding a bug → remove.

**Duplicate helpers across packages** → one owner in the lowest layer that needs it (`domain/` if pure,
else a small module next to `errors.py`); callers import it. Never copy a second time.

**Stringly-typed code** → introduce the `StrEnum`, change the signature, let `mypy --strict` list
every call site that needs fixing.

**God function with many params** → group the parameters that travel together into a frozen dataclass
(`LeaseRequest`), construct it at the edge.

**Layering violation** (a service imports `fastapi`; `domain` imports `sqlalchemy`) → move the
framework-specific part outward: services raise `DomainError`, routes translate.

## Idioms cheat-sheet

```python
# Early return, no else
def pick(items: Sequence[Item]) -> Item | None:
    if not items:
        return None
    return max(items, key=lambda i: i.priority)

# Exhaustive match over an enum
match status:
    case Status.WAITING: ...
    case Status.RUNNING: ...
    case _ as unreachable: assert_never(unreachable)

# Context manager instead of try/finally
@asynccontextmanager
async def leased(db: AsyncSession, task: Task) -> AsyncIterator[Lease]:
    lease = await acquire(db, task)
    try:
        yield lease
    finally:
        await release(db, lease)

# Dependency passed in, not imported (testable without monkeypatch)
async def summarise(client: AiClient, text: str, *, now: datetime) -> str: ...

# Immutable constants
_RETRY_DELAYS_SECONDS: Final = (1, 5, 30)
```

## Explaining Python to the owner

When a change uses a feature a beginner may not know (`match`, `Protocol`, `TaskGroup`, `Annotated`,
generators, context managers, `functools.cache`, descriptors), add a **"Python notes"** section to the
PR description: one or two sentences per feature, with the *why this instead of the simpler thing*. Keep
the code itself plain; do not hide the feature, do not add a tutorial in comments.

## Anti-patterns (reject in review)

- A `utils.py`/`helpers.py`/`common.py` that grows without an owner noun.
- A class with one method and no state (use a function) or only static methods (use a module).
- Inheritance for code reuse (use composition / a function).
- Premature abstraction: a Protocol/ABC/factory with one implementation and no test double.
- Clever one-liners: nested comprehensions, `reduce`, chained ternaries, walrus in conditions that also
  have side effects.
- `getattr`/`setattr`/`**kwargs` passthrough where explicit parameters would do.
- Boolean "mode" parameters; returning `tuple[bool, str]` instead of raising or a result type.
- Comments restating code; commented-out code; TODOs without an owner/issue.
