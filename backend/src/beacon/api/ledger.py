"""The agent ledger's REST API: the source of truth that the CLI, the MCP
tools and the panel all use.

Two principals reach it:

* **S**, a session: ``Authorization: Bearer bm_…`` (an enrolled machine's
  token) plus the session id, in the ``X-Beacon-Session`` header or the
  ``session_id`` query parameter. The session must have been reported by
  that same machine. It acts on its own session's project only (403 for
  any other), and only sees entries its audience may see.
* **H**, the panel user (login cookie), who sees everything, with
  retracted and quarantined entries flagged rather than hidden.

v1 HMAC ingest tokens are refused: they are bound to one session for
``POST /events`` and open no other door.

Routes under ``/api/projects/{slug}/ledger`` name the project; the same
routes under ``/api/ledger`` (``entries``, ``digest``, ``search``) mean "the
calling session's project", so ``beacon-log`` needs only a session id.
"""

import time
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.api.deps import Db, HumanPrincipal, SettingsDep, get_settings, login_key, utcnow
from beacon.auth import cookies
from beacon.auth.principals import (
    OWNER,
    Principal,
    SessionNotOnMachine,
    authenticate_machine,
    bearer_token,
    session_principal,
)
from beacon.config import Settings
from beacon.errors import Forbidden, Invalid, NotFound
from beacon.hookout.contributors import ledger as ledger_hook
from beacon.ledger import append, digest, partitions, queries, review
from beacon.ledger.queries import Entry
from beacon.ledger.schema import Audience, EntryIn, EntryType
from beacon.models import AgentSession, LedgerCurrent, LedgerQuarantine, Project

router = APIRouter(tags=["ledger"])

MAX_TAIL = 200
TYPE_VALUES: frozenset[str] = frozenset(get_args(EntryType))


# --- who is calling -------------------------------------------------------------


async def ledger_principal(
    request: Request,
    db: Db,
    authorization: Annotated[str | None, Header()] = None,
    x_beacon_session: Annotated[str | None, Header(max_length=200)] = None,
    session_id: Annotated[str | None, Query(max_length=200)] = None,
) -> Principal:
    """H from a valid login cookie, else S from a machine token and a session.

    A FastAPI dependency that *returns a value*: every route that declares
    ``principal: LedgerPrincipal`` gets the typed result, and the route
    never runs when this raises.
    """
    settings = get_settings(request)
    key = login_key(settings)
    cookie = request.cookies.get(cookies.COOKIE_NAME)
    if key is not None and cookie is not None and cookies.is_valid(key, cookie, int(time.time())):
        return OWNER

    token = bearer_token(authorization)
    machine = await authenticate_machine(db, token) if token else None
    if machine is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "log in, or send an enrolled machine's Bearer token with a session id",
        )
    if x_beacon_session and session_id and x_beacon_session != session_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "the X-Beacon-Session header and session_id differ"
        )
    wanted = x_beacon_session or session_id
    if not wanted:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "the ledger needs a session: send X-Beacon-Session or ?session_id=",
        )
    try:
        return await session_principal(db, machine, wanted)
    except SessionNotOnMachine as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


LedgerPrincipal = Annotated[Principal, Depends(ledger_principal)]


def require_human(principal: Principal) -> None:
    if principal.kind != "human":
        raise Forbidden("only the panel user can do this")


async def session_tool(db: AsyncSession, principal: Principal) -> str | None:
    if principal.session_id is None:
        return None
    return await db.scalar(
        select(AgentSession.tool).where(AgentSession.session_id == principal.session_id)
    )


async def audience_for(
    db: AsyncSession, principal: Principal, settings: Settings, requested: Audience | None
) -> Audience | None:
    """What this caller may read. The server derives it; a client may only
    narrow it. ``None`` is the panel's "everything"."""
    if principal.kind == "human":
        return requested
    tool = await session_tool(db, principal)
    allowed: Audience = "lan" if tool in settings.ledger_lan_tool_set else "cloud"
    if requested == "lan" and allowed == "cloud":
        raise Forbidden(
            f"sessions of {tool!r} read the cloud audience only (BEACON_LEDGER_LAN_TOOLS)"
        )
    return requested or allowed


