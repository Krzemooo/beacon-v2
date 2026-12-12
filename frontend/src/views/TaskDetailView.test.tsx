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

/** The formatted text of a card (the raw-text copy under "Show raw text" is left out). */
function formatted(card: HTMLElement): HTMLElement {
  return card.querySelector<HTMLElement>(".prose")!;
}

/** Opens a task page whose result is `result` and returns the Result card (the body when it has none). */
async function resultCard(result: string | null): Promise<HTMLElement> {
  routeFetch({
    "GET /api/tasks/t1": () => json(200, task({ status: "review", result })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");
  await screen.findByRole("heading", { name: "Brief" });
  if (!result?.trim()) return document.body;
  return (await screen.findByRole("heading", { name: "Result" })).closest(".panel") as HTMLElement;
}

const REPORT = [
  "# Done",
  "",
  "Fixed the **flaky** test in `test_x`.",
  "",
  "1. found the race",
  "2. added a lock",
  "",
  "| Check | Outcome |",
  "|---|---|",
  "| ruff | ok |",
  "| mypy | ok |",
  "",
  "```",
  "make test",
  "```",
].join("\n");

test("the result is formatted as markdown: heading, list, table and code", async () => {
  const card = await resultCard(REPORT);

  expect(within(card).getByRole("heading", { name: "Done" })).toBeInTheDocument();
  expect(within(card).getAllByRole("listitem")).toHaveLength(2);
  expect(within(card).getByRole("table")).toBeInTheDocument();
  expect(within(card).getAllByRole("row")).toHaveLength(3);
  expect(within(card).getByRole("columnheader", { name: "Check" })).toBeInTheDocument();
  expect(within(card).getByText("test_x").tagName).toBe("CODE");
  expect(within(card).getByText("flaky").tagName).toBe("STRONG");
  expect(within(card).getByText("make test").tagName).toBe("PRE");
});

test("a hostile result is text only: no element, no link", async () => {
  const hostile = [
    '<img src=x onerror="alert(1)">',
    "",
    "[click me](javascript:alert(1))",
    "",
    "<script>alert(1)</script>",
  ].join("\n");

  const card = await resultCard(hostile);

  const text = within(formatted(card));
  expect(text.getByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
  expect(text.getByText("<script>alert(1)</script>")).toBeInTheDocument();
  expect(text.getByText(/click me/)).toBeInTheDocument();
  expect(card.querySelector("img, script, a, [onerror]")).toBeNull();
  expect(within(card).queryByRole("link")).not.toBeInTheDocument();
});

test("the raw text of the result is one click away, exactly as written", async () => {
  const card = await resultCard(REPORT);

  const summary = within(card).getByText("Show raw text");
  await userEvent.click(summary);

  expect(summary.closest("details")).toHaveProperty("open", true);
  expect(summary.closest("details")!.querySelector("pre")!.textContent).toBe(REPORT);
});

test("a long result is clamped until Show more, and Show less clamps it again", async () => {
  const long = Array.from({ length: 40 }, (_, i) => `- point ${i + 1}`).join("\n");
  const card = await resultCard(long);
  const more = within(card).getByRole("button", { name: "Show more" });
  const body = document.getElementById(more.getAttribute("aria-controls")!)!;
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(body).toHaveClass("prose-clamped");

  await userEvent.click(more);

  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(more).toHaveTextContent("Show less");
  expect(body).not.toHaveClass("prose-clamped");

  await userEvent.click(more);

  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(body).toHaveClass("prose-clamped");
});

test("a short result has nothing to expand", async () => {
  const card = await resultCard("All good.");

  expect(within(formatted(card)).getByText("All good.")).toBeInTheDocument();
  expect(within(card).queryByRole("button", { name: /Show (more|less)/ })).not.toBeInTheDocument();
});

test("a result at the size limit renders all of its table", async () => {
  const rows = Array.from({ length: 240 }, (_, i) => `| row ${i} | ok |`);
  const result = ["| Name | Outcome |", "|---|---|", ...rows].join("\n");
  expect(result.length).toBeGreaterThan(3000);

  const card = await resultCard(result);

  expect(within(card).getAllByRole("row")).toHaveLength(241);
});

test.each([null, "", "  \n "])("a task without a result (%j) shows no Result card", async (result) => {
  await resultCard(result);

  expect(screen.queryByRole("heading", { name: "Result" })).not.toBeInTheDocument();
});

test("the brief and the acceptance criteria are formatted as markdown too", async () => {
  routeFetch({
    "GET /api/tasks/t1": () =>
      json(200, task({ brief: "Steps:\n\n- one\n- two", acceptance: "1. tests pass\n2. lint clean" })),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");

  const brief = (await screen.findByRole("heading", { name: "Brief" })).closest(".panel") as HTMLElement;

  expect(within(brief).getAllByRole("listitem")).toHaveLength(4);
  expect(within(brief).getAllByText("Show raw text")).toHaveLength(2);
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
  const brief = (await screen.findByRole("heading", { name: "Brief" })).closest(".panel") as HTMLElement;
  expect(brief).toHaveTextContent("Find out why test_x fails.");
  expect(brief).toHaveTextContent("All tests pass.");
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

test("a task with a branch shows its pull request and a Review link", async () => {
  routeFetch({
    "GET /api/tasks/t1": () =>
      json(
        200,
        task({
          status: "review",
          repo: "github.com/example/demo",
          base_branch: "main",
          work_branch: "beacon/t1",
          pr_number: 7,
          pr_url: "https://github.com/example/demo/pull/7",
          pr_state: "open",
        }),
      ),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");
  const pr = await screen.findByRole("link", { name: "PR #7" });
  expect(pr).toHaveAttribute("href", "https://github.com/example/demo/pull/7");
  expect(pr).toHaveAttribute("target", "_blank");
  expect(pr).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByText("github.com/example/demo")).toBeInTheDocument();
  expect(screen.getByText("main → beacon/t1")).toBeInTheDocument();
  expect(screen.getByText("open")).toBeInTheDocument();
  // The sidebar has a Review link too (the ledger queue): look in the page.
  expect(within(screen.getByRole("main")).getByRole("link", { name: "Review" })).toHaveAttribute(
    "href",
    "/tasks/t1/review",
  );
});

test("a pull request link that is not http(s) is shown as text", async () => {
  routeFetch({
    "GET /api/tasks/t1": () =>
      json(
        200,
        task({
          repo: "github.com/example/demo",
          base_branch: "main",
          work_branch: "beacon/t1",
          pr_number: 7,
          pr_url: "javascript:alert(1)",
          pr_state: "open",
        }),
      ),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");
  expect(await screen.findByText("PR #7")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "PR #7" })).not.toBeInTheDocument();
});

test("a task without a branch has no pull request card or Review link", async () => {
  routeFetch({
    "GET /api/tasks/t1": () => json(200, task()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");
  await screen.findByRole("heading", { name: "Fix the flaky test" });
  expect(screen.queryByText("Branch and pull request")).not.toBeInTheDocument();
  expect(
    within(screen.getByRole("main")).queryByRole("link", { name: "Review" }),
  ).not.toBeInTheDocument();
});

test("the task's ID and the ID of the session holding it copy to the clipboard", async () => {
  const user = userEvent.setup();
  routeFetch({
    "GET /api/tasks/t1": () => json(200, held()),
    "GET /api/tasks/t1/assignments": () => json(200, []),
    "GET /api/sessions/s1/messages": () => json(200, []),
  });
  renderWithProviders("/tasks/t1");

  await user.click(await screen.findByRole("button", { name: "Copy task ID" }));
  expect(await navigator.clipboard.readText()).toBe("t1");
  const lease = screen.getByRole("heading", { name: "Held by a session" }).closest(".panel") as HTMLElement;
  await user.click(within(lease).getByRole("button", { name: "Copy session ID" }));
  expect(await navigator.clipboard.readText()).toBe("s1");
});
