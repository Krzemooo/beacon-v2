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
import { stubViewport } from "../../../test/viewport";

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
const inventory = knowledgeInventory({
  memory: [
    {
      kind: "transcript_window",
      total: 40,
      embedded: 38,
      pending: 2,
      skipped: 0,
      newest_at: "2026-11-28T11:00:00Z",
    },
    {
      kind: "ledger_entry",
      total: 12,
      embedded: 12,
      pending: 0,
      skipped: 3,
      newest_at: "2026-11-28T11:00:00Z",
    },
  ],
});
const base = {
  "GET /api/projects/demo": () => json(200, project()),
  "GET /api/sessions?project=demo": () => json(200, []),
  "GET /api/projects/demo/knowledge": () => json(200, noPages),
  "GET /api/projects/demo/knowledge/inventory": () => json(200, inventory),
  [MEMORY]: () => json(200, { chunks: [], next_before: null }),
};

const explorer = async () => screen.findByRole("region", { name: "Memory" });
const tiles = async () => screen.findByRole("region", { name: "What Beacon keeps" });

test("the tiles count what is kept and link to where it lives", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/knowledge/inventory": () =>
      json(
        200,
        knowledgeInventory({
          ...inventory,
          embedding_enabled: false,
          sessions: { total: 4, last_seen_at: "2026-11-28T11:00:00Z" },
          tasks: { by_status: { queued: 2, done: 3 } },
          ledger: { by_visibility: { shared: 5, private: 1 }, retracted: 1 },
          kb_pages: { shared: 2, not_shared: 7 },
          memory_without_project: 6,
        }),
      ),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const keeps = await tiles();
  const tile = async (name: string) =>
    (await within(keeps).findByRole("link", { name })).closest(".kn-tile") as HTMLElement;

  const tasks = await tile("Tasks");
  expect(within(tasks).getByRole("link")).toHaveAttribute("href", "/tasks?project=demo");
  expect(within(tasks).getByText("5")).toBeInTheDocument();
  expect(within(tasks).getByText("2 queued · 3 done")).toBeInTheDocument();

  const ledger = await tile("Ledger");
  expect(within(ledger).getByRole("link")).toHaveAttribute("href", "/projects/demo?tab=ledger");
  expect(within(ledger).getByText("5 shared · 1 private · 1 retracted")).toBeInTheDocument();

  const kb = await tile("KB pages");
  expect(within(kb).getByRole("link")).toHaveAttribute("href", "/projects/demo?tab=kb");
  expect(within(kb).getByText("of 9 shared")).toBeInTheDocument();

  const memory = within(keeps).getByText("Memory chunks").closest(".kn-tile") as HTMLElement;
  expect(within(memory).getByText("52")).toBeInTheDocument();
  expect(within(memory).getByText("Transcript window 40")).toBeInTheDocument();
  expect(within(memory).getByText("2 waiting for the worker")).toBeInTheDocument();
  expect(within(memory).getByText("3 skipped by search")).toBeInTheDocument();

  expect(within(keeps).getByText(/Embedding is off/)).toBeInTheDocument();
  expect(within(keeps).getByText(/6 chunks belong to no project/)).toBeInTheDocument();
});

