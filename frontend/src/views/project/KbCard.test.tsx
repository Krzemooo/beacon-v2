import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { AdrRequest, KbWrite, ProjectKb } from "../../api/kb";
import { kbLink } from "../../api/kb";
import {
  FakeEventSource,
  json,
  ledgerEntry,
  project,
  renderWithProviders,
  routeFetch,
} from "../../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const base = {
  "GET /api/projects/demo": () => json(200, project({ kb_path: "projects/demo" })),
  "GET /api/sessions?project=demo": () => json(200, []),
  "GET /api/sessions": () => json(200, []),
  "GET /api/ledger/health": () => json(200, { pending_reviews: 0, default_partition_rows: 0 }),
};

function owned(overrides: Partial<KbWrite> = {}): KbWrite {
  return {
    id: 1,
    path: "projects/demo/80-Agents/digest",
    kind: "digest",
    day: null,
    state: "ok",
    written_at: "2026-11-28T11:00:00Z",
    conflict_at: null,
    last_error: null,
    withheld_count: 0,
    ...overrides,
  };
}

function card(overrides: Partial<ProjectKb> = {}): ProjectKb {
  return {
    kb_path: "projects/demo",
    enabled: true,
    writes_enabled: true,
    browse_url: "https://kb.example",
    last_poll_at: "2026-11-28T11:59:00Z",
    adrs: [
      {
        path: "projects/demo/30-Decisions/ADR-002-pool-size",
        title: "ADR-002: Pool size",
        adr_number: 2,
        status: "accepted",
      },
    ],
    canonical: [{ path: "projects/demo/index", title: "Demo", adr_number: null, status: null }],
    owned: [owned()],
    adr_requests: [],
    ...overrides,
  };
}

test("links pages through the browse URL, encoding each segment", () => {
  expect(kbLink("https://kb.example/", "projects/a b/index")).toBe(
    "https://kb.example/projects/a%20b/index",
  );
  expect(kbLink(null, "projects/demo")).toBeNull();
});

test("the KB tab says when the integration is off", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/kb": () =>
      json(200, card({ enabled: false, writes_enabled: false, owned: [], adrs: [], canonical: [] })),
  });
  renderWithProviders("/projects/demo?tab=kb");
  expect(await screen.findByText(/KB integration is off/)).toBeInTheDocument();
});

test("shows ADRs and pages, and resolves a conflict with Overwrite", async () => {
  let current = card({
    owned: [owned({ state: "conflict", last_error: "edited outside Beacon", withheld_count: 2 })],
  });
  const fetchMock = routeFetch({
    ...base,
    "GET /api/projects/demo/kb": () => json(200, current),
    "POST /api/kb/writes/1/resolve": () => {
      current = card();
      return json(200, owned());
    },
  });
  renderWithProviders("/projects/demo?tab=kb");

  const adr = await screen.findByRole("link", { name: "ADR-002: Pool size" });
  expect(adr).toHaveAttribute(
    "href",
    "https://kb.example/projects/demo/30-Decisions/ADR-002-pool-size",
  );
  expect(screen.getByText(/2 entries withheld \(possible secret\)/)).toBeInTheDocument();
  expect(screen.getByText(/edited outside Beacon/)).toBeInTheDocument();

  await userEvent.click(
    screen.getByRole("button", { name: "Overwrite projects/demo/80-Agents/digest" }),
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/kb/writes/1/resolve",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ action: "overwrite" }) }),
  );
  await vi.waitFor(() => expect(screen.queryByRole("button", { name: /Overwrite/ })).toBeNull());
});

test("read-only KB: only Detach is offered for a conflict", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/kb": () =>
      json(200, card({ writes_enabled: false, owned: [owned({ state: "conflict" })] })),
  });
  renderWithProviders("/projects/demo?tab=kb");
  const overwrite = await screen.findByRole("button", { name: /^Overwrite/ });
  expect(overwrite).toBeDisabled();
  expect(screen.getByRole("button", { name: /^Detach/ })).toBeEnabled();
});

