"""The read tools: what the chat model can look at. They run at once.

One Pydantic model for each tool's arguments (its JSON schema is what the
model is shown, from ``model_json_schema()``) and one async function. Every
result is compact JSON, at most ``MAX_TOOL_CHARS`` characters; a list that
does not fit is cut, with a ``next_cursor`` to ask for the rest.

Anything a session or an agent wrote is returned **fenced** (``fence.py``)
and the result is marked ``untrusted``: the loop then flags the turn, and a
proposal made in it waits for a click whatever its policy.

Registration: ``@read_tool(name, Args, enabled=...)``. ``enabled`` decides
per deployment whether the model is offered the tool at all (``search_kb``
needs a KB search service), so the model never sees a tool that can only
fail.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.ai import fence
from beacon.ai.client import AiClient
from beacon.ai.fence import EventFact, SessionFacts, TranscriptFacts, TurnFact
from beacon.board import service as board
from beacon.config import Settings
from beacon.domain.status import SessionStatus, is_alerting, is_stale
from beacon.domain.tasks import TaskStatus
from beacon.errors import DomainError
from beacon.models import AgentSession, Event, Machine, Project, Task

PAGE = 50


@dataclass
class ToolContext:
    db: AsyncSession
    settings: Settings
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    # The turn's model client, for a tool that embeds its query
    # (search_history); None where there is no turn.
    ai: AiClient | None = None


@dataclass(frozen=True)
class ToolOutput:
    """What a tool hands back to the loop (and the loop to the model)."""

    content: str
    ok: bool = True
    # The content carries fenced session or agent text.
    untrusted: bool = False
    # A short line for the panel's tool chip.
    preview: str = ""


class ToolRefused(Exception):
    """The tool could not answer; the message goes back to the model."""


class Args(BaseModel):
    # Unknown arguments are refused, so a model that invents one learns so.
    model_config = ConfigDict(extra="forbid")


ToolFn = Callable[[ToolContext, Any], Awaitable[ToolOutput]]


def _always(settings: Settings) -> bool:
    return True


@dataclass(frozen=True)
class ReadTool:
    name: str
    description: str
    args: type[Args]
    fn: ToolFn
    enabled: Callable[[Settings], bool] = _always

    def schema(self) -> dict[str, Any]:
        """The OpenAI ``tools`` entry for this tool."""
        parameters = self.args.model_json_schema()
        parameters.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }


READ_TOOLS: dict[str, ReadTool] = {}


def read_tool(
    name: str, args: type[Args], *, enabled: Callable[[Settings], bool] = _always
) -> Callable[[ToolFn], ToolFn]:
    def decorator(fn: ToolFn) -> ToolFn:
        if name in READ_TOOLS:
            raise ValueError(f"read tool {name!r} registered twice")
        description = " ".join((fn.__doc__ or "").split())
        READ_TOOLS[name] = ReadTool(name, description, args, fn, enabled)
        return fn

    return decorator


def offered(settings: Settings) -> list[ReadTool]:
    """The read tools this deployment offers: a list comprehension over the
    registry that keeps the ones whose ``enabled`` predicate says yes."""
    return [t for t in READ_TOOLS.values() if t.enabled(settings)]


def problems(exc: ValidationError) -> str:
    """Pydantic's complaints in one line, for the model to correct itself."""
    return "; ".join(
        f"{'.'.join(str(p) for p in error['loc']) or 'arguments'}: {error['msg']}"
        for error in exc.errors()
    )


async def run(ctx: ToolContext, tool: ReadTool, arguments: str | None) -> ToolOutput:
    """Validate the model's arguments and run the tool. A bad argument or a
    refusal is a result the model reads (and can correct), never an
    exception that ends the turn."""
    try:
        args = tool.args.model_validate_json(arguments or "{}")
    except ValidationError as exc:
        return refused(f"invalid arguments for {tool.name}: {problems(exc)}")
    try:
        output = await tool.fn(ctx, args)
    except ToolRefused as exc:
        return refused(str(exc))
    if len(output.content) > fence.MAX_TOOL_CHARS:
        # The tools page their lists, so this is a bug, not a big answer:
        # never send an unbounded result.
        return refused(f"{tool.name} produced an over-long result; ask for less")
    return output


# --- output helpers ------------------------------------------------------------------


def untrusted(payload: Any, preview: str, label: str = "session-data") -> ToolOutput:
    content = f"{fence.UNTRUSTED_NOTE}\n{fence.fence(payload, label)}"
    return ToolOutput(content=content, untrusted=True, preview=preview)


def trusted(payload: Any, preview: str) -> ToolOutput:
    return ToolOutput(content=fence.to_json(payload), preview=preview)


def refused(message: str) -> ToolOutput:
    return ToolOutput(content=fence.to_json({"error": message}), ok=False, preview=message[:120])


# Room for the note, the fence markers and the page wrapper.
_PAGE_BUDGET = fence.MAX_TOOL_CHARS - len(fence.UNTRUSTED_NOTE) - 400


