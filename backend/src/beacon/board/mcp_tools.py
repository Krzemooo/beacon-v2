"""The Board's MCP tool: ``task_report``, how a worker session reports back.

v1 gave worker sessions no way to talk to the board at all ("workers are
blind"), because a session that could list tasks could also see everyone
else's work. v2 adds exactly one tool and keeps the property that mattered:

* it needs the **session** principal (a machine token plus one of that
  machine's own sessions), derived by the server, never claimed;
* it has **no task argument**: it acts on the caller's own live lease and
  nothing else, so a session can neither enumerate nor touch other work;
* a session that lost its lease (released, swept) holds nothing and is
  refused;
* every call is audited (``mcp.task_report`` plus ``task.report``).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from beacon.board import service
from beacon.errors import DomainError
from beacon.mcp.server import ToolCall, ToolRefused, tool


class TaskReport(BaseModel):
    task_id: str
    # The task's status after the report: `review`, `blocked` or `failed`.
    status: str


@tool("task_report", requires="session")
async def task_report(
    call: ToolCall,
    outcome: Annotated[
        Literal["done", "blocked", "failed"],
        Field(
            description=(
                "`done`: the work is finished (a human reviews it); `blocked`: you cannot "
                "go on without help; `failed`: you gave up."
            )
        ),
    ],
    result: Annotated[
        str,
        Field(
            description=(
                "What you did and what the reviewer should look at, or why you are blocked. "
                f"Plain text; anything past {service.MAX_RESULT} characters is cut."
            )
        ),
    ],
) -> TaskReport:
    """Report on the Beacon task this session was assigned: done, blocked or
    failed, with a short result. It acts only on this session's own task."""
    try:
        task = await service.report_result(
            call.db, call.principal, outcome, result, settings=call.settings
        )
    except DomainError as exc:
        # ToolRefused: the client gets the message as a tool error, and the
        # audit row says "denied".
        raise ToolRefused(exc.message) from None
    return TaskReport(task_id=task.task_id, status=task.status.value)