async def scoped_project(db: AsyncSession, principal: Principal, slug: str | None) -> Project:
    """The project a request is about, checked against the caller's scope."""
    if slug is None:
        if principal.project_id is None:
            raise Forbidden(
                "this session belongs to no Beacon project (map its repository first)"
                if principal.kind == "session"
                else "name the project: /api/projects/{slug}/ledger/..."
            )
        project = await db.get(Project, principal.project_id)
        if project is None:
            raise NotFound("this session's project no longer exists")
    else:
        project = await projects.get_by_slug(db, slug)
    append.check_scope(principal, project)
    return project


def parse_types(types: str | None) -> list[str] | None:
    if not types:
        return None
    wanted = [t.strip() for t in types.split(",") if t.strip()]
    unknown = set(wanted) - TYPE_VALUES
    if unknown:
        raise Invalid(f"unknown entry type(s): {', '.join(sorted(unknown))}")
    return wanted


# --- what goes out --------------------------------------------------------------


class GitOut(BaseModel):
    repo: str | None
    branch: str | None
    commit: str | None


class ProvenanceOut(BaseModel):
    """Stamped by Beacon from the credential, never by the client."""

    actor_kind: str
    machine: str | None
    machine_id: str | None
    agent: str | None
    # What the client said; Beacon cannot check it.
    model: str | None
    session: str | None
    trust: str
    time: datetime


class EntryOut(BaseModel):
    specversion: Literal["1.0"] = "1.0"
    id: str
    seq: int
    project: str
    type: EntryType
    subject: str | None
    status: str | None
    summary: str
    body: list[dict[str, Any]]
    supersedes: list[str]
    refs: list[str]
    derived_from: list[str]
    answers: str | None
    covers_until_seq: int | None
    confidence: str | None
    valid_from: datetime | None
    valid_until: datetime | None
    git: GitOut | None
    visibility: str
    source: str
    provenance: ProvenanceOut
    expires_at: datetime | None
    # Panel only: flagged, not hidden. Agents never receive such entries.
    retracted: bool
    quarantined: bool


class AppendOut(EntryOut):
    # True: this id was stored before; this is the original entry.
    duplicate: bool


def entry_out(entry: Entry, slug: str) -> EntryOut:
    git = (
        GitOut(repo=entry.git_repo, branch=entry.git_branch, commit=entry.git_commit)
        if entry.git_repo or entry.git_branch or entry.git_commit
        else None
    )
    return EntryOut(
        id=entry.id,
        seq=entry.seq,
        project=slug,
        type=entry.type,
        subject=entry.subject,
        status=entry.status,
        summary=entry.summary,
        body=entry.body,
        supersedes=entry.supersedes,
        refs=entry.refs,
        derived_from=entry.derived_from,
        answers=entry.answers,
        covers_until_seq=entry.covers_until_seq,
        confidence=entry.confidence,
        valid_from=entry.valid_from,
        valid_until=entry.valid_until,
        git=git,
        visibility=entry.visibility,
        source=entry.source,
        provenance=ProvenanceOut(
            actor_kind=entry.actor_kind,
            machine=entry.machine,
            machine_id=entry.machine_id,
            agent=entry.agent,
            model=f"client-reported:{entry.model}" if entry.model else None,
            session=entry.session_id,
            trust=entry.trust,
            time=entry.recorded_at,
        ),
        expires_at=entry.expires_at,
        retracted=entry.retracted,
        quarantined=entry.quarantined,
    )


class CurrentOut(BaseModel):
    subject: str
    latest_seq: int
    latest_type: str
    kb_ref: str | None
    accepted: EntryOut | None
    pending: EntryOut | None
    latest: EntryOut | None


# --- routes ---------------------------------------------------------------------


