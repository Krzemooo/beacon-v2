import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { AuditRow } from "../api/client";
import { FakeEventSource, json, renderWithProviders, routeFetch } from "../test/fakes";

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
