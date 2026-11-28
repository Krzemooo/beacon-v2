import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { AiStatus, ConversationDetail, Proposal } from "../api/chat";
import { FakeEventSource, json, renderWithProviders, routeFetch } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const ON: AiStatus = {
  configured: true,
  reachable: true,
  detail: null,
  default_model: "local-coder",
  fast_model: "local-fast",
  embed_model: null,
  models: ["local-coder", "big-model"],
};

function detail(overrides: Partial<ConversationDetail> = {}): ConversationDetail {
  return {
    conversation_id: "c1",
    title: "What is going on",
    model: null,
    created_at: "2026-11-28T12:00:00Z",
    updated_at: "2026-11-28T12:00:00Z",
    archived_at: null,
    messages: [],
    proposals: [],
    ...overrides,
  };
}

/** An SSE body the test feeds frame by frame. */
function controlledStream() {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  return {
    body,
    send(event: string, data: unknown) {
      controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
    },
    close: () => controller.close(),
  };
}

test("with AI off the chat says so", async () => {
  routeFetch({
    "GET /api/ai/status": () => json(200, { ...ON, configured: false, reachable: null, models: [] }),
    "GET /api/chat/conversations": () => json(200, []),
  });
  renderWithProviders("/chat");
  expect(await screen.findByText(/AI is not configured/)).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
});

test("an answer streams in, with its tool chip, then the stored messages replace it", async () => {
  const stream = controlledStream();
  let stored = detail();
  const fetchMock = routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, []),
    "POST /api/chat/conversations": () => json(201, detail()),
    "GET /api/chat/conversations/c1": () => json(200, stored),
    "POST /api/chat/conversations/c1/messages": () => new Response(stream.body, { status: 200 }),
  });
  renderWithProviders("/chat");
  const box = await screen.findByRole("textbox", { name: "Message" });
  await userEvent.type(box, "What is going on?{Enter}");

  expect(await screen.findByText("What is going on?")).toBeInTheDocument();
  stream.send("status", { state: "thinking", detail: null });
  stream.send("tool_call", { id: "call_1", name: "list_sessions", args_preview: "{}" });
  expect(await screen.findByText("list_sessions")).toBeInTheDocument();
  expect(screen.getByText("running…")).toBeInTheDocument();
  stream.send("tool_result", { id: "call_1", name: "list_sessions", ok: true, preview: "2 sessions" });
  stream.send("delta", { text: "Two sessions " });
  // Visible while the answer is still streaming.
  expect(await screen.findByText(/Two sessions/)).toBeInTheDocument();
  stream.send("delta", { text: "are live." });
  expect(await screen.findByText("Two sessions are live.")).toBeInTheDocument();

  stored = detail({
    messages: [
      message(1, "user", "What is going on?"),
      message(2, "assistant", "Two sessions are live.", { model: "local-coder" }),
    ],
  });
  stream.send("done", { message_id: "m2", model: "local-coder", usage: {} });
  stream.close();
  await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument());
  expect(await screen.findByText("local-coder")).toBeInTheDocument();
  const sent = fetchMock.mock.calls.find(([url, init]) => url.endsWith("/messages") && init?.method === "POST");
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ content: "What is going on?" });
});

test("an offline model shows the offline banner", async () => {
  const stream = controlledStream();
  routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, [detail()]),
    "GET /api/chat/conversations/c1": () => json(200, detail()),
    "POST /api/chat/conversations/c1/messages": () => new Response(stream.body, { status: 200 }),
  });
  renderWithProviders("/chat/c1");
  await userEvent.type(await screen.findByRole("textbox", { name: "Message" }), "hi{Enter}");
  stream.send("status", { state: "offline", detail: "HTTP 503: model host is down" });
  stream.close();
  expect(await screen.findByText(/Orchestrator offline: HTTP 503/)).toBeInTheDocument();
});

