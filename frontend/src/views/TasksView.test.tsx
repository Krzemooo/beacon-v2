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

const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const inMinutes = (minutes: number) => new Date(Date.now() + minutes * 60_000 + 500).toISOString();

test("each task lands in the lane of its status, with a count per lane", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "q", title: "Queued one" }),
        task({ task_id: "a", title: "Just assigned", status: "assigned", assignment: lease({ task_id: "a" }) }),
        task({ task_id: "w", title: "Running", status: "in_progress", assignment: lease({ task_id: "w" }) }),
        task({ task_id: "b", title: "Stuck", status: "blocked", assignment: lease({ task_id: "b" }) }),
        task({ task_id: "r", title: "Waiting for review", status: "review" }),
        task({ task_id: "d", title: "Finished", status: "done" }),
        task({ task_id: "f", title: "Broke", status: "failed" }),
        task({ task_id: "c", title: "Dropped", status: "cancelled" }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const queued = await screen.findByRole("region", { name: "Queued" });
  expect(within(queued).getByRole("article", { name: "Queued one" })).toBeInTheDocument();
  expect(within(queued).getByText("Waiting for a session")).toBeInTheDocument();
  expect(queued).toHaveTextContent("1 task");

  const progress = screen.getByRole("region", { name: "In progress" });
  for (const title of ["Just assigned", "Running", "Stuck"]) {
    expect(within(progress).getByRole("article", { name: title })).toBeInTheDocument();
  }
  expect(progress).toHaveTextContent("One session each · 1 blocked");
  expect(progress).toHaveTextContent("3 tasks");

  const review = screen.getByRole("region", { name: "Review" });
  expect(within(review).getByRole("article", { name: "Waiting for review" })).toBeInTheDocument();

  const closed = screen.getByRole("region", { name: "Closed" });
  for (const title of ["Finished", "Broke", "Dropped"]) {
    expect(within(closed).getByRole("article", { name: title })).toBeInTheDocument();
  }
  expect(closed).toHaveTextContent("3 tasks");
});

test("a held task shows its lease, its session apart from the task status, and its tools", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({
          task_id: "w",
          title: "Being worked on",
          status: "blocked",
          project_id: "p1",
          priority: 2,
          attempts: 1,
          permitted_tools: ["Bash", "Edit"],
          assignment: lease({
            task_id: "w",
            session_id: "4f1c9d2a0b7a2",
            machine: "mac-mini",
            lease_expires_at: inMinutes(13),
            brief_pending: false,
          }),
        }),
      ]),
    "GET /api/sessions": () =>
      json(200, [session({ session_id: "4f1c9d2a0b7a2", status: "waiting" })]),
    "GET /api/projects": () => json(200, [project({ project_id: "p1", slug: "billing-api" })]),
  });
  renderWithProviders("/tasks");

  const card = await screen.findByRole("article", { name: "Being worked on" });
  // Two separate signals: the task is blocked while its session is waiting.
  expect(within(card).getByTitle("task status")).toHaveTextContent("blocked");
  expect(await within(card).findByText("waiting")).toHaveClass("pill-waiting");
  expect(await within(card).findByText("billing-api")).toBeInTheDocument();
  expect(within(card).getByText("priority")).toHaveTextContent("priority 2");
  expect(within(card).getByText("attempt")).toHaveTextContent("attempt 1/3");

  const box = within(card).getByRole("group", { name: "Lease" });
  expect(box).toHaveTextContent(/ends in 1[23]:\d\d if quiet/);
  expect(within(box).getByText("4f1c…a2")).toBeInTheDocument();
  expect(within(box).getByText("mac-mini")).toBeInTheDocument();
  expect(box).not.toHaveTextContent("Brief pending");
  expect(within(card).getByText("Permitted tools")).toBeInTheDocument();
  expect(within(card).getByText("Bash")).toHaveClass("chip-tool");
  expect(within(card).getByText("Edit")).toHaveClass("chip-tool");
  // Held work is not offered for assigning.
  expect(within(card).queryByRole("button", { name: "Assign" })).not.toBeInTheDocument();
});

