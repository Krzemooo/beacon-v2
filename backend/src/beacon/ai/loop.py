"""The tool loop: one chat turn, from the operator's message to the answer.

``run_turn`` is an *async generator*: it yields ``TurnEvent``s (a status, a
text delta, a tool call, ...) while it works, and the chat route turns each
into one SSE frame. Per round it:

1. builds the history (within the token budget) and asks the model, streamed;
2. passes text deltas on as they arrive and collects the tool calls, whose
   arguments arrive in pieces;
3. if there were tool calls, runs each and appends its result, then goes
   round again; otherwise the turn is done.

Limits: 8 rounds, 3 proposals per turn. Every message is stored as soon as
it is complete, each in its own short transaction. An assistant message is
first stored as ``interrupted`` and updated while it streams, so a crash or
a closed tab leaves it marked, never half-claimed as complete.

Waiting for the model: no chunk within 3 s shows "loading model" (a local
model being loaded); none within 120 s is "offline". The endpoint being down
or answering 502/503/504 is "offline" at once, and nothing is retried or
sent to another model (ADR-033).
"""

import asyncio
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from openai.types.chat import ChatCompletionChunk
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon.ai import budget, fence, prompts, store
from beacon.ai.client import AiClient, AiFailed, AiUnavailable
from beacon.ai.tools import read
from beacon.config import Settings
from beacon.errors import DomainError
from beacon.models import ChatMessage
from beacon.worker import jobs

log = logging.getLogger(__name__)

MAX_ROUNDS = 8
MAX_PROPOSALS = 3
# Module constants, so a test can shorten them.
LOADING_AFTER_SECONDS = 3.0
FIRST_TOKEN_TIMEOUT_SECONDS = 120.0
# How often a streaming answer is saved while it grows.
SAVE_EVERY_SECONDS = 1.0
# How often a wait checks whether the client went away.
TICK_SECONDS = 0.25
PREVIEW_CHARS = 160


@dataclass(frozen=True)
class TurnEvent:
    """One thing that happened in a turn: becomes ``event: kind`` + ``data``."""

    kind: str
    data: dict[str, Any]


class TurnCancelled(Exception):
    """The client went away; stop and mark the answer interrupted."""


class _Loading:
    """Yielded by ``_timed`` when the first chunk is slow."""


LOADING = _Loading()


@dataclass
class TurnState:
    """What a turn knows while it runs, shared with the tool dispatch."""

    conversation_id: str
    model: str
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    ai: AiClient
    # Set by the route when the client disconnects.
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    # Any tool in this turn returned fenced session text.
    read_untrusted: bool = False
    proposals: int = 0
    # The assistant message whose tool calls are being run.
    message_id: str | None = None


@dataclass
class _Call:
    id: str = ""
    name: str = ""
    arguments: str = ""


ActionResult = tuple[read.ToolOutput, list[TurnEvent]]
# Called with (state, call id, tool name, arguments) for a name that is not a
# read tool: the write actions plug in here (ai/executor.py). Returns None
# when the name is not an action either.
ActionDispatch = Callable[[TurnState, str, str, str], Awaitable[ActionResult | None]]
action_dispatch: ActionDispatch | None = None
action_schemas: Callable[[Settings], list[dict[str, Any]]] | None = None


def tool_schemas(settings: Settings) -> list[dict[str, Any]]:
    schemas = [tool.schema() for tool in read.offered(settings)]
    if action_schemas is not None:
        schemas += action_schemas(settings)
    return schemas


# --- history -------------------------------------------------------------------------


def _wire(rows: list[ChatMessage]) -> list[dict[str, Any]]:
    """Stored messages as the API wants them.

    ``action_result`` (Beacon's notice about a proposal) goes as a user
    message starting with "[Beacon]", which the system prompt explains. An
    assistant message's tool calls are only sent together with every one of
    their results; an interrupted answer keeps its text only.
    """
    results = {r.tool_call_id: r for r in rows if r.role == "tool" and r.tool_call_id}
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.role in ("user", "action_result"):
            out.append({"role": "user", "content": row.content or ""})
        elif row.role == "assistant":
            calls = row.tool_calls or []
            complete = row.state == "complete" and all(c.get("id") in results for c in calls)
            if calls and complete:
                out.append(
                    {"role": "assistant", "content": row.content or None, "tool_calls": calls}
                )
                for call in calls:
                    result = results[call["id"]]
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": result.content or "",
                        }
                    )
            elif row.content:
                out.append({"role": "assistant", "content": row.content})
    return out


