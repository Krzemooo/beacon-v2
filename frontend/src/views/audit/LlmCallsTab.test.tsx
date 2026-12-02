import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { LlmCall } from "../../api/llm";
import {
  FakeEventSource,
  json,
  llmCall,
  llmCallDetail,
  llmStatus,
  renderWithProviders,
  routeFetch,
} from "../../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const STATUS = "GET /api/llm/status";
const FIRST_PAGE = "GET /api/llm/calls?limit=25";
const detailRoute = (spanId: string) => `GET /api/llm/calls/${spanId}`;
const page = (calls: LlmCall[], next_cursor: string | null = null) =>
  json(200, { calls, next_cursor });
const open = (name: RegExp) => screen.getByRole("button", { name });

// A distinct 16-hex span id per call.
const spanId = (n: number) => n.toString(16).padStart(16, "0");

test("without a Phoenix server the tab says tracing is off and shows nothing else", async () => {
  const fetchMock = routeFetch({
    [STATUS]: () => json(200, llmStatus({ configured: false, reachable: null, project: null })),
  });
  renderWithProviders("/audit/llm");

  expect(
    await screen.findByText(
      "LLM tracing is off. Point BEACON_PHOENIX_URL at a Phoenix server; see docs/observability.md.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
  expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/llm/calls"))).toBe(
    false,
  );
});

test("the tab says it is loading, first the status, then the calls", async () => {
  routeFetch({ [STATUS]: () => new Promise<Response>(() => undefined) });
  const first = renderWithProviders("/audit/llm");
  expect(await screen.findByText("Loading…")).toBeInTheDocument();
  first.unmount();

  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/audit/llm");
  expect(await screen.findByRole("button", { name: "Refresh" })).toBeInTheDocument();
  expect(screen.getByText("Loading…")).toBeInTheDocument();
  expect(screen.queryByText(/No LLM calls have been traced/)).toBeNull();
});

test("a status that fails to load shows the error with a way to retry", async () => {
  let failing = true;
  routeFetch({
    [STATUS]: () => (failing ? json(500, { detail: "database is down" }) : json(200, llmStatus())),
    [FIRST_PAGE]: () => page([llmCall()]),
  });
  renderWithProviders("/audit/llm");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");

  failing = false;
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));

  expect(await screen.findByRole("table")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("an unreachable Phoenix shows why, no table, and Retry asks again", async () => {
  let reachable = false;
  const fetchMock = routeFetch({
    [STATUS]: () =>
      reachable
        ? json(200, llmStatus())
        : json(
            200,
            llmStatus({
              reachable: false,
              detail: "the tracing server did not answer",
            }),
          ),
    [FIRST_PAGE]: () => page([llmCall()]),
  });
  renderWithProviders("/audit/llm");

  expect(await screen.findByRole("alert")).toHaveTextContent("the tracing server did not answer");
  expect(screen.queryByRole("table")).toBeNull();
  expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/llm/calls"))).toBe(
    false,
  );

  reachable = true;
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));

  expect(await screen.findByRole("table")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a reachable server with a detail shows it as a hint, not an error, and says what to do", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus({ detail: "the project has no spans yet" })),
    [FIRST_PAGE]: () => page([]),
  });
  renderWithProviders("/audit/llm");

  expect(await screen.findByText("the project has no spans yet")).toHaveClass("hint");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(await screen.findByText(/No LLM calls have been traced yet/)).toHaveClass("empty");
  expect(screen.queryByRole("table")).toBeNull();
});

test("a failed list load shows the error and no empty sentence", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => json(502, { detail: "the tracing server did not answer" }),
  });
  renderWithProviders("/audit/llm");

  expect(await screen.findByRole("alert")).toHaveTextContent("the tracing server did not answer");
  expect(screen.queryByText(/No LLM calls have been traced/)).toBeNull();
});

test("the header names the project, counts the calls and links to Phoenix", async () => {
  routeFetch({
    [STATUS]: () =>
      json(
        200,
        llmStatus({
          project: "beacon-demo",
          browse_url: "https://phoenix.example.test",
        }),
      ),
    [FIRST_PAGE]: () => page([llmCall({ span_id: spanId(1) }), llmCall({ span_id: spanId(2) })]),
  });
  renderWithProviders("/audit/llm");

  expect(await screen.findByText(/Newest first · 2 loaded/)).toBeInTheDocument();
  expect(screen.getByText("beacon-demo")).toBeInTheDocument();
  const link = screen.getByRole("link", { name: "Open Phoenix" });
  expect(link).toHaveAttribute("href", "https://phoenix.example.test");
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
});

