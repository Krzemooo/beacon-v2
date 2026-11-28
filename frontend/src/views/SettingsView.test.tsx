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
