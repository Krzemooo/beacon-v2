"""A fake OpenAI-compatible model server, for tests and for checking the image.

Never a real model in CI. It answers:

* ``GET /v1/models``: the configured model names;
* ``POST /v1/chat/completions``: streamed (SSE) or not, with text deltas and
  tool calls, an injectable first-token delay, per-token delay and 503;
* ``POST /v1/embeddings``: deterministic 1024-d vectors (a bag of hashed
  words, so texts sharing words are close), with seedable vectors for
  "paraphrase" tests and a configurable wrong dimension.

What a chat request gets is, in order: the next scripted ``Reply`` if a test
queued one (``fake.script.append(...)``), else the *rule-based* responder
below, which is enough to click through the panel by hand ("what is going
on?", "create a task ... and give it to a free session", "stop <session>").

In tests it runs in-process through ``httpx2.ASGITransport`` (``use_fake``
in tests/ai_helpers.py). Beside a running image:

    python -m tests.fakes.openai_server --host 0.0.0.0 --port 9999

Every chat and embedding request is logged on stdout with its model, so
"no call to any other model" can be checked from the log.
"""

import argparse
import asyncio
import hashlib
import json
import math
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

DIMENSIONS = 1024
DEFAULT_MODELS = ["test-orchestrator", "test-strong", "test-fast", "test-embed"]


@dataclass
class ToolCall:
    name: str
    # A dict is sent as JSON; a str is sent as it is (to test malformed JSON).
    arguments: dict[str, Any] | str = field(default_factory=dict)
    id: str | None = None