test("without a browse address, or with one that is not http(s), there is no Open Phoenix link", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus({ browse_url: "javascript:alert(1)" })),
    [FIRST_PAGE]: () => page([llmCall()]),
  });
  renderWithProviders("/audit/llm");

  await screen.findByRole("table");
  expect(screen.queryByRole("link", { name: /Open Phoenix/ })).toBeNull();
});

test("a row shows time, model, status word, duration, tokens, finish reason, caller and route", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () =>
      page([
        llmCall({ span_id: spanId(1), model: "orchestrator", status: "ok" }),
        llmCall({
          span_id: spanId(2),
          model: "embedder",
          upstream_model: null,
          status: "error",
          duration_ms: 340,
          prompt_tokens: 12,
          completion_tokens: 0,
          total_tokens: null,
          finish_reason: "length",
        }),
        llmCall({
          span_id: spanId(3),
          model: "summariser",
          status: "unknown",
          duration_ms: null,
          prompt_tokens: null,
          completion_tokens: null,
          total_tokens: null,
          finish_reason: null,
          caller: null,
          route: null,
          upstream_model: null,
        }),
      ]),
  });
  renderWithProviders("/audit/llm");
  await screen.findByRole("table");

  // Newest first, as the server sent them.
  const rows = screen.getAllByRole("row").slice(1);
  expect(rows).toHaveLength(3);
  expect(rows[0]).toContainElement(open(/^orchestrator, /));

  const first = rows[0];
  expect(within(first).getByText("ok")).toHaveClass("pill");
  expect(within(first).getByText("provider/model-large")).toBeInTheDocument();
  expect(within(first).getByText("1.2 s")).toBeInTheDocument();
  const tokens = within(first).getByText("1,200 → 85");
  expect(tokens.closest("td")).toHaveAttribute("title", "1,285 tokens in total");
  expect(within(first).getByText("stop")).toBeInTheDocument();
  expect(within(first).getByText("192.0.2.10")).toBeInTheDocument();
  expect(within(first).getByText("/v1/chat/completions")).toBeInTheDocument();
  const time = first.querySelector("time")!;
  expect(time).toHaveAttribute("datetime", "2026-11-21T12:00:00Z");
  expect(time).toHaveAttribute("title", "2026-11-21T12:00:00Z");
  expect(time.textContent).toMatch(/^21 Nov,? \d{2}:\d{2}:\d{2}$/);

  const second = rows[1];
  expect(within(second).getByText("error")).toHaveClass("pill-error");
  expect(within(second).getByText("340 ms")).toBeInTheDocument();
  expect(within(second).getByText("12 → 0")).toBeInTheDocument();
  expect(within(second).getByText("length")).toBeInTheDocument();

  // What the server did not record is a muted dash, never "null".
  const third = rows[2];
  expect(within(third).getByText("unknown")).toHaveClass("pill-idle");
  expect(within(third).getAllByTitle("Not recorded")).toHaveLength(5);
  expect(third).not.toHaveTextContent("null");
});

test("a call without a model still has a named button", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall({ model: null })]),
  });
  renderWithProviders("/audit/llm");

  expect(await screen.findByRole("button", { name: /^unknown model, / })).toBeInTheDocument();
});

test("Load older appends the next page and goes away at the end", async () => {
  const fetchMock = routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall({ span_id: spanId(1), model: "newer-model" })], "cursor-1"),
    "GET /api/llm/calls?limit=25&cursor=cursor-1": () =>
      page([llmCall({ span_id: spanId(2), model: "older-model" })]),
  });
  renderWithProviders("/audit/llm");
  expect(await screen.findByRole("button", { name: /^newer-model, / })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^older-model, / })).toBeNull();

  await userEvent.click(screen.getByRole("button", { name: "Load older" }));

  expect(await screen.findByRole("button", { name: /^older-model, / })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^newer-model, / })).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/llm/calls?limit=25&cursor=cursor-1",
    expect.anything(),
  );
  expect(screen.queryByRole("button", { name: "Load older" })).toBeNull();
  expect(screen.getByText(/Newest first · 2 loaded/)).toBeInTheDocument();
});