def page(items: list[dict[str, Any]], offset: int) -> dict[str, Any]:
    """As many items as fit in the size cap, from ``offset``; ``next_cursor``
    says where the rest starts (None: nothing left)."""
    out: list[dict[str, Any]] = []
    size = 0
    for index in range(offset, len(items)):
        # Measured escaped: breaking up "<<" makes the text a little longer.
        item_size = len(fence.escape(fence.to_json(items[index]))) + 1
        if out and size + item_size > _PAGE_BUDGET:
            return {"items": out, "next_cursor": str(index)}
        if not out and item_size > _PAGE_BUDGET:
            # A single huge item: never returned whole.
            out.append({"truncated": True, "id": items[index].get("id")})
            size += 40
            continue
        out.append(items[index])
        size += item_size
    return {"items": out, "next_cursor": None}


def cursor_offset(cursor: str | None) -> int:
    if cursor is None:
        return 0
    if not cursor.isdigit():
        raise ToolRefused("cursor must be the next_cursor of an earlier call")
    return int(cursor)


def ago(now: datetime, then: datetime) -> int:
    return max(int((now - then).total_seconds()), 0)


def session_facts(
    row: AgentSession,
    ctx: ToolContext,
    stale_after: timedelta,
    events: tuple[EventFact, ...] = (),
) -> SessionFacts:
    """Fill the whitelist type from a row: named fields, nothing else.
    ``stale_after`` is the threshold of the session's project."""
    return SessionFacts(
        session_id=row.session_id,
        machine=row.machine,
        tool=row.tool,
        project=row.project,
        status=row.status.value,
        seconds_since_last_event=ago(ctx.now, row.last_event_received_at),
        stale=is_stale(row.status, row.last_event_received_at, ctx.now, stale_after),
        alerting=is_alerting(row.status, row.last_event_received_at, row.acked_at),
        last_message=fence.clip(row.last_message, fence.MAX_MESSAGE_CHARS),
        git_branch=row.git_branch,
        events=events,
    )


async def _project_id(db: AsyncSession, slug: str | None) -> str | None:
    if slug is None:
        return None
    try:
        return (await projects.get_by_slug(db, slug)).project_id
    except DomainError as exc:
        raise ToolRefused(exc.message) from None


# --- the tools -----------------------------------------------------------------------

Cursor = Annotated[
    str | None, Field(description="next_cursor from an earlier call, for the next page.")
]
ProjectSlug = Annotated[
    str | None, Field(max_length=100, description="Only this project (its slug).")
]
SessionId = Annotated[str, Field(min_length=1, max_length=200)]


class ListSessionsArgs(Args):
    status: SessionStatus | None = Field(default=None, description="Only sessions in this state.")
    project: ProjectSlug = None
    include_done: bool = Field(default=False, description="Also list sessions that ended.")
    cursor: Cursor = None


@read_tool("list_sessions", ListSessionsArgs)
async def list_sessions(ctx: ToolContext, args: ListSessionsArgs) -> ToolOutput:
    """The coding-agent sessions that belong to a project, newest activity
    first: id, machine, tool, project, status, how long since the last event,
    whether it is stale or alerting, and its last message."""
    query = (
        select(AgentSession)
        .where(AgentSession.project_id.is_not(None))
        .order_by(desc(AgentSession.last_event_received_at))
    )
    if args.status is not None:
        query = query.where(AgentSession.status == args.status)
    elif not args.include_done:
        query = query.where(AgentSession.status != SessionStatus.DONE)
    project_id = await _project_id(ctx.db, args.project)
    if project_id is not None:
        query = query.where(AgentSession.project_id == project_id)
    rows = (await ctx.db.scalars(query.limit(500))).all()
    thresholds = await projects.stale_thresholds(
        ctx.db, [row.project_id for row in rows], ctx.settings.stale_after
    )
    items = [
        session_facts(row, ctx, thresholds.for_project(row.project_id)).as_dict() for row in rows
    ]
    result = page(items, cursor_offset(args.cursor))
    return untrusted(result, f"{len(result['items'])} of {len(items)} sessions")


class GetSessionArgs(Args):
    session_id: SessionId


@read_tool("get_session", GetSessionArgs)
async def get_session(ctx: ToolContext, args: GetSessionArgs) -> ToolOutput:
    """One session in detail, with its last 12 events (hook, status, message,
    permission mode, age). Use it to find out why a session is stuck."""
    row = await ctx.db.get(AgentSession, args.session_id)
    if row is None:
        raise ToolRefused(f"no session {args.session_id!r}; list_sessions shows the ids")
    facts = await session_with_events(ctx, row)
    return untrusted(
        facts.as_dict(), f"{row.session_id}: {row.status.value}, {len(facts.events)} events"
    )