async def _append(
    slug: str | None,
    body: EntryIn,
    response: Response,
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
) -> AppendOut:
    project = await scoped_project(db, principal, slug)
    result = await append.append_entry(db, principal, project, body, settings=settings)
    await db.commit()
    response.status_code = status.HTTP_200_OK if result.duplicate else status.HTTP_201_CREATED
    out = entry_out(result.entry, project.slug)
    return AppendOut(**out.model_dump(), duplicate=result.duplicate)


APPEND_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"model": AppendOut, "description": "This id was stored before: the original entry"},
    409: {"description": "The project is archived, or the id belongs to another source"},
    422: {"description": "Schema error, or the entry looks like it contains a secret"},
    429: {"description": "Over BEACON_LEDGER_APPEND_PER_MIN for this session"},
}


@router.post(
    "/projects/{slug}/ledger/entries",
    response_model=AppendOut,
    status_code=status.HTTP_201_CREATED,
    responses=APPEND_RESPONSES,
)
async def append_entry(
    slug: str,
    body: EntryIn,
    response: Response,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
) -> AppendOut:
    """Append an entry. Provenance, seq and trust are stamped by the server;
    an agent's decision is always stored as `proposed`."""
    return await _append(slug, body, response, db, settings, principal)


@router.post(
    "/ledger/entries",
    response_model=AppendOut,
    status_code=status.HTTP_201_CREATED,
    responses=APPEND_RESPONSES,
)
async def append_own(
    body: EntryIn, response: Response, db: Db, settings: SettingsDep, principal: LedgerPrincipal
) -> AppendOut:
    """Append to the calling session's own project."""
    return await _append(None, body, response, db, settings, principal)


async def _tail(
    slug: str | None,
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    after_seq: int,
    limit: int,
    types: str | None,
    audience: Audience | None,
    machine_id: str | None,
    session_id_filter: str | None,
    order: Literal["asc", "desc"],
) -> list[EntryOut]:
    project = await scoped_project(db, principal, slug)
    seen_by = await audience_for(db, principal, settings, audience)
    entries = await queries.tail(
        db,
        project.project_id,
        now=utcnow(),
        after_seq=after_seq,
        limit=limit,
        types=parse_types(types),
        audience=seen_by,
        include_hidden=principal.kind == "human",
        machine_id=machine_id,
        session_id=session_id_filter,
        newest_first=order == "desc",
    )
    return [entry_out(e, project.slug) for e in entries]


TailLimit = Annotated[int, Query(ge=1, le=MAX_TAIL)]
AfterSeq = Annotated[int, Query(ge=0)]
TypesQuery = Annotated[str | None, Query(max_length=200, description="comma-separated types")]
AudienceQuery = Annotated[Audience | None, Query()]
Order = Annotated[Literal["asc", "desc"], Query()]


@router.get("/projects/{slug}/ledger/entries", response_model=list[EntryOut])
async def tail(
    slug: str,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    after_seq: AfterSeq = 0,
    limit: TailLimit = 100,
    types: TypesQuery = None,
    audience: AudienceQuery = None,
    machine_id: Annotated[str | None, Query(max_length=200)] = None,
    session: Annotated[str | None, Query(max_length=200, description="filter by session")] = None,
    order: Order = "asc",
) -> list[EntryOut]:
    """Entries after `after_seq` (both the permanent log and live status
    entries), filtered by type, machine, session and the caller's audience."""
    return await _tail(
        slug,
        db,
        settings,
        principal,
        after_seq=after_seq,
        limit=limit,
        types=types,
        audience=audience,
        machine_id=machine_id,
        session_id_filter=session,
        order=order,
    )


@router.get("/ledger/entries", response_model=list[EntryOut])
async def tail_own(
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    after_seq: AfterSeq = 0,
    limit: TailLimit = 100,
    types: TypesQuery = None,
    audience: AudienceQuery = None,
    order: Order = "asc",
) -> list[EntryOut]:
    """The tail of the calling session's own project."""
    return await _tail(
        None,
        db,
        settings,
        principal,
        after_seq=after_seq,
        limit=limit,
        types=types,
        audience=audience,
        machine_id=None,
        session_id_filter=None,
        order=order,
    )


