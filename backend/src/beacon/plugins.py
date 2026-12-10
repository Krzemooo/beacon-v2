"""The modules that register something (hook contributors, jobs, MCP tools).

Registration happens when a module is imported: a decorator or a
``register(...)`` call at module level adds the item to a registry. Listing
every such module here, and importing them all in one place, makes the set
and its order explicit and reviewable, instead of depending on whichever
module happened to be imported first. Each package adds one line.

Both the app (``create_app``) and, later, the worker call ``load()``.
"""

import importlib

MODULES: tuple[str, ...] = (
    "beacon.agents.jobs",
    "beacon.ai.executor",
    "beacon.ai.handlers",
    "beacon.ai.jobs",
    "beacon.ai.summaries",
    "beacon.ai.tools.history",
    "beacon.ai.tools.knowledge",
    "beacon.board.hookout",
    "beacon.board.mcp_tools",
    "beacon.board.sweep",
    "beacon.github.sync",
    "beacon.hookout.contributors.kb",
    "beacon.hookout.contributors.ledger",
    "beacon.hookout.contributors.project_notice",
    "beacon.ingest.redact_job",
    "beacon.kb.adr",
    "beacon.kb.jobs",
    "beacon.kb.mcp_tools",
    "beacon.ledger.jobs",
    "beacon.ledger.mcp_tools",
    "beacon.ledger.partitions",
    "beacon.mcp.tools.core",
    "beacon.retrieval.embed_job",
    "beacon.retrieval.enqueue",
    "beacon.retrieval.mcp_tools",
    "beacon.reviews.jobs",
    "beacon.worker.builtin",
)


def load() -> None:
    # Importing a module twice is a no-op (Python caches it in sys.modules),
    # so calling load() more than once registers nothing twice.
    for name in MODULES:
        importlib.import_module(name)
