import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { AuditRow } from "../api/client";
import { FakeEventSource, json, llmStatus, renderWithProviders, routeFetch } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

function row(id: number): AuditRow {
  return {
    id,
    at: "2026-11-21T12:00:00Z",
    actor_kind: "human",
    actor_id: "owner",
    action: `action.${id}`,
    target: "p1",
    payload_digest: "abc123",
    outcome: "ok",
  };
}

test("an empty log says so", async () => {
  routeFetch({ "GET /api/audit?limit=50": () => json(200, []) });
  renderWithProviders("/audit");
  expect(await screen.findByText(/Nothing has been recorded/)).toBeInTheDocument();
});

test("loads older rows with before_id until a short page", async () => {
  // Ids 100..51 (a full page), then 50..49 (short: nothing older).
  const first = Array.from({ length: 50 }, (_, i) => row(100 - i));
  const fetchMock = routeFetch({
    "GET /api/audit?limit=50": () => json(200, first),
    "GET /api/audit?limit=50&before_id=51": () => json(200, [row(50), row(49)]),
  });
  renderWithProviders("/audit");
  expect(await screen.findByText("action.100")).toBeInTheDocument();
  expect(screen.queryByText("action.50")).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Load older" }));
  expect(await screen.findByText("action.49")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith("/api/audit?limit=50&before_id=51", expect.anything());
  expect(screen.queryByRole("button", { name: "Load older" })).not.toBeInTheDocument();
});

test("the log says it is loading", () => {
  routeFetch({
    "GET /api/audit?limit=50": () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/audit");
  expect(screen.getByText("Loading…")).toBeInTheDocument();
  expect(screen.queryByText(/Nothing has been recorded/)).toBeNull();
});

test("a failed load shows the error and no empty sentence", async () => {
  routeFetch({
    "GET /api/audit?limit=50": () => json(500, { detail: "database is down" }),
  });
  renderWithProviders("/audit");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
  expect(screen.queryByText(/Nothing has been recorded/)).toBeNull();
});

test("a row shows its time, actor, action and outcome as words", async () => {
  routeFetch({
    "GET /api/audit?limit=50": () =>
      json(200, [
        row(2),
        {
          ...row(1),
          outcome: "denied",
          actor_kind: "anonymous",
          actor_id: "192.0.2.1",
        },
      ]),
  });
  renderWithProviders("/audit");
  const first = (await screen.findByText("action.2")).closest("tr")!;
  expect(within(first).getByText("human:owner")).toBeInTheDocument();
  expect(within(first).getByText("ok")).toBeInTheDocument();
  expect(first.querySelector("time")).toHaveAttribute("datetime", "2026-11-21T12:00:00Z");

  const second = screen.getByText("action.1").closest("tr")!;
  expect(within(second).getByText("denied")).toBeInTheDocument();
});

test("the Audit page has an Audit log tab and an LLM calls tab, the log first", async () => {
  routeFetch({
    "GET /api/audit?limit=50": () => json(200, []),
    "GET /api/llm/status": () => json(200, llmStatus({ configured: false })),
  });
  const { router } = renderWithProviders("/audit");
  const tabs = screen.getByRole("navigation", { name: "Audit sections" });
  expect(
    within(tabs)
      .getAllByRole("link")
      .map((link) => link.textContent),
  ).toEqual(["Audit log", "LLM calls"]);
  expect(within(tabs).getByRole("link", { name: "Audit log" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(tabs).getByRole("link", { name: "LLM calls" })).not.toHaveAttribute("aria-current");
  await screen.findByText(/Nothing has been recorded/);

  await userEvent.click(within(tabs).getByRole("link", { name: "LLM calls" }));

  expect(router.state.location.pathname).toBe("/audit/llm");
  expect(await screen.findByText(/LLM tracing is off/)).toBeInTheDocument();
  expect(within(tabs).getByRole("link", { name: "LLM calls" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(tabs).getByRole("link", { name: "Audit log" })).not.toHaveAttribute("aria-current");
  expect(screen.queryByText(/Nothing has been recorded/)).toBeNull();
});

test("the sidebar's Audit item and the breadcrumb stay active on the LLM calls tab", async () => {
  routeFetch({
    "GET /api/llm/status": () => json(200, llmStatus({ configured: false })),
  });
  renderWithProviders("/audit/llm");
  await screen.findByText(/LLM tracing is off/);

  const nav = screen.getByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Audit" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("SystemAudit");
});

test("the log tab does not ask for LLM calls", async () => {
  const fetchMock = routeFetch({
    "GET /api/audit?limit=50": () => json(200, []),
  });
  renderWithProviders("/audit");
  await screen.findByText(/Nothing has been recorded/);
  expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/llm"))).toBe(false);
});
