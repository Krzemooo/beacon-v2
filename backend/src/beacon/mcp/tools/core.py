"""Core MCP tools that belong to no feature package."""

from pydantic import BaseModel
from sqlalchemy import select

from beacon.mcp.server import ToolCall, tool
from beacon.models import Project


class WhoAmI(BaseModel):
    # "machine" or "session": what Beacon will record as the actor of
    # anything this caller does.
    kind: str
    machine: str | None
    session_id: str | None
    # The project's slug, when the session belongs to a project.
    project: str | None


@tool("beacon_whoami")
async def beacon_whoami(call: ToolCall) -> WhoAmI:
    """Who Beacon thinks you are: a machine, or one of its sessions, and the
    session's project. Use it to check the MCP connection and your session id."""
    principal = call.principal
    project = None
    if principal.project_id is not None:
        project = await call.db.scalar(
            select(Project.slug).where(Project.project_id == principal.project_id)
        )
    return WhoAmI(
        kind=principal.kind,
        machine=principal.machine_name,
        session_id=principal.session_id,
        project=project,
    )