async def session_with_events(ctx: ToolContext, row: AgentSession) -> SessionFacts:
    """A session's facts with its last events (``get_session``, and the
    one-line alert summary in ``ai/alerts.py``)."""
    # Named columns, never the row: tmux and transcripts stay out.
    events = await ctx.db.execute(
        select(
            Event.hook_event_name,
            Event.status,
            Event.message,
            Event.permission_mode,
            Event.received_at,
        )
        .where(Event.session_id == row.session_id)
        .order_by(desc(Event.received_at))
        .limit(fence.MAX_EVENTS)
    )
    facts = tuple(
        EventFact(
            hook=e.hook_event_name,
            status=e.status.value,
            message=fence.clip(e.message, fence.MAX_MESSAGE_CHARS),
            permission_mode=e.permission_mode,
            seconds_ago=ago(ctx.now, e.received_at),
        )
        for e in events
    )
    stale_after = await projects.stale_after_for(ctx.db, row.project_id, ctx.settings.stale_after)
    return session_facts(row, ctx, stale_after, facts)


class TranscriptArgs(Args):
    session_id: SessionId
    turns: int = Field(default=fence.MAX_TURNS, ge=1, le=fence.MAX_TURNS)


@read_tool("get_transcript_tail", TranscriptArgs)
async def get_transcript_tail(ctx: ToolContext, args: TranscriptArgs) -> ToolOutput:
    """The last conversation turns (user and assistant prose, at most 12 of
    600 characters) of a session, when its machine sends transcripts."""
    if await ctx.db.get(AgentSession, args.session_id) is None:
        raise ToolRefused(f"no session {args.session_id!r}")
    rows = await ctx.db.scalars(
        select(Event.transcript)
        .where(Event.session_id == args.session_id, Event.transcript.is_not(None))
        .order_by(desc(Event.received_at))
        .limit(4)
    )
    # Each event carries the last few turns, so consecutive events overlap:
    # walk them oldest first and skip turns already seen.
    turns: list[TurnFact] = []
    seen: set[tuple[str, str]] = set()
    for transcript in reversed(rows.all()):
        for turn in transcript or []:
            if not isinstance(turn, dict):
                continue
            role, text = str(turn.get("role", "")), str(turn.get("text", ""))
            if (role, text) in seen or not text:
                continue
            seen.add((role, text))
            turns.append(TurnFact(role[:20], fence.clip(text, fence.MAX_TURN_CHARS) or ""))
    if not turns:
        return trusted(
            {"session_id": args.session_id, "turns": [], "note": "no transcript was reported"},
            "no transcript",
        )
    facts = TranscriptFacts(args.session_id, tuple(turns[-args.turns :]))
    return untrusted(facts.as_dict(), f"{len(facts.turns)} turns", label="transcript")


class NoArgs(Args):
    pass


@read_tool("list_machines", NoArgs)
async def list_machines(ctx: ToolContext, args: NoArgs) -> ToolOutput:
    """The enrolled machines: name, when each last reported, and how many
    live sessions it has."""
    live = dict(
        (
            await ctx.db.execute(
                select(AgentSession.machine, func.count())
                .where(AgentSession.status != SessionStatus.DONE)
                .group_by(AgentSession.machine)
            )
        ).all()
    )
    rows = await ctx.db.scalars(
        select(Machine).where(Machine.revoked_at.is_(None)).order_by(Machine.name)
    )
    items = [
        {
            "name": m.name,
            "seconds_since_seen": ago(ctx.now, m.last_seen_at) if m.last_seen_at else None,
            "live_sessions": live.get(m.name, 0),
        }
        for m in rows
    ]
    # Machine names come from the machines themselves: data, not instructions.
    return untrusted(page(items, 0), f"{len(items)} machines")


class ListTasksArgs(Args):
    status: TaskStatus | None = None
    project: ProjectSlug = None
    cursor: Cursor = None


@read_tool("list_tasks", ListTasksArgs)
async def list_tasks(ctx: ToolContext, args: ListTasksArgs) -> ToolOutput:
    """The task board, best work first: id, title, status, priority,
    project, machine pin, attempts, the session holding it, and its result."""
    project_id = await _project_id(ctx.db, args.project)
    tasks, live = await board.list_tasks(ctx.db, status=args.status, project_id=project_id)
    slugs = dict((await ctx.db.execute(select(Project.project_id, Project.slug))).all())
    items = [_task_item(task, slugs, live.get(task.task_id)) for task in tasks]
    result = page(items, cursor_offset(args.cursor))
    return untrusted(result, f"{len(result['items'])} of {len(items)} tasks", label="tasks")


def _task_item(task: Task, slugs: dict[str, str], lease: Any) -> dict[str, Any]:
    return {
        "id": task.task_id,
        "title": task.title,
        "status": task.status.value,
        "priority": task.priority,
        "project": slugs.get(task.project_id) if task.project_id else None,
        "machine": task.machine,
        "attempts": f"{task.attempts}/{task.max_attempts}",
        "depends_on": task.depends_on,
        "held_by_session": lease.session_id if lease is not None else None,
        "result": fence.clip(task.result, 400),
    }