@router.get("/projects/{slug}/ledger/entries/{entry_id}", response_model=EntryOut)
async def get_entry(
    slug: str,
    entry_id: Annotated[str, Path(max_length=40)],
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
) -> EntryOut:
    """One entry with its full body."""
    project = await scoped_project(db, principal, slug)
    seen_by = await audience_for(db, principal, settings, None)
    entry = await queries.get_entry(
        db,
        project.project_id,
        entry_id.strip().upper(),
        now=utcnow(),
        audience=seen_by,
        include_hidden=principal.kind == "human",
    )
    if entry is None:
        raise NotFound(f"no entry {entry_id!r} you can see in {slug!r}")
    return entry_out(entry, project.slug)


@router.get("/projects/{slug}/ledger/current", response_model=list[CurrentOut])
async def current(
    slug: str,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    audience: AudienceQuery = None,
) -> list[CurrentOut]:
    """The compacted view: per subject, the latest, the accepted and the
    pending entry."""
    project = await scoped_project(db, principal, slug)
    seen_by = await audience_for(db, principal, settings, audience)
    items = await queries.current(
        db, project.project_id, audience=seen_by, include_hidden=principal.kind == "human"
    )

    def out(entry: Entry | None) -> EntryOut | None:
        return entry_out(entry, project.slug) if entry is not None else None

    return [
        CurrentOut(
            subject=i.subject,
            latest_seq=i.latest_seq,
            latest_type=i.latest_type,
            kb_ref=i.kb_ref,
            accepted=out(i.accepted),
            pending=out(i.pending),
            latest=out(i.latest),
        )
        for i in items
    ]


async def search_entries(
    slug: str | None,
    q: str,
    limit: int,
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
) -> list[EntryOut]:
    project = await scoped_project(db, principal, slug)
    seen_by = await audience_for(db, principal, settings, None)
    entries = await queries.search(
        db,
        project.project_id,
        q,
        limit=limit,
        audience=seen_by,
        include_hidden=principal.kind == "human",
    )
    return [entry_out(e, project.slug) for e in entries]


async def read_digest(
    slug: str | None,
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    budget_chars: int | None,
    audience: Audience | None,
    advance: bool,
) -> digest.Digest:
    """The digest for ``principal``; the REST routes and the MCP tool both
    call this, so they always return the same text."""
    project = await scoped_project(db, principal, slug)
    readers: list[str] = []
    git_head = None
    if principal.kind == "human":
        # The panel's preview: exactly what an agent of that audience would
        # get, without moving anybody's cursor.
        seen_by: Audience = audience or "cloud"
        budget = budget_chars or digest.CLI_DEFAULT_BUDGET
    else:
        row = await db.get_one(AgentSession, principal.session_id)
        seen_by = await audience_for(db, principal, settings, audience) or "cloud"
        budget = budget_chars or digest.default_budget(row.tool, settings.ledger_lan_tool_set)
        readers = ledger_hook.consumers(row.session_id, row.machine, row.tool)
        git_head = row.git_head
    now = utcnow()
    result = await digest.build_digest(
        db,
        project,
        audience=seen_by,
        budget=budget,
        consumer_ids=readers,
        session_id=principal.session_id,
        git_head=git_head,
        now=now,
    )
    if advance and readers:
        # The caller commits: the REST route below, or the MCP wrapper
        # together with its audit row.
        await digest.advance(db, project.project_id, readers, result.as_of_seq, now)
    return result


async def _digest(
    slug: str | None,
    db: AsyncSession,
    settings: Settings,
    principal: Principal,
    *,
    budget_chars: int | None,
    audience: Audience | None,
    advance: bool,
) -> PlainTextResponse:
    result = await read_digest(
        slug,
        db,
        settings,
        principal,
        budget_chars=budget_chars,
        audience=audience,
        advance=advance,
    )
    await db.commit()
    return PlainTextResponse(result.text, headers={"X-Beacon-Ledger-Seq": str(result.as_of_seq)})


