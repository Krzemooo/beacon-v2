---
description: Explain the Python features used in a file or diff, for a learner
argument-hint: "<path or 'diff'>"
---

Read `$ARGUMENTS` (or `git diff main...HEAD` when it is `diff`). List each non-obvious Python feature
used (e.g. `match`, `Protocol`, `TaskGroup`, `Annotated`, generators, context managers, decorators,
dataclass options, `functools` helpers), and for each give: a 2–3 sentence explanation, the simpler
alternative and why the code does not use it, and the line where it appears. Keep it concrete; no
tutorial padding. Edit nothing.
