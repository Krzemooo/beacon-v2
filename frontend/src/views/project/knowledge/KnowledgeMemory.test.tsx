import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { KnowledgeOverview, MemorySearch } from "../../../api/kb";
import {
  FakeEventSource,
  json,
  knowledgeInventory,
  memoryChunk,
  project,
  renderWithProviders,
  routeFetch,
} from "../../../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const MEMORY = "GET /api/projects/demo/knowledge/memory";
const noPages: KnowledgeOverview = {
  embedding_enabled: true,
  pages: [],
  shared_total: 0,
  not_shared: 0,
};
const base = {
  "GET /api/projects/demo": () => json(200, project()),
  "GET /api/sessions?project=demo": () => json(200, []),
  "GET /api/projects/demo/knowledge": () => json(200, noPages),
  "GET /api/projects/demo/knowledge/inventory": () => json(200, knowledgeInventory()),
  [MEMORY]: () => json(200, { chunks: [], next_before: null }),
};

const card = async (name: string) => screen.findByRole("region", { name });
const searchForm = async () => screen.findByRole("form", { name: "Search like the chat" });

test("the inventory counts what is kept and links to where it lives", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/knowledge/inventory": () =>
      json(
        200,
        knowledgeInventory({
          embedding_enabled: false,
          sessions: { total: 4, last_seen_at: "2026-11-28T11:00:00Z" },
          tasks: { by_status: { open: 2, done: 3 } },
          ledger: { by_visibility: { shared: 5, private: 1 }, retracted: 1 },
          kb_pages: { shared: 2, not_shared: 7 },
          memory: [
            {
              kind: "ledger_entry",
              total: 12,
              embedded: 9,
              pending: 3,
              newest_at: "2026-11-28T11:00:00Z",
            },
          ],
          memory_without_project: 6,
        }),
      ),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const keeps = await card("What Beacon keeps");
  const row = async (name: string) =>
    (await within(keeps).findByRole("link", { name })).closest("tr")!;

  const tasks = await row("Tasks");
  expect(within(tasks).getByRole("link", { name: "Tasks" })).toHaveAttribute(
    "href",
    "/tasks?project=demo",
  );
  expect(within(tasks).getByText("5")).toBeInTheDocument();
  expect(within(tasks).getByText("2 open · 3 done")).toBeInTheDocument();

  const sessions = await row("Sessions");
  expect(within(sessions).getByText("4")).toBeInTheDocument();
  expect(within(sessions).getByText(/ago$/)).toBeInTheDocument();

  const ledger = await row("Ledger");
  expect(within(ledger).getByRole("link")).toHaveAttribute("href", "/projects/demo?tab=ledger");
  expect(within(ledger).getByText("6")).toBeInTheDocument();
  expect(within(ledger).getByText("5 shared · 1 private · 1 retracted")).toBeInTheDocument();

  const kb = await row("KB pages");
  expect(within(kb).getByRole("link")).toHaveAttribute("href", "/projects/demo?tab=kb");
  expect(within(kb).getByText("2 shared · 7 not shared")).toBeInTheDocument();

  const memory = within(keeps).getByText("Ledger entry chunks").closest("tr")!;
  expect(within(memory).getByText("12")).toBeInTheDocument();
  expect(within(memory).getByText("9 embedded · 3 pending")).toBeInTheDocument();

  expect(within(keeps).getByText(/Embedding is off/)).toBeInTheDocument();
  expect(within(keeps).getByText(/6 chunks belong to no project/)).toBeInTheDocument();
});

