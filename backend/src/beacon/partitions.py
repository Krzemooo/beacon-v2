"""Which tables are runtime partitions, so Alembic leaves them alone.

Some tables are partitioned, and their partitions are *data*: one per
project, one per day. Code creates and drops them (``beacon/ledger/
partitions.py``), so they are not in ``Base.metadata``, and Alembic's
autogenerate (and ``test_models_match_migrations``) would report each one as
a table to remove. Every partition follows a fixed naming pattern, listed
here; ``migrations/env.py`` and the drift test pass ``include_name`` to
Alembic so those names are skipped.

A later package that partitions a table registers its pattern here.
"""

import re
from collections.abc import Mapping

RUNTIME_PARTITION = re.compile(
    r"^(?:"
    r"ledger_p_\d+"  # one per project (LIST)
    r"|ledger_current_p_\d+"  # one per project (LIST)
    r"|ephemeral_d_\d{8}"  # one per UTC day (RANGE)
    r"|ephemeral_default"  # the catch-all, created by migration 0008
    r")$"
)


def is_runtime_partition(name: str | None) -> bool:
    return name is not None and RUNTIME_PARTITION.match(name) is not None


def include_name(name: str | None, type_: str, parent_names: Mapping[str, str | None]) -> bool:
    """Alembic's ``include_name`` hook: False skips the object.

    Only tables are filtered; a skipped table's indexes and constraints are
    never looked at.
    """
    return not (type_ == "table" and is_runtime_partition(name))