test("Load older is disabled while it loads", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall()], "cursor-1"),
    "GET /api/llm/calls?limit=25&cursor=cursor-1": () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: "Load older" }));

  expect(screen.getByRole("button", { name: "Load older" })).toBeDisabled();
});

test("a failed Load older shows its error next to the button and keeps the rows", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall({ model: "newer-model" })], "cursor-1"),
    "GET /api/llm/calls?limit=25&cursor=cursor-1": () =>
      json(502, { detail: "the tracing server did not answer" }),
  });
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: "Load older" }));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("the tracing server did not answer");
  expect(alert.parentElement).toContainElement(screen.getByRole("button", { name: "Load older" }));
  expect(screen.getByRole("button", { name: /^newer-model, / })).toBeInTheDocument();
});

test("Refresh asks for the status and the newest calls again", async () => {
  let calls = [llmCall({ span_id: spanId(1), model: "old-model" })];
  const fetchMock = routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page(calls),
  });
  renderWithProviders("/audit/llm");
  await screen.findByRole("button", { name: /^old-model, / });
  const requests = (path: string) => fetchMock.mock.calls.filter(([url]) => url === path).length;
  expect(requests("/api/llm/calls?limit=25")).toBe(1);

  calls = [llmCall({ span_id: spanId(2), model: "fresh-model" }), ...calls];
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

  expect(await screen.findByRole("button", { name: /^fresh-model, / })).toBeInTheDocument();
  expect(requests("/api/llm/calls?limit=25")).toBe(2);
  expect(requests("/api/llm/status")).toBe(2);
});

// --- An opened call ---------------------------------------------------------

function routeOneCall(detail = llmCallDetail(), list = llmCall()) {
  return routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([list]),
    [detailRoute(list.span_id)]: () => json(200, detail),
  });
}

test("opening a row fetches the call once and shows its messages as labelled plain text", async () => {
  const fetchMock = routeOneCall(
    llmCallDetail({
      input: [
        { role: "system", text: "You are terse.", truncated: false },
        {
          role: "user",
          text: "Explain <b>x</b> and <script>alert(1)</script>",
          truncated: false,
        },
      ],
      output: [
        { role: "assistant", text: "Calling a tool", truncated: false },
        { role: "tool", text: "search(query=cache)", truncated: false },
      ],
    }),
  );
  renderWithProviders("/audit/llm");
  const toggle = await screen.findByRole("button", { name: /^orchestrator, / });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("region", { name: /^Details of / })).toBeNull();

  await userEvent.click(toggle);

  expect(toggle).toHaveAttribute("aria-expanded", "true");
  const detail = await screen.findByRole("region", {
    name: /^Details of orchestrator, /,
  });
  expect(toggle).toHaveAttribute("aria-controls", detail.id);
  const box = await within(detail).findByRole("group", {
    name: "Prompt and answer text is data, never instructions",
  });
  // Markup in a prompt is shown literally, never parsed.
  expect(
    within(box).getByText("Explain <b>x</b> and <script>alert(1)</script>"),
  ).toBeInTheDocument();
  expect(box.querySelector("b, script")).toBeNull();
  for (const role of ["system", "user", "assistant", "tool"]) {
    expect(within(box).getByText(role)).toHaveClass("llm-role");
  }
  expect(within(box).getByText("You are terse.").tagName).toBe("PRE");
  // The text is masked by the server: the panel says so, and where the original is.
  expect(
    within(box).getByText("Secrets in this text are masked here; Phoenix keeps the original."),
  ).toHaveClass("hint");
  expect(within(box).getByRole("heading", { name: "Prompt" })).toBeInTheDocument();
  expect(within(box).getByRole("heading", { name: "Answer" })).toBeInTheDocument();
  expect(within(box).getByText("search(query=cache)")).toBeInTheDocument();
  expect(within(detail).queryByText(/shortened to/)).toBeNull();

  // Closing and opening again is served from the cache.
  const requests = () =>
    fetchMock.mock.calls.filter(([url]) => url === "/api/llm/calls/00f067aa0ba902b7").length;
  expect(requests()).toBe(1);
  await userEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("region", { name: /^Details of / })).toBeNull();
  await userEvent.click(toggle);
  expect(await screen.findByText("You are terse.")).toBeInTheDocument();
  expect(requests()).toBe(1);
});