test("a lease about to run out says how long is left, and a pending brief says so", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({
          status: "assigned",
          assignment: lease({ lease_expires_at: inMinutes(3), brief_pending: true }),
        }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const box = await screen.findByRole("group", { name: "Lease" });
  expect(box).toHaveTextContent(/[23]:\d\d left if quiet/);
  expect(box).toHaveTextContent("Brief pending: it reaches the session at its next Stop.");
  // The session is not on the sessions list: say so instead of inventing a status.
  expect(within(box).getByText("unknown")).toBeInTheDocument();
});

test("a queued card can be assigned and names the task it waits for", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "plan", title: "Terraform plan for staging", status: "in_progress", assignment: lease({ task_id: "plan" }) }),
        task({ task_id: "bump", title: "Bump the Postgres image", depends_on: "plan", machine: "api-server" }),
        task({ task_id: "free", title: "Write an ADR" }),
        task({ task_id: "after-done", title: "Follow up", depends_on: "old" }),
        task({ task_id: "old", title: "Old one", status: "done" }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const waiting = await screen.findByRole("article", { name: "Bump the Postgres image" });
  expect(within(waiting).getByText("api-server")).toBeInTheDocument();
  expect(within(waiting).getByRole("link", { name: "Terraform plan for staging" })).toHaveAttribute(
    "href",
    "/tasks/plan",
  );
  expect(within(waiting).getByRole("button", { name: "Assign" })).toBeEnabled();
  expect(
    within(screen.getByRole("article", { name: "Write an ADR" })).queryByText(/Waits for/),
  ).not.toBeInTheDocument();
  // A dependency that is done is not waited for.
  expect(
    within(screen.getByRole("article", { name: "Follow up" })).queryByText(/Waits for/),
  ).not.toBeInTheDocument();
});

test("a review card says who reported and links to the page where it is judged", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({
          task_id: "r1",
          title: "Rewrite the install guide",
          status: "review",
          machine: "studio-laptop",
          updated_at: minutesAgo(11),
        }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const card = await screen.findByRole("article", { name: "Rewrite the install guide" });
  expect(card).toHaveTextContent("Reported done by a session on studio-laptop · 11 min ago");
  expect(within(card).getByRole("link", { name: "Judge it" })).toHaveAttribute("href", "/tasks/r1");
});

