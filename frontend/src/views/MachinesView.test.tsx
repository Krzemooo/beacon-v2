import { screen, waitFor, within } from "@testing-library/react";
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
    audience: "cloud",
    agent: { enabled: false, available: true, state: "not_installed" },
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

test("add machine enrolls for the cloud audience by default", async () => {
  const fetchMock = routeFetch({
    "GET /api/machines": () => json(200, []),
    "POST /api/enrollments": () =>
      json(201, { token: "be_abc", expires_at: "2026-11-21T12:30:00Z", command: "sh be_abc" }),
  });
  renderWithProviders("/machines");
  expect(screen.getByRole("radio", { name: /Cloud model/ })).toBeChecked();
  await userEvent.click(screen.getByRole("button", { name: "Add machine" }));
  await screen.findByText("sh be_abc");

  const call = fetchMock.mock.calls.find(([url]) => url === "/api/enrollments")!;
  expect(JSON.parse(call[1]!.body as string)).toEqual({ audience: "cloud" });
});

test("add machine sends the chosen audience", async () => {
  const fetchMock = routeFetch({
    "GET /api/machines": () => json(200, []),
    "POST /api/enrollments": () =>
      json(201, { token: "be_abc", expires_at: "2026-11-21T12:30:00Z", command: "sh be_abc" }),
  });
  renderWithProviders("/machines");
  await userEvent.click(screen.getByRole("radio", { name: /Local model on my network/ }));
  await userEvent.click(screen.getByRole("button", { name: "Add machine" }));
  await screen.findByText("sh be_abc");

  const call = fetchMock.mock.calls.find(([url]) => url === "/api/enrollments")!;
  expect(JSON.parse(call[1]!.body as string)).toEqual({ audience: "lan" });
});

test("the list shows each machine's audience", async () => {
  routeFetch({
    "GET /api/machines": () =>
      json(200, [
        machine(),
        machine({ machine_id: "m2", name: "homelab", audience: "lan" }),
      ]),
  });
  renderWithProviders("/machines");
  const cloudRow = (await screen.findByText("studio")).closest("tr")!;
  const lanRow = screen.getByText("homelab").closest("tr")!;
  expect(within(cloudRow).getByLabelText("Audience of studio")).toHaveValue("cloud");
  expect(within(lanRow).getByLabelText("Audience of homelab")).toHaveValue("lan");
});

test("narrowing a machine to cloud patches it at once and updates the list", async () => {
  const fetchMock = routeFetch({
    "GET /api/machines": () => json(200, [machine({ audience: "lan" })]),
    "PATCH /api/machines/m1": () => json(200, machine({ audience: "cloud" })),
  });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;
  await userEvent.selectOptions(within(row).getByLabelText("Audience of studio"), "cloud");

  await waitFor(() =>
    expect(within(row).getByLabelText("Audience of studio")).toHaveValue("cloud"),
  );
  const call = fetchMock.mock.calls.find(([url]) => url === "/api/machines/m1")!;
  expect(call[1]).toMatchObject({ method: "PATCH" });
  expect(JSON.parse(call[1]!.body as string)).toEqual({ audience: "cloud" });
});

test("widening a machine to lan asks first, then patches", async () => {
  const fetchMock = routeFetch({
    "GET /api/machines": () => json(200, [machine()]),
    "PATCH /api/machines/m1": () => json(200, machine({ audience: "lan" })),
  });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;

  await userEvent.selectOptions(within(row).getByLabelText("Audience of studio"), "lan");
  expect(fetchMock).not.toHaveBeenCalledWith("/api/machines/m1", expect.anything());
  expect(within(row).getByLabelText("Audience of studio")).toHaveValue("cloud");

  await userEvent.click(within(row).getByRole("button", { name: "Allow lan for studio" }));
  await waitFor(() => expect(within(row).getByLabelText("Audience of studio")).toHaveValue("lan"));
  const call = fetchMock.mock.calls.find(([url]) => url === "/api/machines/m1")!;
  expect(JSON.parse(call[1]!.body as string)).toEqual({ audience: "lan" });
});

test("cancelling the widening leaves the machine alone", async () => {
  const fetchMock = routeFetch({ "GET /api/machines": () => json(200, [machine()]) });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;

  await userEvent.selectOptions(within(row).getByLabelText("Audience of studio"), "lan");
  await userEvent.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(within(row).queryByRole("button", { name: "Allow lan for studio" })).toBeNull();
  expect(fetchMock).not.toHaveBeenCalledWith("/api/machines/m1", expect.anything());
});

test("a failed audience change is shown", async () => {
  routeFetch({
    "GET /api/machines": () => json(200, [machine({ audience: "lan" })]),
    "PATCH /api/machines/m1": () => json(409, { detail: "machine is revoked" }),
  });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;
  await userEvent.selectOptions(within(row).getByLabelText("Audience of studio"), "cloud");
  expect(await screen.findByRole("alert")).toHaveTextContent("machine is revoked");
});

test("a revoked machine's audience cannot be changed", async () => {
  routeFetch({
    "GET /api/machines": () =>
      json(200, [machine({ audience: "lan", revoked_at: "2026-11-21T11:00:00Z" })]),
  });
  renderWithProviders("/machines");
  const row = (await screen.findByText("studio")).closest("tr")!;
  expect(within(row).queryByLabelText("Audience of studio")).toBeNull();
  expect(within(row).getByText("lan")).toBeInTheDocument();
});
