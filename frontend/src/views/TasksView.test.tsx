import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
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

test("groups tasks into columns and shows the session's status as its own badge", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "q", title: "Queued one" }),
        task({
          task_id: "w",
          title: "Being worked on",
          status: "blocked",
          attempts: 1,
          assignment: lease({ task_id: "w", session_id: "s1" }),
        }),
        task({ task_id: "r", title: "Waiting for review", status: "review" }),
        task({ task_id: "d", title: "Finished", status: "done" }),
      ]),
    "GET /api/sessions": () => json(200, [session({ session_id: "s1", status: "working" })]),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const progress = await screen.findByRole("generic", { name: "in progress" });
  const card = within(progress).getByRole("article", { name: "Being worked on" });
  // Two separate badges: the task is blocked while its session is working.
  expect(within(card).getByTitle("task status")).toHaveTextContent("blocked");
  expect(await within(card).findByText("working")).toHaveClass("chip-working");
  expect(within(card).getByText("1/3")).toBeInTheDocument();
  expect(within(card).getByText("brief pending")).toBeInTheDocument();

  expect(
    within(screen.getByRole("generic", { name: "queued" })).getByText("Queued one"),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("generic", { name: "review" })).getByText("Waiting for review"),
  ).toBeInTheDocument();
  // Closed work is collapsed inside <details>.
  const closed = screen.getByRole("generic", { name: "closed" });
  expect(within(closed).getByText("Finished").closest("details")).not.toHaveAttribute("open");
});

test("the assign dialog lists only matching live sessions and disables busy ones", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "t1", title: "Pinned", machine: "mac-mini", project_id: "p1" }),
        task({
          task_id: "t2",
          title: "Other",
          status: "in_progress",
          assignment: lease({ task_id: "t2", session_id: "busy" }),
        }),
      ]),
    "GET /api/sessions": () =>
      json(200, [
        session({ session_id: "good", project_id: "p1" }),
        session({ session_id: "busy", project_id: "p1" }),
        session({ session_id: "stale", project_id: "p1", stale: true }),
        session({ session_id: "ended", project_id: "p1", status: "done" }),
        session({ session_id: "elsewhere", project_id: "p1", machine: "other-box" }),
        session({ session_id: "otherproject", project_id: "p2" }),
      ]),
    "GET /api/projects": () => json(200, [project({ project_id: "p1" })]),
    "POST /api/tasks/t1/assign": () => json(200, task({ status: "assigned" })),
  });
  renderWithProviders("/tasks");
  const card = await screen.findByRole("article", { name: "Pinned" });
  await userEvent.click(within(card).getByRole("button", { name: "Assign" }));

  const dialog = await screen.findByRole("dialog");
  await within(dialog).findByText("good");
  const listed = within(dialog)
    .getAllByRole("listitem")
    .map((li) => li.querySelector(".mono")?.textContent);
  expect(listed).toEqual(["good", "busy"]);
  const busy = within(dialog).getByText("busy").closest("li")!;
  expect(within(busy).getByRole("button", { name: "Assign" })).toBeDisabled();
  expect(busy).toHaveTextContent("holds “Other”");

  const good = within(dialog).getByText("good").closest("li")!;
  await userEvent.click(within(good).getByRole("button", { name: "Assign" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/tasks/t1/assign",
    expect.objectContaining({ body: JSON.stringify({ session_id: "good" }) }),
  );
});

test("the tool chips refuse patterns and allow-everything before sending", async () => {
  const fetchMock = routeFetch({
    "GET /api/tasks": () => json(200, []),
    "GET /api/projects": () => json(200, []),
    "POST /api/tasks": () => json(201, task({ task_id: "new" })),
    "GET /api/tasks/new": () => json(200, task({ task_id: "new" })),
    "GET /api/tasks/new/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks");
  await userEvent.click(await screen.findByRole("button", { name: "New task" }));
  await userEvent.type(screen.getByLabelText("Title"), "Build it");
  await userEvent.type(screen.getByLabelText("Brief"), "Run make.");

  const toolInput = screen.getByLabelText("Tool name");
  for (const bad of ["*", "Bash(rm:*)", "all"]) {
    await userEvent.clear(toolInput);
    await userEvent.type(toolInput, bad);
    await userEvent.click(screen.getByRole("button", { name: "Add tool" }));
    expect(screen.getByRole("alert")).toBeInTheDocument();
  }
  await userEvent.clear(toolInput);
  await userEvent.type(toolInput, "Bash");
  await userEvent.click(screen.getByRole("button", { name: "Add tool" }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove Bash" })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Create task" }));
  const [, init] = fetchMock.mock.calls.find(([url, i]) => url === "/api/tasks" && i?.method === "POST")!;
  expect(JSON.parse(String(init?.body))).toMatchObject({
    title: "Build it",
    brief: "Run make.",
    permitted_tools: ["Bash"],
    project_id: null,
    machine: null,
  });
  expect(await screen.findByRole("heading", { name: /Fix the flaky test/ })).toBeInTheDocument();
});

test("a task frame on the stream re-reads the board", async () => {
  let title = "Before";
  routeFetch({
    "GET /api/tasks": () => json(200, [task({ title })]),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");
  await screen.findByText("Before");
  title = "After";
  act(() => FakeEventSource.latest().emit("task", { type: "task", task_id: "t1" }));
  expect(await screen.findByText("After")).toBeInTheDocument();
});

test("the sessions board shows the task a session holds", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, [session({ session_id: "s1" })]),
    "GET /api/tasks": () =>
      json(200, [task({ status: "in_progress", assignment: lease({ session_id: "s1" }) })]),
  });
  renderWithProviders("/sessions");
  const chip = await screen.findByRole("link", { name: "task: Fix the flaky test" });
  expect(chip).toHaveAttribute("href", "/tasks/t1");
});