test("older closed tasks are folded behind a toggle that summarises how they ended", async () => {
  const closed = [
    task({ task_id: "c1", title: "Newest", status: "done", updated_at: minutesAgo(120) }),
    task({ task_id: "c2", title: "Second", status: "failed", updated_at: minutesAgo(240) }),
    task({ task_id: "c3", title: "Third", status: "done", updated_at: minutesAgo(60 * 30) }),
    task({ task_id: "c4", title: "Fourth", status: "done", updated_at: minutesAgo(60 * 72) }),
    task({ task_id: "c5", title: "Fifth", status: "cancelled", updated_at: minutesAgo(60 * 96) }),
  ];
  routeFetch({
    "GET /api/tasks": () => json(200, closed),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const lane = await screen.findByRole("region", { name: "Closed" });
  expect(lane).toHaveTextContent("5 tasks");
  expect(within(lane).getByRole("article", { name: "Newest" })).toHaveTextContent("Closed 2 h ago");
  expect(within(lane).getByRole("article", { name: "Third" })).toHaveTextContent("Closed yesterday");
  expect(within(lane).queryByRole("article", { name: "Fourth" })).not.toBeInTheDocument();
  expect(within(lane).getByText("1 done · 1 cancelled")).toBeInTheDocument();

  const toggle = within(lane).getByRole("button", { name: "Show 2 older" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(toggle);
  expect(within(lane).getByRole("article", { name: "Fourth" })).toBeInTheDocument();
  expect(within(lane).getByRole("article", { name: "Fifth" })).toBeInTheDocument();
  expect(within(lane).getByRole("button", { name: "Hide 2 older" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
});

test("a few closed tasks need no toggle", async () => {
  routeFetch({
    "GET /api/tasks": () => json(200, [task({ status: "done" })]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");
  await screen.findByRole("article", { name: "Fix the flaky test" });
  expect(screen.queryByRole("button", { name: /older/ })).not.toBeInTheDocument();
});

test("loading, error and empty states", async () => {
  let reply: () => Response | Promise<Response> = () => new Promise<Response>(() => {});
  routeFetch({ "GET /api/tasks": () => reply() });
  const { unmount } = renderWithProviders("/tasks");
  expect(await screen.findByText("Loading tasks…")).toBeInTheDocument();
  unmount();

  reply = () => json(500, { detail: "database is down" });
  const failing = renderWithProviders("/tasks");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
  failing.unmount();

  reply = () => json(200, []);
  renderWithProviders("/tasks");
  expect(await screen.findByText(/No tasks yet\. Create one/)).toBeInTheDocument();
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

test("New task is a top-bar action that opens the form and can be cancelled", async () => {
  routeFetch({
    "GET /api/tasks": () => json(200, [task()]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const button = await within(await screen.findByRole("banner")).findByRole("button", {
    name: "New task",
  });
  expect(screen.queryByRole("form", { name: "New task" })).not.toBeInTheDocument();
  await userEvent.click(button);
  const form = screen.getByRole("form", { name: "New task" });
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("form", { name: "New task" })).not.toBeInTheDocument();
});

test("a refused assignment shows the server's reason in the dialog and keeps it open", async () => {
  routeFetch({
    "GET /api/tasks": () => json(200, [task({ title: "Pinned" })]),
    "GET /api/sessions": () => json(200, [session({ session_id: "good" })]),
    "GET /api/projects": () => json(200, []),
    "POST /api/tasks/t1/assign": () =>
      json(409, { detail: "depends on task t0, which is queued, not done" }),
  });
  renderWithProviders("/tasks");
  await userEvent.click(await screen.findByRole("button", { name: "Assign" }));

  const dialog = await screen.findByRole("dialog");
  await userEvent.click(await within(dialog).findByRole("button", { name: "Assign" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("depends on task t0");
  expect(dialog).toBeInTheDocument();
});

test("a dialog with no matching session says what to do", async () => {
  routeFetch({
    "GET /api/tasks": () => json(200, [task({ title: "Pinned" })]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");
  await userEvent.click(await screen.findByRole("button", { name: "Assign" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(/No live session matches/)).toBeInTheDocument();
  await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("the project filter narrows every lane, offers only projects with tasks, and lives in the URL", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "a", title: "In demo", project_id: "p1" }),
        task({ task_id: "b", title: "In other", project_id: "p2", status: "review" }),
        task({ task_id: "c", title: "Loose", project_id: null }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () =>
      json(200, [
        project({ project_id: "p1", slug: "demo", name: "Demo" }),
        project({ project_id: "p2", slug: "other", name: "Other" }),
        project({ project_id: "p3", slug: "empty", name: "Empty" }),
      ]),
  });
  const { router } = renderWithProviders("/tasks");

  const filter = await screen.findByRole("combobox", { name: "Project" });
  expect(within(filter).getAllByRole("option").map((o) => o.textContent)).toEqual([
    "All projects",
    "Demo",
    "Other",
    "No project",
  ]);
  expect(screen.getAllByRole("article")).toHaveLength(3);

  await userEvent.selectOptions(filter, "demo");
  expect(screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"))).toEqual(["In demo"]);
  expect(screen.getByRole("region", { name: "Review" })).toHaveTextContent("0 tasks");
  expect(router.state.location.search).toBe("?project=demo");

  await userEvent.selectOptions(filter, "No project");
  expect(screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"))).toEqual(["Loose"]);

  await userEvent.selectOptions(filter, "All projects");
  expect(screen.getAllByRole("article")).toHaveLength(3);
  expect(router.state.location.search).toBe("");
});

test("a project in the URL is applied on load, and an unknown one is ignored", async () => {
  routeFetch({
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "a", title: "In demo", project_id: "p1" }),
        task({ task_id: "c", title: "Loose", project_id: null }),
      ]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, [project({ project_id: "p1", slug: "demo", name: "Demo" })]),
  });
  const { unmount } = renderWithProviders("/tasks?project=demo");
  expect(await screen.findByRole("article", { name: "In demo" })).toBeInTheDocument();
  expect(screen.queryByRole("article", { name: "Loose" })).not.toBeInTheDocument();
  unmount();

  renderWithProviders("/tasks?project=gone");
  expect(await screen.findByRole("article", { name: "Loose" })).toBeInTheDocument();
  expect(screen.getByRole("article", { name: "In demo" })).toBeInTheDocument();
});

async function openNewTaskForm(projects: unknown[]) {
  const fetchMock = routeFetch({
    "GET /api/tasks": () => json(200, []),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, projects),
    "POST /api/tasks": () => json(201, task({ task_id: "new" })),
    "GET /api/tasks/new": () => json(200, task({ task_id: "new" })),
    "GET /api/tasks/new/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks");
  await userEvent.click(await screen.findByRole("button", { name: "New task" }));
  await userEvent.type(screen.getByLabelText("Title"), "Build it");
  await userEvent.type(screen.getByLabelText("Brief"), "Run make.");
  return fetchMock;
}

function createBody(fetchMock: ReturnType<typeof routeFetch>) {
  const call = fetchMock.mock.calls.find(([u, i]) => u === "/api/tasks" && i?.method === "POST")!;
  return JSON.parse(String(call[1]?.body));
}

test("a project with several repositories asks which one, and sends the base branch", async () => {
  const fetchMock = await openNewTaskForm([
    project({ repos: ["github.com/example/api", "github.com/example/web"] }),
  ]);
  expect(screen.queryByLabelText("Base branch")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Project"), "demo");

  expect(screen.getByLabelText("Base branch")).toHaveValue("main");
  await userEvent.selectOptions(screen.getByLabelText("Repository"), "github.com/example/web");
  await userEvent.clear(screen.getByLabelText("Base branch"));
  await userEvent.type(screen.getByLabelText("Base branch"), "develop");
  await userEvent.click(screen.getByRole("button", { name: "Create task" }));

  await vi.waitFor(() =>
    expect(createBody(fetchMock)).toMatchObject({
      project_id: "p1",
      repo: "github.com/example/web",
      base_branch: "develop",
    }),
  );
});

test("a project with one repository has no repository select but a base branch", async () => {
  const fetchMock = await openNewTaskForm([project({ repos: ["github.com/example/api"] })]);
  await userEvent.selectOptions(screen.getByLabelText("Project"), "demo");
  expect(screen.queryByLabelText("Repository")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Create task" }));
  await vi.waitFor(() =>
    expect(createBody(fetchMock)).toMatchObject({ repo: null, base_branch: "main" }),
  );
});

test("a task without a project, or with a repo-less one, sends no branch fields", async () => {
  const fetchMock = await openNewTaskForm([project()]);
  await userEvent.selectOptions(screen.getByLabelText("Project"), "demo");
  expect(screen.queryByLabelText("Base branch")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Create task" }));
  await vi.waitFor(() => expect(createBody(fetchMock).base_branch).toBeUndefined());
});

test("a card copies its task's ID", async () => {
  const user = userEvent.setup();
  routeFetch({
    "GET /api/tasks": () => json(200, [task({ task_id: "c61010b5b3684b85", title: "Queued one" })]),
    "GET /api/sessions": () => json(200, []),
    "GET /api/projects": () => json(200, []),
  });
  renderWithProviders("/tasks");

  const card = await screen.findByRole("article", { name: "Queued one" });
  await user.click(within(card).getByRole("button", { name: "Copy ID of Queued one" }));
  expect(await navigator.clipboard.readText()).toBe("c61010b5b3684b85");
});