@dataclass
class Reply:
    """One scripted chat completion."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    # An HTTP error instead of an answer (503: "the model is down").
    status: int = 200
    first_token_delay: float | None = None
    token_delay: float | None = None
    # For a non-streamed request (response_format): the message content.
    content: str | None = None


@dataclass
class FakeOpenAI:
    models: list[str] = field(default_factory=lambda: list(DEFAULT_MODELS))
    script: deque[Reply] = field(default_factory=deque)
    # Every chat request body and every embeddings request body, in order.
    chat_requests: list[dict[str, Any]] = field(default_factory=list)
    embed_requests: list[dict[str, Any]] = field(default_factory=list)
    first_token_delay: float = 0.0
    token_delay: float = 0.0
    # Every endpoint answers 503 while True.
    down: bool = False
    embed_down: bool = False
    dimensions: int = DIMENSIONS
    # A text containing a key embeds as that key's vector.
    seeded: dict[str, list[float]] = field(default_factory=dict)
    log: Callable[[str], None] | None = None

    def __post_init__(self) -> None:
        self.app = Starlette(
            routes=[
                Route("/v1/models", self._models, methods=["GET"]),
                Route("/v1/chat/completions", self._chat, methods=["POST"]),
                Route("/v1/embeddings", self._embeddings, methods=["POST"]),
                Route("/health", self._health, methods=["GET"]),
            ]
        )

    def transport(self) -> httpx2.ASGITransport:
        return httpx2.ASGITransport(app=self.app)

    def models_called(self) -> list[str]:
        return [str(r.get("model")) for r in self.chat_requests]

    # --- HTTP ---------------------------------------------------------------------

    async def _health(self, request: Request) -> Response:
        return JSONResponse({"ok": True})

    def _unavailable(self) -> Response:
        return JSONResponse({"error": {"message": "model host is down (fake)"}}, status_code=503)

    async def _models(self, request: Request) -> Response:
        if self.down:
            return self._unavailable()
        return JSONResponse(
            {
                "object": "list",
                "data": [{"id": m, "object": "model", "owned_by": "fake"} for m in self.models],
            }
        )

    async def _chat(self, request: Request) -> Response:
        body = await request.json()
        self.chat_requests.append(body)
        if self.log:
            self.log(f"chat model={body.get('model')} stream={bool(body.get('stream'))}")
        if self.down:
            return self._unavailable()
        reply = self.script.popleft() if self.script else respond(body)
        if reply.status != 200:
            return JSONResponse(
                {"error": {"message": f"scripted HTTP {reply.status}"}}, status_code=reply.status
            )
        first = reply.first_token_delay
        first = self.first_token_delay if first is None else first
        per_token = self.token_delay if reply.token_delay is None else reply.token_delay
        if not body.get("stream"):
            await asyncio.sleep(first)
            return JSONResponse(_completion(body, reply))
        return StreamingResponse(
            _chunks(body, reply, first, per_token), media_type="text/event-stream"
        )

    async def _embeddings(self, request: Request) -> Response:
        body = await request.json()
        self.embed_requests.append(body)
        if self.log:
            self.log(f"embeddings model={body.get('model')} n={len(body.get('input', []))}")
        if self.down or self.embed_down:
            return self._unavailable()
        inputs = body.get("input")
        texts = [inputs] if isinstance(inputs, str) else list(inputs or [])
        data = [
            {"object": "embedding", "index": i, "embedding": self.vector(text)}
            for i, text in enumerate(texts)
        ]
        return JSONResponse(
            {
                "object": "list",
                "model": body.get("model"),
                "data": data,
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            }
        )

    def vector(self, text: str) -> list[float]:
        for key, vector in self.seeded.items():
            if key in text:
                return _resize(vector, self.dimensions)
        return hashed_vector(text, self.dimensions)


def hashed_vector(text: str, dimensions: int = DIMENSIONS) -> list[float]:
    """A bag of words, each word hashed to one coordinate: texts that share
    words point the same way, texts that share none are orthogonal-ish."""
    vector = [0.0] * dimensions
    for word in re.findall(r"\w+", text.lower()):
        digest = hashlib.sha256(word.encode()).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        vector[index] += 1.0 if digest[4] % 2 else -1.0
    if not any(vector):
        vector[0] = 1.0
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector]


def concept(n: int, dimensions: int = DIMENSIONS) -> list[float]:
    """A unit vector along axis ``n``: seed two texts with the same concept
    and they are identical to the fake embedder."""
    vector = [0.0] * dimensions
    vector[n % dimensions] = 1.0
    return vector


def _resize(vector: list[float], dimensions: int) -> list[float]:
    return (vector + [0.0] * dimensions)[:dimensions]


def _completion(body: dict[str, Any], reply: Reply) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": reply.content or reply.text}
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model"),
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _chunk(body: dict[str, Any], delta: dict[str, Any], finish: str | None = None) -> str:
    data = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": body.get("model"),
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(data)}\n\n"


async def _chunks(
    body: dict[str, Any], reply: Reply, first: float, per_token: float
) -> AsyncIterator[str]:
    await asyncio.sleep(first)
    yield _chunk(body, {"role": "assistant", "content": ""})
    # Words, with their spaces, so the client sees the text grow.
    for token in re.findall(r"\S+\s*", reply.text):
        if per_token:
            await asyncio.sleep(per_token)
        yield _chunk(body, {"content": token})
    for index, call in enumerate(reply.tool_calls):
        arguments = (
            call.arguments if isinstance(call.arguments, str) else json.dumps(call.arguments)
        )
        call_id = call.id or f"call_{index}_{hashlib.sha256(arguments.encode()).hexdigest()[:8]}"
        # Split in two, as real servers stream arguments in pieces.
        half = len(arguments) // 2
        start = {"index": index, "id": call_id, "type": "function"}
        yield _chunk(
            body,
            {"tool_calls": [{**start, "function": {"name": call.name, "arguments": ""}}]},
        )
        for piece in (arguments[:half], arguments[half:]):
            yield _chunk(body, {"tool_calls": [{"index": index, "function": {"arguments": piece}}]})
    yield _chunk(body, {}, "tool_calls" if reply.tool_calls else "stop")
    usage = {"prompt_tokens": _prompt_size(body), "completion_tokens": 5, "total_tokens": 0}
    usage["total_tokens"] = usage["prompt_tokens"] + 5
    final = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": body.get("model"),
        "choices": [],
        "usage": usage,
    }
    yield f"data: {json.dumps(final)}\n\n"
    yield "data: [DONE]\n\n"


def _prompt_size(body: dict[str, Any]) -> int:
    return len(json.dumps(body.get("messages", []))) // 4


# --- the rule-based responder ------------------------------------------------------

_SESSION_ID = re.compile(r'"session_id":\s*"([^"]+)"')
_PROPOSAL_ID = re.compile(r'"proposal_id":\s*"([^"]+)"')


def _turn(messages: list[dict[str, Any]]) -> tuple[str, dict[str, str]]:
    """The last human message, and the tool results that followed it by
    tool name (a tool message names only its call id)."""
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        content = message.get("content")
        if message.get("role") == "user" and not str(content).startswith("[Beacon]"):
            names: dict[str, str] = {}
            results: dict[str, str] = {}
            for later in messages[i + 1 :]:
                for call in later.get("tool_calls") or []:
                    names[call["id"]] = call["function"]["name"]
                if later.get("role") == "tool":
                    name = names.get(later.get("tool_call_id", ""), "")
                    results[name] = str(later.get("content", ""))
            return str(content or ""), results
    return "", {}


def respond(body: dict[str, Any]) -> Reply:
    """A tiny, deterministic "model" for clicking through the chat by hand."""
    messages = body.get("messages", [])
    if not body.get("stream"):
        # The summariser and the alert one-liner.
        if body.get("response_format"):
            return Reply(content=json.dumps({"verdict": "working", "line": "Working normally."}))
        return Reply(content="Summary of the earlier conversation.")
    last = messages[-1] if messages else {}
    if last.get("role") == "user" and str(last.get("content", "")).startswith("[Beacon]"):
        return Reply(text="Noted: " + str(last["content"])[9:200])
    asked, by_name = _turn(messages)
    results = list(by_name)
    lower = asked.lower()
    sessions = _SESSION_ID.findall(by_name.get("list_sessions", ""))

    if "create a task" in lower or "create task" in lower:
        title = asked.split(":", 1)[1].strip() if ":" in asked else "Task from the chat"
        title = title.split(" and give")[0][:100] or "Task from the chat"
        if not results:
            return Reply(
                text="I will queue that.",
                tool_calls=[
                    ToolCall("list_sessions", {}),
                    ToolCall("create_task", {"title": title, "brief": f"Please: {title}."}),
                ],
            )
        created = _PROPOSAL_ID.findall(by_name.get("create_task", ""))
        if "give it" in lower and created and "assign_task" not in by_name and sessions:
            return Reply(
                text="And I will give it to a free session.",
                tool_calls=[
                    ToolCall(
                        "assign_task",
                        {"create_proposal_id": created[0], "session_id": sessions[0]},
                    )
                ],
            )
        return Reply(text="Done: the proposals are waiting for you.")
    if lower.startswith("stop") or " stop " in f" {lower} ":
        if not results:
            words = asked.split()
            target = words[-1] if len(words) > 1 else "unknown"
            return Reply(text="", tool_calls=[ToolCall("stop_session", {"session_id": target})])
        outcome = next(iter(by_name.values()), "")
        if "denied" in outcome:
            return Reply(text="I am not allowed to stop sessions (the policy denies it).")
        return Reply(text="I asked to stop it: " + outcome[:200])
    if "going on" in lower or "status" in lower or "sessions" in lower:
        if not results:
            return Reply(text="", tool_calls=[ToolCall("list_sessions", {})])
        if not sessions:
            return Reply(text="No sessions are live right now.")
        return Reply(text="Live sessions: " + ", ".join(sessions) + ".")
    return Reply(text=f"You said: {asked}. I am a fake model, so that is all I can say.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--first-token-delay", type=float, default=0.0)
    parser.add_argument("--token-delay", type=float, default=0.05)
    args = parser.parse_args()
    fake = FakeOpenAI(
        models=[m for m in args.models.split(",") if m],
        first_token_delay=args.first_token_delay,
        token_delay=args.token_delay,
        log=lambda line: print(line, flush=True),
    )
    # Imported here: only the stand-alone server needs it.
    import uvicorn

    uvicorn.run(fake.app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