test("the model switch offers the configured models", async () => {
  const fetchMock = routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, [detail()]),
    "GET /api/chat/conversations/c1": () => json(200, detail()),
    "PATCH /api/chat/conversations/c1": () => json(200, detail({ model: "big-model" })),
  });
  renderWithProviders("/chat/c1");
  const select = await screen.findByRole("combobox", { name: /Model/ });
  await waitFor(() => expect(select).toBeEnabled());
  await userEvent.selectOptions(select, "big-model");
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/chat/conversations/c1",
      expect.objectContaining({ method: "PATCH", body: JSON.stringify({ model: "big-model" }) }),
    ),
  );
});

function proposal(overrides: Partial<Proposal> = {}): Proposal {
  return {
    proposal_id: "p1",
    conversation_id: "c1",
    message_id: "m2",
    tool_call_id: "call_1",
    action: "stop_session",
    payload: { session_id: "s1" },
    policy: "confirm",
    status: "pending",
    read_untrusted: true,
    decided_by_kind: null,
    decided_at: null,
    executed_at: null,
    expires_at: "2026-11-29T12:00:00Z",
    result: null,
    error: null,
    created_at: "2026-11-28T12:00:00Z",
    ...overrides,
  };
}

test("a pending proposal shows its card; Approve calls the server", async () => {
  let stored = detail({
    messages: [message(1, "user", "stop s1"), message(2, "assistant", "")],
    proposals: [proposal()],
  });
  const fetchMock = routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, [detail()]),
    "GET /api/chat/conversations/c1": () => json(200, stored),
    "POST /api/proposals/p1/approve": () => {
      const done = proposal({ status: "executed", result: { stopped: "s1" } });
      stored = { ...stored, proposals: [done] };
      return json(200, done);
    },
  });
  renderWithProviders("/chat/c1");
  const card = await screen.findByRole("article", { name: "Proposal: stop_session" });
  expect(card).toHaveTextContent("waiting for you");
  expect(card).toHaveTextContent("session_id");
  // The turn read session text: the card says so.
  expect(card).toHaveTextContent("this turn read session text");
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/proposals/p1/approve",
      expect.objectContaining({ method: "POST" }),
    ),
  );
  expect(await screen.findByText("done")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
});

test("a proposal decided elsewhere shows the 409", async () => {
  routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, [detail()]),
    "GET /api/chat/conversations/c1": () =>
      json(200, detail({ proposals: [proposal({ message_id: null })] })),
    "POST /api/proposals/p1/reject": () =>
      json(409, { detail: "this proposal is executed, not pending" }),
  });
  renderWithProviders("/chat/c1");
  await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
  expect(await screen.findByText("this proposal is executed, not pending")).toBeInTheDocument();
});

test("a proposal streamed during a turn shows at once", async () => {
  const stream = controlledStream();
  routeFetch({
    "GET /api/ai/status": () => json(200, ON),
    "GET /api/chat/conversations": () => json(200, [detail()]),
    "GET /api/chat/conversations/c1": () => json(200, detail()),
    "POST /api/chat/conversations/c1/messages": () => new Response(stream.body, { status: 200 }),
  });
  renderWithProviders("/chat/c1");
  await userEvent.type(await screen.findByRole("textbox", { name: "Message" }), "ack s1{Enter}");
  stream.send("proposal", proposal({ action: "ack_session", read_untrusted: false }));
  const card = await screen.findByRole("article", { name: "Proposal: ack_session" });
  expect(card).not.toHaveTextContent("this turn read session text");
  stream.close();
  await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument());
});

function message(
  seq: number,
  role: string,
  content: string,
  overrides: Partial<ConversationDetail["messages"][number]> = {},
): ConversationDetail["messages"][number] {
  return {
    message_id: `m${seq}`,
    seq,
    role,
    content,
    tool_calls: null,
    tool_call_id: null,
    tool_name: null,
    model: null,
    prompt_tokens: null,
    completion_tokens: null,
    untrusted: false,
    state: "complete",
    created_at: "2026-11-28T12:00:00Z",
    ...overrides,
  };
}