test("the memory list pages with `before` and refetches for a kind", async () => {
  const fetchMock = routeFetch({
    ...base,
    [MEMORY]: () =>
      json(200, {
        chunks: [memoryChunk({ id: 30, preview: "newest" }), memoryChunk({ id: 29 })],
        next_before: 29,
      }),
    [`${MEMORY}?before=29`]: () =>
      json(200, {
        chunks: [memoryChunk({ id: 10, preview: "oldest" })],
        next_before: null,
      }),
    [`${MEMORY}?kind=ledger_entry`]: () =>
      json(200, {
        chunks: [
          memoryChunk({
            id: 7,
            kind: "ledger_entry",
            preview: "a ledger note",
          }),
        ],
        next_before: null,
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await card("Memory");
  expect(await within(memory).findByText("newest")).toBeInTheDocument();

  await userEvent.click(within(memory).getByRole("button", { name: "Load more" }));
  expect(await within(memory).findByText("oldest")).toBeInTheDocument();
  expect(within(memory).getByText("newest")).toBeInTheDocument();
  expect(within(memory).queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();

  await userEvent.selectOptions(within(memory).getByLabelText("Kind"), "ledger_entry");
  expect(await within(memory).findByText("a ledger note")).toBeInTheDocument();
  expect(within(memory).queryByText("newest")).not.toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo/knowledge/memory?kind=ledger_entry",
    expect.anything(),
  );
});

test("opening a chunk shows its text literally and links to its source", async () => {
  const hostile = "<script>alert(1)</script> **bold** [x](javascript:alert(1))";
  routeFetch({
    ...base,
    [MEMORY]: () => json(200, { chunks: [memoryChunk({ id: 30 })], next_before: null }),
    "GET /api/projects/demo/knowledge/memory/30": () =>
      json(200, {
        ...memoryChunk({ id: 30 }),
        content: hostile,
        truncated: true,
        source: { kind: "session", ref: "s1" },
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await card("Memory");
  const toggle = await within(memory).findByRole("button", {
    name: "Chunk 30",
  });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(toggle);

  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(await within(memory).findByLabelText("Text of chunk 30")).toHaveTextContent(hostile);
  expect(document.querySelector("script, strong")).toBeNull();
  expect(within(memory).getByText(/cut short/)).toBeInTheDocument();
  expect(within(memory).getByRole("link", { name: "Open the session" })).toHaveAttribute(
    "href",
    "/sessions/s1",
  );

  await userEvent.click(toggle);
  expect(within(memory).queryByLabelText("Text of chunk 30")).not.toBeInTheDocument();
});

test("a chunk search would skip shows why", async () => {
  routeFetch({
    ...base,
    [MEMORY]: () =>
      json(200, {
        chunks: [
          memoryChunk({
            kind: "ledger_entry",
            visibility: "private",
            embedded: false,
            excluded: ["retracted", "audience"],
          }),
        ],
        next_before: null,
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await card("Memory");
  const row = (await within(memory).findByRole("button", { name: "Chunk 30" })).closest("tr")!;
  expect(within(row).getByText("retracted")).toHaveAttribute(
    "title",
    expect.stringMatching(/retracted/),
  );
  expect(within(row).getByText("hidden from chat")).toHaveAttribute(
    "title",
    expect.stringMatching(/audience/),
  );
  expect(within(row).getByText("private")).toBeInTheDocument();
  expect(within(row).getByText(/waiting for the worker/)).toBeInTheDocument();
});

test("search runs like the chat's and shows the mode and the hits as text", async () => {
  const found: MemorySearch = {
    mode: "text_only",
    note: "the embedder did not answer in time",
    hits: [
      {
        id: 7,
        kind: "ledger_entry",
        source_id: "e1",
        session_id: null,
        source_at: "2026-11-28T11:00:00Z",
        score: 0.4213,
        content: "<b>use pytest</b>",
        truncated: false,
      },
    ],
  };
  const fetchMock = routeFetch({
    ...base,
    "POST /api/projects/demo/knowledge/memory/search": () => json(200, found),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const search = await searchForm();
  const submit = within(search).getByRole("button", { name: "Search" });
  expect(submit).toBeDisabled();

  await userEvent.type(within(search).getByLabelText("Query"), " tests ");
  await userEvent.click(within(search).getByLabelText("Ledger entry"));
  await userEvent.click(submit);

  expect(await within(search).findByText(/Full text only/)).toBeInTheDocument();
  expect(within(search).getByText(/the embedder did not answer in time/)).toBeInTheDocument();
  expect(within(search).getByText("<b>use pytest</b>")).toBeInTheDocument();
  expect(within(search).getByText(/0\.421/)).toBeInTheDocument();
  expect(document.querySelector("b")).toBeNull();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo/knowledge/memory/search",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ q: "tests", kinds: ["ledger_entry"] }),
    }),
  );
});

test("failed reads and a failed search are shown as alerts", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/knowledge/inventory": () => json(500, { detail: "inventory broke" }),
    [MEMORY]: () => json(500, { detail: "memory broke" }),
    "POST /api/projects/demo/knowledge/memory/search": () =>
      json(422, { detail: "query too long" }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  expect(await within(await card("What Beacon keeps")).findByRole("alert")).toHaveTextContent(
    "inventory broke",
  );
  expect(await within(await card("Memory")).findByRole("alert")).toHaveTextContent("memory broke");

  const search = await searchForm();
  await userEvent.type(within(search).getByLabelText("Query"), "tests");
  await userEvent.click(within(search).getByRole("button", { name: "Search" }));
  expect(await within(search).findByRole("alert")).toHaveTextContent("query too long");
});