async def build_messages(db: AsyncSession, state: TurnState) -> list[dict[str, Any]]:
    conversation = await store.get_conversation(db, state.conversation_id)
    rows = list(await store.messages(db, state.conversation_id))
    if conversation.summary and conversation.summary_upto_seq:
        rows = [r for r in rows if r.seq > conversation.summary_upto_seq]
    # Session text read in an earlier turn is still in the model's context,
    # and can still steer it: such a turn counts as having read it.
    if conversation.summary or any(r.untrusted for r in rows):
        state.read_untrusted = True
    system = prompts.ORCHESTRATOR
    if conversation.summary:
        system += f"\n\n{prompts.SUMMARY_NOTE}\n{fence.fence(conversation.summary, 'summary')}"
    head = [{"role": "system", "content": system}]
    tools = tool_schemas(state.settings)
    available = (
        state.settings.ai_context_tokens
        - budget.RESERVE_TOKENS
        - budget.estimate(json.dumps(tools), state.model)
        - budget.message_tokens(head[0], state.model)
    )
    kept, dropped = budget.fit(_wire(rows), available, state.model)
    if dropped:
        log.info("conversation %s: %d older messages left out", state.conversation_id, dropped)
        # Older messages no longer fit: have the worker fold them into the
        # conversation's summary (ai/summaries.py). One job per conversation
        # at a time (the dedupe key); the caller commits.
        await jobs.enqueue(
            db,
            "chat_summarize",
            {"conversation_id": state.conversation_id},
            dedupe_key=f"chat_summarize:{state.conversation_id}:{rows[-1].seq}",
        )
    return head + kept


# --- streaming with a clock ---------------------------------------------------------------