test("a failed ADR request can be retried, and a kb frame refreshes the tab", async () => {
  let requests: AdrRequest[] = [
    {
      id: 7,
      ledger_seq: 4,
      entry_id: "01JD",
      subject: "db/engine",
      state: "failed",
      attempts: 5,
      adr_number: null,
      kb_ref: null,
      error: "the KB could not be reached",
      created_at: "2026-11-28T10:00:00Z",
      done_at: null,
    },
  ];
  const fetchMock = routeFetch({
    ...base,
    "GET /api/projects/demo/kb": () => json(200, card({ adr_requests: requests })),
    "POST /api/kb/adr-requests/7/retry": () => json(200, { ...requests[0], state: "pending" }),
  });
  renderWithProviders("/projects/demo?tab=kb");
  await userEvent.click(await screen.findByRole("button", { name: "Retry ADR for db/engine" }));
  expect(fetchMock).toHaveBeenCalledWith("/api/kb/adr-requests/7/retry", expect.anything());

  requests = [
    {
      ...requests[0],
      state: "created",
      error: null,
      adr_number: 4,
      kb_ref: "projects/demo/30-Decisions/ADR-004-db-engine",
    },
  ];
  act(() => FakeEventSource.latest().emit("kb", { event: "adr_created", project_id: "p1" }));
  const created = await screen.findByRole("link", {
    name: "projects/demo/30-Decisions/ADR-004-db-engine",
  });
  expect(within(created.closest("li") as HTMLElement).getByText("created")).toBeInTheDocument();
});

test("Check asks the KB about the path before saving", async () => {
  const fetchMock = routeFetch({
    ...base,
    "GET /api/kb/validate?path=projects%2Fdemo&project=demo": () =>
      json(200, {
        path: "projects/demo",
        exists: true,
        pages: 7,
        has_decisions: true,
        template_path: "projects/demo/_templates/decision",
        overlaps: [],
      }),
    "GET /api/kb/validate?path=nowhere&project=demo": () =>
      json(422, { detail: "nothing in the KB at 'nowhere'" }),
  });
  renderWithProviders("/projects/demo");
  await userEvent.click(await screen.findByRole("button", { name: "Check" }));
  expect(await screen.findByText(/7 pages, has 30-Decisions/)).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/kb/validate?path=projects%2Fdemo&project=demo",
    expect.anything(),
  );

  const field = screen.getByLabelText("KB path");
  await userEvent.clear(field);
  await userEvent.type(field, "nowhere");
  await userEvent.click(screen.getByRole("button", { name: "Check" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("nothing in the KB at 'nowhere'");
});

test("the review card previews the ADR page an accept would create", async () => {
  const proposal = ledgerEntry({
    id: "01JBBBBBBBBBBBBBBBBBBBBBBB",
    seq: 2,
    type: "decision",
    subject: "db/pool",
    status: "proposed",
    summary: "Pool size 8",
  });
  routeFetch({
    ...base,
    "GET /api/ledger/review": () =>
      json(200, [{ project: "demo", subject: "db/pool", proposal, accepted: null }]),
    "GET /api/projects/demo/decisions/2/adr-preview": () =>
      json(200, {
        path: "projects/demo/30-Decisions/ADR-004-db-pool",
        number: 4,
        template_path: null,
        markdown: "# ADR-004: Pool size 8\n",
      }),
  });
  renderWithProviders("/review");
  await userEvent.click(await screen.findByRole("button", { name: "Preview ADR page" }));
  expect(await screen.findByText(/# ADR-004: Pool size 8/)).toBeInTheDocument();
  expect(screen.getByText("projects/demo/30-Decisions/ADR-004-db-pool")).toBeInTheDocument();
});

test("the settings page shows the KB link's status", async () => {
  routeFetch({
    ...base,
    "GET /api/kb/status": () =>
      json(200, {
        enabled: true,
        writes_enabled: false,
        search_enabled: true,
        adapter: "silverbullet",
        browse_url: null,
        last_poll_at: "2026-11-28T11:59:00Z",
        last_ok_at: "2026-11-28T11:58:00Z",
        last_error: "the KB answered HTTP 502",
        pages_total: 120,
        pages_indexed: 9,
      }),
    "GET /api/settings/action-policies": () => json(200, []),
  });
  renderWithProviders("/settings");
  expect(await screen.findByText("silverbullet")).toBeInTheDocument();
  expect(screen.getByText("off (read-only)")).toBeInTheDocument();
  expect(screen.getByText("120 listed, 9 read")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("the KB answered HTTP 502");
});

test("the settings page when the KB link is off", async () => {
  routeFetch({
    ...base,
    "GET /api/kb/status": () =>
      json(200, {
        enabled: false,
        writes_enabled: false,
        search_enabled: false,
        adapter: null,
        browse_url: null,
        last_poll_at: null,
        last_ok_at: null,
        last_error: null,
        pages_total: 0,
        pages_indexed: 0,
      }),
  });
  renderWithProviders("/settings");
  expect(await screen.findByText(/KB integration is off/)).toBeInTheDocument();
});