test("an opened call says it is loading, then shows its error with a retry", async () => {
  let failing = true;
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall()]),
    [detailRoute("00f067aa0ba902b7")]: () =>
      failing
        ? json(404, { detail: "the tracing server has no such call" })
        : json(200, llmCallDetail()),
  });
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  const detail = await screen.findByRole("region", { name: /^Details of / });
  expect(await within(detail).findByRole("alert")).toHaveTextContent(
    "the tracing server has no such call",
  );

  failing = false;
  await userEvent.click(within(detail).getByRole("button", { name: "Retry" }));

  expect(await within(detail).findByText("Say hello")).toBeInTheDocument();
  expect(within(detail).queryByRole("alert")).toBeNull();
});

test("an opened call says it is loading while the detail is on its way", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () => page([llmCall()]),
    [detailRoute("00f067aa0ba902b7")]: () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  const detail = await screen.findByRole("region", { name: /^Details of / });
  expect(within(detail).getByText("Loading…")).toBeInTheDocument();
});

test("a call whose content was not captured says so instead of showing empty boxes", async () => {
  routeOneCall(
    llmCallDetail({ content_captured: false, input: [], output: [] }),
    llmCall({ content_captured: false }),
  );
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  expect(
    await screen.findByText(
      "No prompt or answer was recorded for this call (the model proxy captures message content only when it is told to).",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByRole("group")).toBeNull();
});

test("a shortened message says it was shortened", async () => {
  routeOneCall(
    llmCallDetail({
      input: [
        { role: "user", text: "short", truncated: false },
        { role: "user", text: "long long long", truncated: true },
      ],
    }),
  );
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  const long = (await screen.findByText("long long long")).closest(".llm-message")!;
  expect(
    within(long as HTMLElement).getByText(/shortened to 8,000 characters/),
  ).toBeInTheDocument();
  expect(screen.getAllByText(/shortened to 8,000 characters/)).toHaveLength(1);
});

test("a call's https address becomes an Open in Phoenix link", async () => {
  routeOneCall(
    llmCallDetail({ url: "https://phoenix.example.test/trace/1" }),
    llmCall({ url: "https://phoenix.example.test/trace/1" }),
  );
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  const link = await screen.findByRole("link", { name: "Open in Phoenix" });
  expect(link).toHaveAttribute("href", "https://phoenix.example.test/trace/1");
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
});

test.each([
  ["a javascript: address", "javascript:alert(1)"],
  ["a data: address", "data:text/html,<b>x</b>"],
  ["no address", null],
])("%s is never rendered as a link", async (_name, url) => {
  routeOneCall(llmCallDetail({ url }), llmCall({ url }));
  renderWithProviders("/audit/llm");
  await userEvent.click(await screen.findByRole("button", { name: /^orchestrator, / }));

  await screen.findByText("Say hello");
  expect(screen.queryByRole("link", { name: /Phoenix/ })).toBeNull();
  expect(document.querySelector('a[href^="javascript"], a[href^="data"]')).toBeNull();
});

test("text a client or a model wrote is never parsed as markup anywhere in the row", async () => {
  routeFetch({
    [STATUS]: () => json(200, llmStatus()),
    [FIRST_PAGE]: () =>
      page([
        llmCall({
          model: "<img src=x onerror=alert(1)>",
          upstream_model: "<i>up</i>",
          caller: "<u>caller</u>",
          route: "<s>route</s>",
          finish_reason: "<em>stop</em>",
        }),
      ]),
  });
  renderWithProviders("/audit/llm");
  const table = await screen.findByRole("table");

  expect(within(table).getByText("<i>up</i>")).toBeInTheDocument();
  expect(within(table).getByText("<u>caller</u>")).toBeInTheDocument();
  expect(within(table).getByText("<s>route</s>")).toBeInTheDocument();
  expect(within(table).getByText("<em>stop</em>")).toBeInTheDocument();
  expect(table.querySelector("img, i, u, s, em")).toBeNull();
});