BudgetQuery = Annotated[
    int | None,
    Query(
        ge=digest.MIN_BUDGET,
        le=digest.MAX_BUDGET,
        description="characters; default by tool (codex 8000, local models 5000, else 6000)",
    ),
]
AdvanceQuery = Annotated[bool, Query(description="mark what this digest covers as read")]
DIGEST_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {
        "content": {"text/plain": {}},
        "description": "The digest; X-Beacon-Ledger-Seq names the seq it covers",
    }
}


@router.get(
    "/projects/{slug}/ledger/digest",
    response_class=PlainTextResponse,
    responses=DIGEST_RESPONSES,
)
async def digest_route(
    slug: str,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    budget_chars: BudgetQuery = None,
    audience: AudienceQuery = None,
    advance: AdvanceQuery = False,
) -> PlainTextResponse:
    """The budgeted, fenced digest an agent reads (plain text)."""
    return await _digest(
        slug,
        db,
        settings,
        principal,
        budget_chars=budget_chars,
        audience=audience,
        advance=advance,
    )


@router.get("/ledger/digest", response_class=PlainTextResponse, responses=DIGEST_RESPONSES)
async def digest_own(
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    budget_chars: BudgetQuery = None,
    audience: AudienceQuery = None,
    advance: AdvanceQuery = False,
) -> PlainTextResponse:
    """The digest of the calling session's own project."""
    return await _digest(
        None,
        db,
        settings,
        principal,
        budget_chars=budget_chars,
        audience=audience,
        advance=advance,
    )


SearchQuery = Annotated[str, Query(min_length=1, max_length=200)]
SearchLimit = Annotated[int, Query(ge=1, le=50)]


@router.get("/projects/{slug}/ledger/search", response_model=list[EntryOut])
async def search(
    slug: str,
    q: SearchQuery,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    limit: SearchLimit = 20,
) -> list[EntryOut]:
    """Full-text search (summaries and text parts), best match first."""
    return await search_entries(slug, q, limit, db, settings, principal)


@router.get("/ledger/search", response_model=list[EntryOut])
async def search_own(
    q: SearchQuery,
    db: Db,
    settings: SettingsDep,
    principal: LedgerPrincipal,
    limit: SearchLimit = 20,
) -> list[EntryOut]:
    """Search the calling session's own project."""
    return await search_entries(None, q, limit, db, settings, principal)


# --- review queue and quarantine (human decisions) ------------------------------


class Reason(BaseModel):
    reason: str | None = PydanticField(default=None, max_length=review.MAX_REASON)


EntryIdPath = Annotated[str, Path(max_length=40)]


@router.post("/projects/{slug}/ledger/entries/{entry_id}/accept", response_model=EntryOut)
async def accept(
    slug: str, entry_id: EntryIdPath, body: Reason, db: Db, actor: HumanPrincipal
) -> EntryOut:
    """Accept a proposed decision: appends the accepted copy (trust=human)."""
    project = await projects.get_by_slug(db, slug)
    result = await review.accept(db, actor, project, entry_id, body.reason)
    await db.commit()
    return entry_out(result.entry, project.slug)


@router.post("/projects/{slug}/ledger/entries/{entry_id}/reject", response_model=EntryOut)
async def reject(
    slug: str, entry_id: EntryIdPath, body: Reason, db: Db, actor: HumanPrincipal
) -> EntryOut:
    """Reject a proposed decision: appends a rejection that supersedes it."""
    project = await projects.get_by_slug(db, slug)
    result = await review.reject(db, actor, project, entry_id, body.reason)
    await db.commit()
    return entry_out(result.entry, project.slug)


@router.post("/projects/{slug}/ledger/entries/{entry_id}/retract", response_model=EntryOut)
async def retract(
    slug: str, entry_id: EntryIdPath, body: Reason, db: Db, principal: LedgerPrincipal
) -> EntryOut:
    """Withdraw an entry (the panel user: any; a session: its own
    non-decision entries). Appends a retraction; nothing is deleted."""
    project = await projects.get_by_slug(db, slug)
    result = await review.retract(db, principal, project, entry_id, body.reason)
    await db.commit()
    return entry_out(result.entry, project.slug)


