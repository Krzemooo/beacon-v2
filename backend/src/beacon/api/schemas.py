"""Response models shared by several routes, and how to build them."""

from datetime import datetime, timedelta

from pydantic import BaseModel

from beacon.domain.status import SessionStatus, TurnKind, is_alerting, is_stale
from beacon.ingest.redaction import LIST_MESSAGE_LIMIT, cut
from beacon.models import AgentSession, Event


class SessionSummary(BaseModel):
    session_id: str
    machine: str
    tool: str
    project: str | None
    cwd: str | None
    status: SessionStatus
    last_message: str | None
    # The newest prompt or final answer, whichever came last (tool events never
    # count): what the monitor shows. Clipped like last_message in the list.
    last_turn_kind: TurnKind | None
    last_turn_message: str | None
    last_turn_at: datetime | None
    first_seen_at: datetime
    last_event_at: datetime
    last_event_received_at: datetime
    acked_at: datetime | None
    project_id: str | None
    git_remote: str | None
    git_branch: str | None
    git_head: str | None
    # Derived at read time, so the board and every other consumer agree.
    stale: bool
    alerting: bool
    # Started through a machine agent (PLAN-009), not by a human.
    started_by_beacon: bool

    @classmethod
    def build(
        cls,
        row: AgentSession,
        now: datetime,
        stale_after: timedelta,
        *,
        started_by_beacon: bool = False,
        full_message: bool = False,
    ) -> "SessionSummary":
        """``full_message`` keeps the whole last message and last turn message (the session
        page); by default they are clipped to ``LIST_MESSAGE_LIMIT``, because the list and its
        live updates carry every session on every refresh."""

        def clip(text: str | None) -> str | None:
            if text is None or full_message:
                return text
            return cut(text, LIST_MESSAGE_LIMIT)

        return cls(
            session_id=row.session_id,
            machine=row.machine,
            tool=row.tool,
            project=row.project,
            cwd=row.cwd,
            status=row.status,
            last_message=clip(row.last_message),
            last_turn_kind=row.last_turn_kind,
            last_turn_message=clip(row.last_turn_message),
            last_turn_at=row.last_turn_at,
            first_seen_at=row.first_seen_at,
            last_event_at=row.last_event_at,
            last_event_received_at=row.last_event_received_at,
            acked_at=row.acked_at,
            project_id=row.project_id,
            git_remote=row.git_remote,
            git_branch=row.git_branch,
            git_head=row.git_head,
            stale=is_stale(row.status, row.last_event_received_at, now, stale_after),
            alerting=is_alerting(row.status, row.last_event_received_at, row.acked_at),
            started_by_beacon=started_by_beacon,
        )


class EventSummary(BaseModel):
    """An event as the panel shows it. tmux captures and transcripts are left
    out: they can be large and the board has no use for them yet."""

    event_id: str
    hook_event_name: str | None
    status: SessionStatus
    message: str | None
    event_at: datetime
    received_at: datetime

    @classmethod
    def build(cls, row: Event) -> "EventSummary":
        return cls(
            event_id=row.event_id,
            hook_event_name=row.hook_event_name,
            status=row.status,
            message=row.message,
            event_at=row.event_at,
            received_at=row.received_at,
        )


class SessionDetail(SessionSummary):
    recent_events: list[EventSummary]