async def _timed(
    chunks: AsyncIterator[ChatCompletionChunk], cancel: asyncio.Event
) -> AsyncIterator[ChatCompletionChunk | _Loading]:
    """``chunks``, plus ``LOADING`` once if the first is slow, AiFailed(offline)
    if it never comes, and TurnCancelled as soon as ``cancel`` is set.

    The next chunk is awaited in its own task, so waiting can be interrupted
    every tick to look at the clock, without cancelling the read itself.
    """
    started = time.monotonic()
    first = True
    told_loading = False
    try:
        while True:
            pending = asyncio.ensure_future(anext(chunks))
            try:
                while not pending.done():
                    await asyncio.wait({pending}, timeout=TICK_SECONDS)
                    if cancel.is_set():
                        raise TurnCancelled()
                    if first and not pending.done():
                        waited = time.monotonic() - started
                        if waited > FIRST_TOKEN_TIMEOUT_SECONDS:
                            raise AiFailed(
                                f"no answer within {FIRST_TOKEN_TIMEOUT_SECONDS:g} s",
                                offline=True,
                            )
                        if waited > LOADING_AFTER_SECONDS and not told_loading:
                            told_loading = True
                            yield LOADING
            except BaseException:
                pending.cancel()
                raise
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            first = False
            yield chunk
    finally:
        # Close the HTTP stream whatever happened.
        aclose = getattr(chunks, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # an already broken stream
                log.debug("closing the model stream failed", exc_info=True)


# --- one turn ------------------------------------------------------------------------------


# `turn`, not `state`: a message has a `state` column, passed in **fields.
async def _save(turn: TurnState, message_id: str, **fields: Any) -> None:
    async with turn.session_factory() as db:
        row = await db.get(ChatMessage, message_id)
        if row is not None:
            for key, value in fields.items():
                setattr(row, key, value)
            await store.announce(db, turn.conversation_id, message_id)
            await db.commit()


async def _append(turn: TurnState, role: str, content: str | None, **fields: Any) -> ChatMessage:
    async with turn.session_factory() as db:
        message = await store.append_message(db, turn.conversation_id, role, content, **fields)
        await db.commit()
        return message


def _preview(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= PREVIEW_CHARS else text[: PREVIEW_CHARS - 1] + "…"


async def dispatch(state: TurnState, call: _Call) -> tuple[read.ToolOutput, list[TurnEvent]]:
    """Run one tool call: a read tool at once, a write action as a proposal."""
    tool = read.READ_TOOLS.get(call.name)
    if tool is not None and tool.enabled(state.settings):
        async with state.session_factory() as db:
            ctx = read.ToolContext(db=db, settings=state.settings, ai=state.ai)
            output = await read.run(ctx, tool, call.arguments)
            # Reads only, but end the transaction cleanly.
            await db.rollback()
        return output, []
    if action_dispatch is not None:
        handled = await action_dispatch(state, call.id, call.name, call.arguments)
        if handled is not None:
            output, events = handled
            return output, events
    names = ", ".join(sorted(t["function"]["name"] for t in tool_schemas(state.settings)))
    return read.refused(f"there is no tool {call.name!r}; the tools are: {names}"), []


async def run_turn(state: TurnState, user_text: str | None) -> AsyncIterator[TurnEvent]:
    """One turn. ``user_text`` None continues the conversation as it is (after
    a proposal was decided, so the model can react)."""
    if user_text is not None:
        await _append(state, "user", user_text)
    yield TurnEvent("status", {"state": "thinking", "detail": None})

    for _round in range(MAX_ROUNDS):
        async with state.session_factory() as db:
            try:
                messages = await build_messages(db, state)
            except budget.OverBudget as exc:
                yield TurnEvent("error", {"kind": "budget", "detail": str(exc)})
                return
            # Only a summary job may have been queued; reads otherwise.
            await db.commit()
        estimated = sum(budget.message_tokens(m, state.model) for m in messages)
        answer = await _append(state, "assistant", "", model=state.model, state="interrupted")
        state.message_id = answer.message_id

        text: list[str] = []
        calls: dict[int, _Call] = {}
        usage: Any = None
        last_save = time.monotonic()
        try:
            stream = state.ai.stream_chat(
                model=state.model,
                messages=messages,
                tools=tool_schemas(state.settings),
                max_tokens=budget.RESERVE_TOKENS,
            )
            async for item in _timed(stream, state.cancel):
                if isinstance(item, _Loading):
                    yield TurnEvent(
                        "status", {"state": "loading_model", "detail": "the model is loading"}
                    )
                    continue
                if item.usage is not None:
                    usage = item.usage
                for choice in item.choices:
                    delta = choice.delta
                    if delta.content:
                        text.append(delta.content)
                        yield TurnEvent("delta", {"text": delta.content})
                    for piece in delta.tool_calls or []:
                        call = calls.setdefault(piece.index, _Call())
                        call.id = piece.id or call.id
                        if piece.function is not None:
                            call.name = piece.function.name or call.name
                            call.arguments += piece.function.arguments or ""
                if time.monotonic() - last_save > SAVE_EVERY_SECONDS:
                    last_save = time.monotonic()
                    await _save(state, answer.message_id, content="".join(text))
        except TurnCancelled:
            await _save(state, answer.message_id, content="".join(text), state="interrupted")
            return
        except (AiFailed, AiUnavailable) as exc:
            await _save(state, answer.message_id, content="".join(text), state="error")
            if isinstance(exc, AiUnavailable):
                yield TurnEvent("status", {"state": "unconfigured", "detail": str(exc)})
            elif exc.offline:
                yield TurnEvent("status", {"state": "offline", "detail": exc.message})
            else:
                yield TurnEvent("error", {"kind": "ai_failed", "detail": exc.message})
            return

        ordered = [calls[i] for i in sorted(calls)]
        for call in ordered:
            # Some local servers leave the id out; the API needs one to match
            # each result to its call.
            call.id = call.id or f"call_{secrets.token_hex(6)}"
        wire_calls = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": c.arguments},
            }
            for c in ordered
        ]
        prompt_tokens = getattr(usage, "prompt_tokens", None)
        budget.calibrate(state.model, estimated, prompt_tokens)
        await _save(
            state,
            answer.message_id,
            content="".join(text),
            tool_calls=wire_calls or None,
            state="complete",
            prompt_tokens=prompt_tokens,
            completion_tokens=getattr(usage, "completion_tokens", None),
        )
        if not ordered:
            yield TurnEvent(
                "done",
                {
                    "message_id": answer.message_id,
                    "model": state.model,
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": getattr(usage, "completion_tokens", None),
                    },
                },
            )
            return

        for call in ordered:
            if state.cancel.is_set():
                # The calls not run yet get a result too, or the history
                # would hold calls without answers.
                await _append(
                    state,
                    "tool",
                    fence.to_json({"error": "not run: the operator left"}),
                    tool_call_id=call.id,
                    tool_name=call.name,
                )
                continue
            yield TurnEvent(
                "tool_call",
                {"id": call.id, "name": call.name, "args_preview": _preview(call.arguments)},
            )
            try:
                output, events = await dispatch(state, call)
            except DomainError as exc:
                output, events = read.refused(exc.message), []
            if output.untrusted:
                state.read_untrusted = True
            await _append(
                state,
                "tool",
                output.content,
                tool_call_id=call.id,
                tool_name=call.name,
                untrusted=output.untrusted,
            )
            yield TurnEvent(
                "tool_result",
                {"id": call.id, "name": call.name, "ok": output.ok, "preview": output.preview},
            )
            for event in events:
                yield event
        if state.cancel.is_set():
            return

    yield TurnEvent(
        "error",
        {"kind": "loop_limit", "detail": f"stopped after {MAX_ROUNDS} rounds of tool calls"},
    )