class ReviewItemOut(BaseModel):
    project: str
    subject: str
    proposal: EntryOut
    # The decision the proposal would replace, if one is accepted.
    accepted: EntryOut | None


@router.get("/ledger/review", response_model=list[ReviewItemOut])
async def review_queue(db: Db, actor: HumanPrincipal) -> list[ReviewItemOut]:
    """Pending proposals across every project, oldest first."""
    return [
        ReviewItemOut(
            project=item.slug,
            subject=item.subject,
            proposal=entry_out(item.proposal, item.slug),
            accepted=entry_out(item.accepted, item.slug) if item.accepted else None,
        )
        for item in await queries.review_queue(db)
    ]


class LedgerHealth(BaseModel):
    # Proposals waiting for a decision (the panel's badge).
    pending_reviews: int
    # Status rows that landed in ephemeral_default: the ledger.partitions job
    # has not run for a while. Should be 0.
    default_partition_rows: int


@router.get("/ledger/health", response_model=LedgerHealth)
async def ledger_health(db: Db, actor: HumanPrincipal) -> LedgerHealth:
    pending = await db.scalar(
        select(func.count())
        .select_from(LedgerCurrent)
        .where(LedgerCurrent.pending_seq.is_not(None))
    )
    return LedgerHealth(
        pending_reviews=int(pending or 0),
        default_partition_rows=await partitions.default_partition_rows(db),
    )


class QuarantineIn(BaseModel):
    # None: every project.
    project: str | None = PydanticField(default=None, max_length=200)
    source_kind: Literal["machine", "session"]
    source_id: str = PydanticField(min_length=1, max_length=200)
    reason: str = PydanticField(default="", max_length=review.MAX_REASON)


class QuarantineOut(BaseModel):
    quarantine_id: str
    project: str | None
    source_kind: str
    source_id: str
    reason: str
    created_at: datetime
    lifted_at: datetime | None


async def _quarantine_out(db: AsyncSession, row: LedgerQuarantine) -> QuarantineOut:
    slug = None
    if row.project_id is not None:
        slug = await db.scalar(select(Project.slug).where(Project.project_id == row.project_id))
    return QuarantineOut(
        quarantine_id=row.quarantine_id,
        project=slug,
        source_kind=row.source_kind,
        source_id=row.source_id,
        reason=row.reason,
        created_at=row.created_at,
        lifted_at=row.lifted_at,
    )


@router.get("/ledger/quarantine", response_model=list[QuarantineOut])
async def list_quarantines(
    db: Db, actor: HumanPrincipal, include_lifted: bool = False
) -> list[QuarantineOut]:
    query = select(LedgerQuarantine).order_by(LedgerQuarantine.created_at.desc())
    if not include_lifted:
        query = query.where(LedgerQuarantine.lifted_at.is_(None))
    return [await _quarantine_out(db, row) for row in await db.scalars(query)]


@router.post(
    "/ledger/quarantine", response_model=QuarantineOut, status_code=status.HTTP_201_CREATED
)
async def quarantine(body: QuarantineIn, db: Db, actor: HumanPrincipal) -> QuarantineOut:
    """Hide a machine's or a session's entries from every agent, at once."""
    project = await projects.get_by_slug(db, body.project) if body.project else None
    row = await review.quarantine(
        db,
        actor,
        project=project,
        source_kind=body.source_kind,
        source_id=body.source_id,
        reason=body.reason,
    )
    await db.commit()
    return await _quarantine_out(db, row)


@router.delete("/ledger/quarantine/{quarantine_id}", response_model=QuarantineOut)
async def lift_quarantine(
    quarantine_id: Annotated[str, Path(max_length=40)], db: Db, actor: HumanPrincipal
) -> QuarantineOut:
    """Lift a quarantine: the entries show again (nothing was deleted)."""
    row = await review.lift(db, actor, quarantine_id)
    await db.commit()
    return await _quarantine_out(db, row)
