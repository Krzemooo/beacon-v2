import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { MachineSummary } from "../api/client";
import { FakeEventSource, json, renderWithProviders, routeFetch } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

function machine(overrides: Partial<MachineSummary> = {}): MachineSummary {
  return {
    machine_id: "m1",
    name: "studio",
    hostname: "studio.local",
    enrolled_at: "2026-11-21T10:00:00Z",
    last_seen_at: null,
    revoked_at: null,
    ...overrides,
  };
}

test("add machine shows the one-time install command", async () => {
  routeFetch({
    "GET /api/machines": () => json(200, []),
    "POST /api/enrollments": () =>
      json(201, {
        token: "be_abc",
        expires_at: "2026-11-21T12:30:00Z",
        command: "curl -fsSL http://beacon/install.sh | sh -s -- be_abc",
      }),
  });
  renderWithProviders("/machines");
  await userEvent.click(screen.getByRole("button", { name: "Add machine" }));
  expect(
    await screen.findByText("curl -fsSL http://beacon/install.sh | sh -s -- be_abc"),
  ).toBeInTheDocument();
});

test("revoking asks first, then revokes", async () => {
  let revoked = false;
  const fetchMock = routeFetch({
    "GET /api/machines": () =>
      json(200, [machine(revoked ? { revoked_at: "2026-11-21T11:00:00Z" } : {})]),
    "POST /api/machines/m1/revoke": () => {
      revoked = true;
      return json(200, machine({ revoked_at: "2026-11-21T11:00:00Z" }));
    },
  });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;

  await userEvent.click(within(row).getByRole("button", { name: "Revoke" }));
  expect(fetchMock).not.toHaveBeenCalledWith("/api/machines/m1/revoke", expect.anything());

  await userEvent.click(within(row).getByRole("button", { name: "Revoke studio" }));
  expect(await within(row).findByText("revoked")).toBeInTheDocument();
});
