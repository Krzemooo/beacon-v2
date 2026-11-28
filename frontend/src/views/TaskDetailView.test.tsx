import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { countdown } from "../tasks";
import {
  FakeEventSource,
  json,
  lease,
  renderWithProviders,
  routeFetch,
  session,
  task,
} from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const inFive = () => new Date(Date.now() + 5 * 60_000 + 500).toISOString();

function held(overrides = {}) {
  return task({
    status: "in_progress",
    permitted_tools: ["Bash", "Edit"],
    assignment: lease({ brief_pending: false, delivered_at: "2026-11-21T12:00:05Z" }),
    grants: [
      {
        grant_id: "g1",
        tool: "Bash",
        granted_at: new Date().toISOString(),
        expires_at: inFive(),
        granted_by_kind: "human",
        reason: "assignment",
      },
    ],
    ...overrides,
  });
}

test("countdown", () => {
  const now = Date.parse("2026-11-21T12:00:00Z");
  expect(countdown("2026-11-21T12:04:05Z", now)).toBe("4:05");
  expect(countdown("2026-11-21T11:59:00Z", now)).toBe("expired");
});

test("shows grants with a countdown, and revokes one", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks/t1": () => json(200, held()),
    "GET /api/tasks/t1/assignments": () => json(200, [lease()]),
    "GET /api/sessions": () => json(200, [session({ status: "waiting" })]),
    "DELETE /api/tasks/t1/grants/g1": () => json(204, null),
  });
  renderWithProviders("/tasks/t1");
  const grant = (await screen.findByRole("button", { name: "Revoke Bash" })).closest("li")!;
  expect(grant).toHaveTextContent(/5:0\d left/);
  expect(grant).toHaveTextContent("made at assign");
  // The session's own status sits beside the task's, as a separate badge.
  expect(await screen.findByText("waiting")).toHaveClass("chip-waiting");
  expect(screen.getByTitle("task status")).toHaveTextContent("in progress");

  await userEvent.click(within(grant).getByRole("button", { name: "Revoke Bash" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/tasks/t1/grants/g1",
    expect.objectContaining({ method: "DELETE" }),
  );
});

test("allowing a tool posts the chosen tool", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks/t1": () => json(200, held({ grants: [] })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "POST /api/tasks/t1/grants": () => json(201, {}),
  });
  renderWithProviders("/tasks/t1");
  expect(await screen.findByText(/No live grants/)).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Allow"), "Edit");
  await userEvent.click(screen.getByRole("button", { name: "Allow for a while" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/tasks/t1/grants",
    expect.objectContaining({ body: JSON.stringify({ tool: "Edit" }) }),
  );
});

test("the result is shown as plain text, never as markup", async () => {
  const evil = '<img src=x onerror="alert(1)"><b>bold</b>';
  routeFetch({
    "GET /api/tasks/t1": () => json(200, task({ status: "review", result: evil })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  const { container } = renderWithProviders("/tasks/t1");
  expect(await screen.findByText(evil)).toBeInTheDocument();
  expect(container.querySelector("img")).toBeNull();
  expect(container.querySelector("b")).toBeNull();
});

test("offers only the moves the server allows, and shows a 409", async () => {
  routeFetch({
    "GET /api/tasks/t1": () => json(200, task({ status: "review" })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "POST /api/tasks/t1/status": () =>
      json(409, { detail: "cannot move a review task to done (allowed: ...)" }),
  });
  renderWithProviders("/tasks/t1");
  await screen.findByRole("heading", { name: "Move" });
  const buttons = within(screen.getByRole("heading", { name: "Move" }).parentElement!)
    .getAllByRole("button")
    .map((b) => b.textContent);
  expect(buttons).toEqual(["done", "back to queue", "failed", "cancelled"]);
  await userEvent.click(screen.getByRole("button", { name: "done" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("cannot move");
});

test("a held task can be released", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks/t1": () => json(200, held()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "POST /api/tasks/t1/release": () => json(200, task()),
  });
  renderWithProviders("/tasks/t1");
  await userEvent.click(await screen.findByRole("button", { name: "Release" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/tasks/t1/release",
    expect.objectContaining({ method: "POST" }),
  );
});

test("an unknown task says so", async () => {
  routeFetch({});
  renderWithProviders("/tasks/nope");
  expect(await screen.findByText(/No such task/)).toBeInTheDocument();
});
