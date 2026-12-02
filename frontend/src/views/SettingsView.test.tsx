import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { ActionPolicy } from "../api/chat";
import { FakeEventSource, json, renderWithProviders, routeFetch } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const policies = { "GET /api/settings/action-policies": () => json(200, [] as ActionPolicy[]) };

function row(action: string, hardFloor: boolean): ActionPolicy {
  return {
    action: action as ActionPolicy["action"],
    description: `does ${action}`,
    policy: "confirm",
    is_default: true,
    hard_floor: hardFloor,
    allowed: hardFloor ? ["confirm", "deny"] : ["auto", "confirm", "deny"],
    updated_at: null,
    updated_by: null,
  };
}

test("the hard floor cannot be set to auto; other actions can", async () => {
  let ack = row("ack_session", false);
  const fetchMock = routeFetch({
    "GET /api/kb/status": () => json(200, { enabled: false }),
    "GET /api/settings/action-policies": () => json(200, [row("start_session", true), ack]),
    "PUT /api/settings/action-policies/ack_session": () => {
      ack = { ...ack, policy: "auto", is_default: false };
      return json(200, ack);
    },
  });
  renderWithProviders("/settings");
  const floor = await screen.findByRole("group", { name: "Policy for start_session" });
  const auto = within(floor).getByRole("radio", { name: "Auto" });
  expect(auto).toBeDisabled();
  expect(auto.closest("label")).toHaveAttribute("title", expect.stringContaining("ADR-037"));
  expect(within(floor).getByRole("radio", { name: "Confirm" })).toBeChecked();

  const group = screen.getByRole("group", { name: "Policy for ack_session" });
  await userEvent.click(within(group).getByRole("radio", { name: "Auto" }));
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/settings/action-policies/ack_session",
      expect.objectContaining({ method: "PUT", body: JSON.stringify({ policy: "auto" }) }),
    ),
  );
  await waitFor(() => expect(within(group).getByRole("radio", { name: "Auto" })).toBeChecked());
});

test("/settings/actions shows the action policies alone", async () => {
  routeFetch({
    "GET /api/settings/action-policies": () => json(200, [row("ack_session", false)]),
  });
  renderWithProviders("/settings/actions");
  expect(await screen.findByRole("group", { name: "Policy for ack_session" })).toBeInTheDocument();
  expect(screen.queryByText("Knowledge base")).not.toBeInTheDocument();
});

test("the KB card explains how to turn the integration on when it is off", async () => {
  routeFetch({ ...policies, "GET /api/kb/status": () => json(200, { enabled: false }) });
  renderWithProviders("/settings");
  expect(await screen.findByText(/KB integration is off/)).toBeInTheDocument();
  expect(screen.getByText("off")).toBeInTheDocument();
});

test("the KB card says it is loading", () => {
  routeFetch({
    ...policies,
    "GET /api/kb/status": () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/settings");
  expect(screen.getAllByText("Loading…").length).toBeGreaterThan(0);
});

test("a failed KB status shows the error", async () => {
  routeFetch({ ...policies, "GET /api/kb/status": () => json(500, { detail: "kb is down" }) });
  renderWithProviders("/settings");
  expect(await screen.findByRole("alert")).toHaveTextContent("kb is down");
});

test("the KB card shows the link's state and a failed poll", async () => {
  routeFetch({
    ...policies,
    "GET /api/kb/status": () =>
      json(200, {
        enabled: true,
        adapter: "wiki",
        browse_url: null,
        writes_enabled: false,
        search_enabled: true,
        last_poll_at: "2026-11-21T12:00:00Z",
        last_ok_at: null,
        last_error: "connection refused",
        pages_total: 12,
        pages_indexed: 10,
      }),
  });
  renderWithProviders("/settings");
  expect(await screen.findByText("enabled")).toBeInTheDocument();
  expect(screen.getByText("off (read-only)")).toBeInTheDocument();
  expect(screen.getByText("12 listed, 10 read")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Last poll failed: connection refused");
});

test("the actions table lists each action with its policy and a default note", async () => {
  routeFetch({
    "GET /api/kb/status": () => json(200, { enabled: false }),
    "GET /api/settings/action-policies": () => json(200, [row("ack_session", false)]),
  });
  renderWithProviders("/settings");
  expect(await screen.findByRole("group", { name: "Policy for ack_session" })).toBeInTheDocument();
  expect(screen.getByText("default")).toBeInTheDocument();
});

test("a failed policy change is shown on its row", async () => {
  routeFetch({
    "GET /api/kb/status": () => json(200, { enabled: false }),
    "GET /api/settings/action-policies": () => json(200, [row("ack_session", false)]),
    "PUT /api/settings/action-policies/ack_session": () =>
      json(409, { detail: "policy is locked" }),
  });
  renderWithProviders("/settings");
  const group = await screen.findByRole("group", { name: "Policy for ack_session" });
  await userEvent.click(within(group).getByRole("radio", { name: "Auto" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("policy is locked");
});