test("the list shows where each chunk came from and pages with `before`", async () => {
  routeFetch({
    ...base,
    [MEMORY]: () =>
      json(200, {
        chunks: [
          memoryChunk({ id: 30, preview: "demo > session s1\nnewest words" }),
          memoryChunk({ id: 29 }),
        ],
        next_before: 29,
      }),
    [`${MEMORY}?before=29`]: () =>
      json(200, {
        chunks: [memoryChunk({ id: 10, preview: "oldest" })],
        next_before: null,
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await explorer();
  const item = await within(memory).findByRole("button", { name: /#30/ });
  // The header line is the title, without the project; the rest is the preview.
  expect(within(item).getByText("session s1")).toBeInTheDocument();
  expect(within(item).getByText("newest words")).toBeInTheDocument();

  await userEvent.click(within(memory).getByRole("button", { name: "Load more" }));
  expect(await within(memory).findByRole("button", { name: /#10/ })).toBeInTheDocument();
  expect(within(memory).queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
});

test("filters go to the server, combined, and can be cleared", async () => {
  const fetchMock = routeFetch({
    ...base,
    [MEMORY]: () => json(200, { chunks: [memoryChunk({ id: 30 })], next_before: null }),
    [`${MEMORY}?kind=transcript_window&kind=ledger_entry`]: () =>
      json(200, {
        chunks: [memoryChunk({ id: 7, kind: "ledger_entry" })],
        next_before: null,
      }),
    [`${MEMORY}?kind=transcript_window&kind=ledger_entry&skipped=true`]: () =>
      json(200, { chunks: [], next_before: null }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await explorer();
  await within(memory).findByRole("button", { name: /#30/ });

  // Ticked in the other order, sent in the filter's order.
  await userEvent.click(within(memory).getByRole("checkbox", { name: /^Ledger entry/ }));
  await userEvent.click(within(memory).getByRole("checkbox", { name: /^Transcript window/ }));
  expect(await within(memory).findByRole("button", { name: /#7/ })).toBeInTheDocument();

  await userEvent.click(within(memory).getByRole("radio", { name: /Skipped by search/ }));
  expect(await within(memory).findByText("No chunk passes these filters.")).toBeInTheDocument();

  await userEvent.click(within(memory).getByRole("radio", { name: "Last 7 days" }));
  expect(
    fetchMock.mock.calls.some(([url]) =>
      /\?kind=transcript_window&kind=ledger_entry&skipped=true&since=\d{4}-/.test(String(url)),
    ),
  ).toBe(true);

  await userEvent.click(within(memory).getByRole("button", { name: "Clear filters" }));
  expect(await within(memory).findByRole("button", { name: /#30/ })).toBeInTheDocument();
  expect(within(memory).queryByRole("button", { name: "Clear filters" })).not.toBeInTheDocument();
});

test("a picked chunk opens in full, as text, and the arrows walk the list", async () => {
  const hostile = "demo > session s1\n<script>alert(1)</script> **bold**";
  routeFetch({
    ...base,
    [MEMORY]: () =>
      json(200, {
        chunks: [memoryChunk({ id: 30 }), memoryChunk({ id: 29 })],
        next_before: null,
      }),
    "GET /api/projects/demo/knowledge/memory/30": () =>
      json(200, {
        ...memoryChunk({ id: 30 }),
        content: hostile,
        truncated: true,
        source: { kind: "session", ref: "s1" },
      }),
    "GET /api/projects/demo/knowledge/memory/29": () =>
      json(200, {
        ...memoryChunk({ id: 29 }),
        content: "demo > session s1\nolder text",
        truncated: false,
        source: null,
      }),
  });
  const { router } = renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await explorer();
  expect(within(memory).getByText("Pick a chunk to read it in full.")).toBeInTheDocument();

  const first = await within(memory).findByRole("button", { name: /#30/ });
  await userEvent.click(first);
  expect(first).toHaveAttribute("aria-current", "true");
  expect(router.state.location.search).toBe("?tab=knowledge&item=30");
  const panel = await within(memory).findByRole("article", {
    name: "Chunk 30",
  });
  expect(await within(panel).findByLabelText("Text of chunk 30")).toHaveTextContent(
    "<script>alert(1)</script> **bold**",
  );
  expect(document.querySelector("script, strong")).toBeNull();
  expect(within(panel).getByText(/cut short/)).toBeInTheDocument();
  expect(within(panel).getByRole("link", { name: "Open the session" })).toHaveAttribute(
    "href",
    "/sessions/s1",
  );
  expect(within(panel).getByRole("button", { name: "↑ Newer" })).toBeDisabled();

  // ↓ on the focused item moves to the next one and takes the focus along.
  await userEvent.keyboard("{ArrowDown}");
  const second = within(memory).getByRole("button", { name: /#29/ });
  expect(second).toHaveFocus();
  expect(await within(memory).findByLabelText("Text of chunk 29")).toHaveTextContent("older text");

  await userEvent.click(within(memory).getByRole("button", { name: "↑ Newer" }));
  expect(await within(memory).findByLabelText("Text of chunk 30")).toBeInTheDocument();
});

test("a link with an item opens that chunk", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/knowledge/memory/30": () =>
      json(200, {
        ...memoryChunk({ id: 30 }),
        content: "demo > session s1\nlinked text",
        truncated: false,
        source: null,
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge&item=30");
  expect(await screen.findByLabelText("Text of chunk 30")).toHaveTextContent("linked text");
});

test("a chunk search would skip says why", async () => {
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
  const item = await within(await explorer()).findByRole("button", {
    name: /#30/,
  });
  expect(within(item).getByText("retracted")).toHaveAttribute(
    "title",
    expect.stringMatching(/retracted/),
  );
  expect(within(item).getByText("hidden from chat")).toHaveAttribute(
    "title",
    expect.stringMatching(/audience/),
  );
  expect(within(item).getByText("private")).toBeInTheDocument();
  expect(within(item).getByText("waiting for the worker")).toBeInTheDocument();
});

test("search runs like the chat's, by kind only, and Clear goes back to the list", async () => {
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
        content: "demo > ledger note\n<b>use pytest</b>",
        truncated: false,
      },
    ],
  };
  const fetchMock = routeFetch({
    ...base,
    [MEMORY]: () => json(200, { chunks: [memoryChunk({ id: 30 })], next_before: null }),
    [`${MEMORY}?kind=ledger_entry`]: () => json(200, { chunks: [], next_before: null }),
    "POST /api/projects/demo/knowledge/memory/search": () => json(200, found),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await explorer();
  const search = within(memory).getByRole("search", {
    name: "Search the memory",
  });
  expect(within(search).getByRole("button", { name: "Search" })).toBeDisabled();

  await userEvent.click(within(memory).getByRole("checkbox", { name: /^Ledger entry/ }));
  await userEvent.type(within(search).getByLabelText("Search like the chat"), " tests ");
  await userEvent.click(within(search).getByRole("button", { name: "Search" }));

  const hit = await within(memory).findByRole("button", { name: /#7/ });
  expect(within(hit).getByText("0.421")).toBeInTheDocument();
  expect(within(hit).getByText("<b>use pytest</b>")).toBeInTheDocument();
  expect(document.querySelector("b")).toBeNull();
  expect(
    within(memory).getByText(/Full text only.*the embedder did not answer/),
  ).toBeInTheDocument();
  expect(within(memory).getByRole("radio", { name: /Skipped by search/ })).toBeDisabled();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo/knowledge/memory/search",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ q: "tests", kinds: ["ledger_entry"] }),
    }),
  );

  await userEvent.click(within(search).getByRole("button", { name: "Clear" }));
  expect(await within(memory).findByText("No chunk passes these filters.")).toBeInTheDocument();
  expect(within(memory).getByRole("radio", { name: /Skipped by search/ })).toBeEnabled();
});

test("failed reads are shown as alerts", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/knowledge/inventory": () => json(500, { detail: "inventory broke" }),
    [MEMORY]: () => json(500, { detail: "memory broke" }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  expect(await within(await tiles()).findByRole("alert")).toHaveTextContent("inventory broke");
  expect(await within(await explorer()).findByRole("alert")).toHaveTextContent("memory broke");
});

test("on a phone the list and the chunk take turns", async () => {
  stubViewport(true);
  routeFetch({
    ...base,
    [MEMORY]: () => json(200, { chunks: [memoryChunk({ id: 30 })], next_before: null }),
    "GET /api/projects/demo/knowledge/memory/30": () =>
      json(200, {
        ...memoryChunk({ id: 30 }),
        content: "demo > session s1\nphone text",
        truncated: false,
        source: null,
      }),
  });
  renderWithProviders("/projects/demo?tab=knowledge");
  const memory = await explorer();
  expect(within(memory).getByText("Filters")).toBeInTheDocument();
  await userEvent.click(await within(memory).findByRole("button", { name: /#30/ }));

  expect(await within(memory).findByLabelText("Text of chunk 30")).toHaveTextContent("phone text");
  expect(within(memory).queryByRole("button", { name: /#30/ })).not.toBeInTheDocument();

  await userEvent.click(within(memory).getByRole("button", { name: "← Back to the list" }));
  expect(await within(memory).findByRole("button", { name: /#30/ })).toBeInTheDocument();
});
