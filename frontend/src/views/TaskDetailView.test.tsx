import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { countdown } from "../tasks";
import {
  FakeEventSource,
  json,
  lease,
  project,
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
    "GET /api/sessions/s1/messages": () => json(200, []),
    "GET /api/sessions": () => json(200, [session({ status: "waiting" })]),
    "DELETE /api/tasks/t1/grants/g1": () => json(204, null),
  });
  renderWithProviders("/tasks/t1");
  const grant = (await screen.findByRole("button", { name: "Revoke Bash" })).closest("li")!;
  expect(grant).toHaveTextContent(/5:0\d left/);
  expect(grant).toHaveTextContent("made at assign");
  // The session's own status sits beside the task's, as a separate badge.
  expect(await screen.findByText("waiting")).toHaveClass("pill-waiting");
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
    "GET /api/sessions/s1/messages": () => json(200, []),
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
    "GET /api/sessions/s1/messages": () => json(200, []),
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

test("loading and a failing server are told apart from a missing task", async () => {
  routeFetch({ "GET /api/tasks/t1": () => new Promise<Response>(() => {}) });
  const loading = renderWithProviders("/tasks/t1");
  expect(await screen.findByText("Loading…")).toBeInTheDocument();
  loading.unmount();

  routeFetch({ "GET /api/tasks/t1": () => json(500, { detail: "database is down" }) });
  renderWithProviders("/tasks/t1");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
});

test("shows the task's facts, brief and a way back to the board", async () => {
  routeFetch({
    "GET /api/tasks/t1": () =>
      json(
        200,
        task({
          project_id: "p1",
          priority: 2,
          attempts: 1,
          depends_on: "t0",
          acceptance: "All tests pass.",
        }),
      ),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/projects": () => json(200, [project({ project_id: "p1", slug: "billing-api" })]),
  });
  renderWithProviders("/tasks/t1");

  expect(await screen.findByRole("heading", { name: "Fix the flaky test" })).toBeInTheDocument();
  expect(await screen.findByText("billing-api")).toBeInTheDocument();
  expect(screen.getByText("Machine").nextElementSibling).toHaveTextContent("any");
  expect(screen.getByText("Attempts").nextElementSibling).toHaveTextContent("1/3");
  expect(screen.getByRole("link", { name: "t0" })).toHaveAttribute("href", "/tasks/t0");
  expect(screen.getByText("Find out why test_x fails.")).toBeInTheDocument();
  expect(screen.getByText("All tests pass.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Back to tasks/ })).toHaveAttribute("href", "/tasks");
});

test("a queued task can be assigned from its page", async () => {
  routeFetch({
    "GET /api/tasks/t1": () => json(200, task()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/tasks": () => json(200, [task()]),
    "GET /api/sessions": () => json(200, [session({ session_id: "good" })]),
  });
  renderWithProviders("/tasks/t1");
  await userEvent.click(await screen.findByRole("button", { name: "Assign to a session" }));
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByText("good")).toBeInTheDocument();
});

test("editing saves the changes and closes the form", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks/t1": () => json(200, task()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/projects": () => json(200, []),
    "PATCH /api/tasks/t1": () => json(200, task({ title: "Renamed" })),
  });
  renderWithProviders("/tasks/t1");
  await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
  const title = screen.getByLabelText("Title");
  expect(title).toHaveValue("Fix the flaky test");
  await userEvent.clear(title);
  await userEvent.type(title, "Renamed");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));

  const [, init] = fetchMock.mock.calls.find(([, i]) => i?.method === "PATCH")!;
  expect(JSON.parse(String(init?.body))).toMatchObject({ title: "Renamed" });
  await waitFor(() => expect(screen.queryByRole("form", { name: "Edit task" })).not.toBeInTheDocument());
});

test("releasing is disabled while it runs and a refusal shows beside the button", async () => {
  let refuse: (response: Response) => void = () => {};
  routeFetch({
    "GET /api/tasks/t1": () => json(200, held()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/sessions/s1/messages": () => json(200, []),
    "POST /api/tasks/t1/release": () =>
      new Promise<Response>((resolve) => {
        refuse = resolve;
      }),
  });
  renderWithProviders("/tasks/t1");
  const release = await screen.findByRole("button", { name: "Release" });
  await userEvent.click(release);
  await waitFor(() => expect(release).toBeDisabled());

  refuse(json(409, { detail: "the task is not held" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("the task is not held");
  expect(release).toBeEnabled();
});

test("a refused grant shows its reason", async () => {
  routeFetch({
    "GET /api/tasks/t1": () => json(200, held({ grants: [] })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/sessions/s1/messages": () => json(200, []),
    "POST /api/tasks/t1/grants": () => json(409, { detail: "permissions are not enabled" }),
  });
  renderWithProviders("/tasks/t1");
  await userEvent.click(await screen.findByRole("button", { name: "Allow for a while" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("permissions are not enabled");
});
