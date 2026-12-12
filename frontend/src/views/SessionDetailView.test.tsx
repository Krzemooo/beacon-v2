import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { SessionDetail, SessionEvent } from "../api/client";
import {
  FakeEventSource,
  health,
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
  // Only the clock, so "10 min ago" is stable; the timers stay real.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-21T12:10:00Z"));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function event(overrides: Partial<SessionEvent> = {}): SessionEvent {
  return {
    event_id: "e1",
    event_at: "2026-11-21T12:00:00Z",
    received_at: "2026-11-21T12:00:00Z",
    hook_event_name: "PreToolUse",
    message: "Bash: uv run pytest",
    status: "working",
    ...overrides,
  };
}

function detail(overrides: Partial<SessionDetail> = {}): SessionDetail {
  return { ...session(), recent_events: [event()], ...overrides };
}

/** The queries the layout and the page make, unless a test overrides them. */
function routes(overrides: Parameters<typeof routeFetch>[0] = {}) {
  return routeFetch({
    "GET /api/sessions": () => json(200, [session()]),
    "GET /api/sessions/s1": () => json(200, detail()),
    "GET /api/tasks": () => json(200, []),
    "GET /api/sessions/s1/messages": () => json(200, []),
    "GET /api/projects": () => json(200, []),
    "GET /api/machines": () => json(200, []),
    "GET /api/health": () => json(200, health()),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 0, default_partition_rows: 0 }),
    "GET /api/ledger/quarantine": () => json(200, []),
    ...overrides,
  });
}

test("says it is loading until the session arrives", () => {
  routes({ "GET /api/sessions/s1": () => new Promise<Response>(() => {}) });
  renderWithProviders("/sessions/s1");
  expect(screen.getByText("Loading…")).toBeInTheDocument();
});

test("an unknown session says so and leads back to the board", async () => {
  routes({ "GET /api/sessions/s1": () => json(404, { detail: "unknown session" }) });
  renderWithProviders("/sessions/s1");

  expect(await screen.findByText(/No such session/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to sessions" })).toHaveAttribute("href", "/sessions");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("any other failure is shown as an error", async () => {
  routes({ "GET /api/sessions/s1": () => json(500, { detail: "database is down" }) });
  renderWithProviders("/sessions/s1");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
});

test("shows the session's facts, its task and the events it sent, newest first", async () => {
  routes({
    "GET /api/sessions/s1": () =>
      json(
        200,
        detail({
          project: "billing-api",
          cwd: "/work/billing-api",
          git_branch: "main",
          status: "waiting",
          alerting: true,
          last_message: "Bash: rm -rf .pytest_cache",
          last_event_received_at: "2026-11-21T12:08:00Z",
          recent_events: [
            event({
              event_id: "e2",
              received_at: "2026-11-21T12:08:00Z",
              hook_event_name: "PermissionRequest",
              message: "Bash: rm -rf .pytest_cache",
              status: "waiting",
            }),
            event({ event_id: "e1", message: "Edit: src/invoices.py", received_at: "2026-11-21T12:05:00Z" }),
          ],
        }),
      ),
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "t9", title: "Fix flaky invoice test", status: "in_progress", assignment: lease({ session_id: "s1", task_id: "t9" }) }),
      ]),
  });
  renderWithProviders("/sessions/s1");

  expect(await screen.findByRole("heading", { name: "mac-mini \u00b7 billing-api" })).toBeInTheDocument();
  expect(screen.getByText("s1", { selector: "code" })).toBeInTheDocument();
  expect(screen.getByText("Branch").nextElementSibling).toHaveTextContent("main");
  expect(screen.getByText("Last seen").nextElementSibling).toHaveTextContent("2 min ago");
  const workspace = screen.getByRole("heading", { name: "Workspace" }).closest(".card") as HTMLElement;
  expect(within(workspace).getByText("/work/billing-api")).toBeInTheDocument();
  const held = (await screen.findByRole("heading", { name: "Task" })).closest(".card") as HTMLElement;
  expect(within(held).getByRole("link", { name: "task: Fix flaky invoice test" })).toHaveAttribute(
    "href",
    "/tasks/t9",
  );
  expect(within(held).getByText("in progress")).toBeInTheDocument();

  await showAllEvents();
  const events = within(screen.getByRole("list", { name: "Recent events" })).getAllByRole("listitem");
  expect(events).toHaveLength(2);
  expect(within(events[0]).getByText("State: waiting")).toBeInTheDocument();
  expect(within(events[0]).getByText("Hook: PermissionRequest")).toBeInTheDocument();
  expect(within(events[0]).getByText("Bash")).toBeInTheDocument();
  expect(within(events[0]).getByText("rm -rf .pytest_cache")).toBeInTheDocument();
  expect(within(events[1]).getByText("Edit")).toBeInTheDocument();
  // The file name is the strong part, its directory (relative to the cwd) is muted.
  expect(within(events[1]).getByText("invoices.py")).toBeInTheDocument();
  expect(within(events[1]).getByText("src/")).toBeInTheDocument();
});

test("the session's ID, its task's ID and its commit copy whole to the clipboard", async () => {
  const user = userEvent.setup();
  routes({
    "GET /api/sessions/s1": () =>
      json(200, detail({ cwd: "/work/billing-api", git_head: "0123456789abcdef0123456789abcdef01234567" })),
    "GET /api/tasks": () =>
      json(200, [task({ task_id: "t9", status: "in_progress", assignment: lease({ session_id: "s1", task_id: "t9" }) })]),
  });
  renderWithProviders("/sessions/s1");

  await user.click(await screen.findByRole("button", { name: "Copy session ID" }));
  expect(await navigator.clipboard.readText()).toBe("s1");
  await user.click(await screen.findByRole("button", { name: "Copy task ID" }));
  expect(await navigator.clipboard.readText()).toBe("t9");
  // The commit shows its start; the copy takes all of it.
  expect(screen.getByText("0123456789")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Copy commit hash" }));
  expect(await navigator.clipboard.readText()).toBe("0123456789abcdef0123456789abcdef01234567");
  await user.click(screen.getByRole("button", { name: "Copy directory" }));
  expect(await navigator.clipboard.readText()).toBe("/work/billing-api");
});

test("a session that reported no directory or repository says so in Workspace", async () => {
  routes({ "GET /api/sessions/s1": () => json(200, detail({ cwd: null })) });
  renderWithProviders("/sessions/s1");
  const workspace = (await screen.findByRole("heading", { name: "Workspace" })).closest(".card") as HTMLElement;
  expect(within(workspace).getByText(/has not reported a directory/)).toBeInTheDocument();
});

/** Switch "Recent events" to every event (the page starts with prompts and answers only). */
async function showAllEvents() {
  await userEvent.click(await screen.findByRole("button", { name: "All events" }));
}

/** The list of steps in the default view (prompts and answers), once the page has loaded. */
async function steps() {
  return within(await screen.findByRole("list", { name: "Recent events" })).getAllByRole("listitem");
}

/** The list of every step, tool calls included. */
async function allSteps() {
  await showAllEvents();
  return steps();
}

function pageWith(recent: SessionEvent[], overrides: Partial<SessionDetail> = {}) {
  routes({
    "GET /api/sessions/s1": () =>
      json(200, detail({ cwd: "/home/user/project", recent_events: recent, ...overrides })),
  });
  renderWithProviders("/sessions/s1");
}

test("a tool call is one step, not a Pre and a Post, and the header counts both", async () => {
  pageWith([
    event({ event_id: "e3", hook_event_name: "PostToolUse", message: "Bash: ls -la", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "PreToolUse", message: "Bash: ls -la", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "List the files", received_at: "2026-11-21T12:00:01Z" }),
  ]);

  const rows = await allSteps();

  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("ls -la")).toBeInTheDocument();
  expect(within(rows[0]).getByText("State: done")).toBeInTheDocument();
  expect(within(rows[1]).getByText("Prompt")).toBeInTheDocument();
  expect(within(rows[1]).getByText("List the files")).toBeInTheDocument();
  expect(screen.getByText(/3 events · 2 steps/)).toBeInTheDocument();
  // The newer of the pair gives the time, with the full date in the tooltip.
  const time = rows[0].querySelector("time")!;
  expect(time).toHaveAttribute("dateTime", "2026-11-21T12:00:03Z");
  expect(time).toHaveAttribute("title");
  expect(time).toHaveTextContent(/^\d\d:\d\d:\d\d$/);
});

test("a call that has not finished is running", async () => {
  pageWith([event({ hook_event_name: "PreToolUse", message: "Bash: sleep 30" })]);
  expect(within((await allSteps())[0]).getByText("State: running")).toBeInTheDocument();
});

test("a command loses its set and cd noise, and a long one opens and closes", async () => {
  const script = [
    "set -euo pipefail",
    "cd /home/user/project && python - <<'EOF'",
    "line two",
    "line three",
    "line four",
    "line five",
    "EOF",
  ].join("\n");
  pageWith([event({ hook_event_name: "PreToolUse", message: `Bash: ${script}` })]);

  const [row] = await allSteps();
  expect(within(row).queryByText(/set -euo/)).not.toBeInTheDocument();
  expect(row).toHaveTextContent("python - <<'EOF'");
  expect(within(row).queryByText(/line five/)).not.toBeInTheDocument();

  const more = within(row).getByRole("button", { name: "Show 3 more lines" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(more);

  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(more).toHaveTextContent("Show fewer lines");
  expect(row.querySelector("pre")).toHaveTextContent(/line five\s+EOF/);

  await userEvent.click(more);

  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(row.querySelector("pre")).toBeNull();
  expect(within(row).queryByText(/line five/)).not.toBeInTheDocument();
});

test("a short command has nothing to expand", async () => {
  pageWith([event({ hook_event_name: "PreToolUse", message: "Bash: uv run pytest -q" })]);
  const [row] = await allSteps();
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

test("a failure with no details reads as failed, with the tool and a plain reason", async () => {
  pageWith([
    event({ event_id: "e2", hook_event_name: "PostToolUseFailure", message: "Bash: {}", status: "error" }),
  ]);

  const [row] = await allSteps();

  expect(within(row).getByText("Bash")).toBeInTheDocument();
  expect(within(row).getByText("failed")).toBeInTheDocument();
  expect(within(row).getByText("no details reported")).toBeInTheDocument();
  expect(within(row).getByText("State: failed")).toBeInTheDocument();
  expect(within(row).queryByText("{}")).not.toBeInTheDocument();
});

test("a failed call is one step in an error state: the command, the error, and not done", async () => {
  pageWith([
    event({ event_id: "e3", hook_event_name: "PostToolUseFailure", message: "Bash: make: *** [test] Error 2", status: "error", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "PreToolUse", message: "Bash: make test", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "Run the tests", received_at: "2026-11-21T12:00:01Z" }),
  ]);

  const rows = await allSteps();

  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("make test")).toBeInTheDocument();
  expect(within(rows[0]).getByText("make: *** [test] Error 2")).toBeInTheDocument();
  expect(within(rows[0]).getByText("State: failed")).toBeInTheDocument();
  expect(within(rows[0]).queryByText("State: done")).not.toBeInTheDocument();
  expect(screen.getByText(/3 events · 2 steps · newest first/)).toBeInTheDocument();
});

test("the error text of a failed call is shown as text, and a long one opens and closes", async () => {
  const lines = ["<img src=x onerror=alert(1)>", "two", "three", "four", "five"];
  pageWith([
    event({ event_id: "e2", hook_event_name: "PostToolUseFailure", message: `Bash: ${lines.join("\n")}`, status: "error" }),
    event({ event_id: "e1", hook_event_name: "PreToolUse", message: "Bash: make" }),
    event({ event_id: "e0", hook_event_name: "UserPromptSubmit", message: "go" }),
  ]);

  const [row] = await allSteps();

  expect(row).toHaveTextContent("<img src=x onerror=alert(1)>");
  expect(row.querySelector("img")).toBeNull();
  expect(within(row).queryByText(/five/)).not.toBeInTheDocument();
  const more = within(row).getByRole("button", { name: "Show 2 more lines" });
  await userEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(row).toHaveTextContent(/four\s+five/);
});

test("a failed call keeps its step in the header count and stays out of Prompts & answers", async () => {
  pageWith([
    event({ event_id: "e4", hook_event_name: "Stop", message: "Tests failed.", status: "idle", received_at: "2026-11-21T12:00:04Z" }),
    event({ event_id: "e3", hook_event_name: "PostToolUseFailure", message: "Bash: Exit code 1", status: "error", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "PreToolUse", message: "Bash: make test", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "Run the tests", received_at: "2026-11-21T12:00:01Z" }),
  ]);

  expect(await steps()).toHaveLength(2);
  expect(screen.getByText(/4 events · 3 steps · 2 shown/)).toBeInTheDocument();
  expect(screen.queryByText("make test")).not.toBeInTheDocument();
});

test("two parallel calls of one tool where one failed stay two rows, with no command marked failed", async () => {
  pageWith([
    event({ event_id: "e3", hook_event_name: "PostToolUseFailure", message: "Bash: Exit code 1", status: "error", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "PreToolUse", message: "Bash: ls b", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "PreToolUse", message: "Bash: ls a", received_at: "2026-11-21T12:00:01Z" }),
    event({ event_id: "e0", hook_event_name: "UserPromptSubmit", message: "go", received_at: "2026-11-21T12:00:00Z" }),
  ]);

  const rows = await allSteps();

  expect(rows).toHaveLength(4);
  expect(within(rows[0]).getByText("State: failed")).toBeInTheDocument();
  expect(within(rows[0]).queryByText(/ls [ab]/)).not.toBeInTheDocument();
  expect(within(rows[1]).queryByText("State: failed")).not.toBeInTheDocument();
  expect(within(rows[2]).queryByText("State: failed")).not.toBeInTheDocument();
});

test("an MCP tool reads as its server and tool", async () => {
  pageWith([event({ hook_event_name: "PreToolUse", message: "mcp__beacon__beacon_whoami" })]);
  const [row] = await allSteps();
  expect(within(row).getByText("MCP")).toBeInTheDocument();
  expect(within(row).getByText("beacon \u00b7 beacon_whoami")).toBeInTheDocument();
});

test("a cut message ends in one marked ellipsis, and the header says what it means", async () => {
  pageWith([
    event({ event_id: "e3", hook_event_name: "UserPromptSubmit", message: `${"x".repeat(199)}\u2026` }),
    event({ event_id: "e2", hook_event_name: "UserPromptSubmit", message: "x".repeat(200) }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "short" }),
  ]);

  const [cut, noMarker, whole] = await steps();

  expect(within(cut).getByText("(cut)")).toBeInTheDocument();
  expect(cut.querySelector(".cut")).toHaveAttribute("title", "The reporter cut this message here");
  // The marker the reporter wrote is the one that is shown: not "……".
  expect(cut.querySelector(".step-prose")?.textContent).toBe(`${"x".repeat(199)}\u2026 (cut)`);
  // An old reporter cut at 200 without the marker: nothing says it was cut.
  expect(within(noMarker).queryByText("(cut)")).not.toBeInTheDocument();
  expect(within(whole).queryByText("(cut)")).not.toBeInTheDocument();
  expect(screen.getByText(/a message longer than the reporter's limit is cut and ends in …/)).toBeInTheDocument();
  expect(screen.queryByText(/200 characters/)).not.toBeInTheDocument();
});

test("a cut command shows the mark after its last line, not after the visible part of a long one", async () => {
  const lines = ["a", "b", "c", "d", "e"];
  pageWith([event({ hook_event_name: "PreToolUse", message: `Bash: ${lines.join("\n")}${"z".repeat(50)}\u2026` })]);

  const [row] = await allSteps();
  expect(within(row).queryByText("(cut)")).not.toBeInTheDocument();

  await userEvent.click(within(row).getByRole("button", { name: "Show 2 more lines" }));

  expect(within(row).getByText("(cut)")).toBeInTheDocument();
});

const TABLE_ANSWER = "**Wynik:** gotowe\n\n| Co | Wynik |\n|---|---|\n| a | b |\n| c | d |";

test("the last message shows markdown as formatting, a table as a table, and keeps the raw text", async () => {
  pageWith([event({ hook_event_name: "Stop", message: TABLE_ANSWER, status: "idle" })], {
    status: "idle",
    last_message: TABLE_ANSWER,
  });

  const card = (await screen.findByRole("heading", { name: "Last message" })).closest(".card") as HTMLElement;
  expect(within(card).getByText("Wynik:").tagName).toBe("STRONG");
  const table = within(card).getByRole("table");
  expect(within(table).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(["Co", "Wynik"]);
  expect(within(table).getAllByRole("row")).toHaveLength(3);
  expect(within(table).getByRole("cell", { name: "d" })).toBeInTheDocument();
  expect(card.querySelector(".md")).not.toHaveTextContent("|");

  await userEvent.click(within(card).getByText("Show raw text"));

  expect(card.querySelector("pre")).toHaveTextContent("| Co | Wynik |");
  expect(card.querySelector("pre")).toHaveTextContent("**Wynik:**");
});

test("a cut last message ends in the ellipsis with one short note, an intact one has neither", async () => {
  const cutText = `Done. ${"y".repeat(200)}\u2026`;
  pageWith([event({ hook_event_name: "Stop", message: cutText, status: "idle" })], {
    status: "idle",
    last_message: cutText,
  });

  const card = (await screen.findByRole("heading", { name: "Last message" })).closest(".card") as HTMLElement;

  expect(within(card).getByText("(cut)")).toBeInTheDocument();
  expect(within(card).getByText("Cut by the reporter.")).toBeInTheDocument();
  expect(card.querySelector(".prose")?.textContent).toBe(`Done. ${"y".repeat(200)}\u2026 (cut)`);
});

test("a last message of 200 characters with no marker has no cut note", async () => {
  const text = "y".repeat(200);
  pageWith([event({ hook_event_name: "Stop", message: text, status: "idle" })], {
    status: "idle",
    last_message: text,
  });

  const card = (await screen.findByRole("heading", { name: "Last message" })).closest(".card") as HTMLElement;

  // (The raw text in the closed <details> also holds it, so look at the formatted block.)
  expect(card.querySelector(".prose")).toHaveTextContent(text);
  expect(within(card).queryByText("(cut)")).not.toBeInTheDocument();
  expect(within(card).queryByText("Cut by the reporter.")).not.toBeInTheDocument();
});

test("a finished step in the list is formatted too, and a long one opens", async () => {
  const items = Array.from({ length: 14 }, (_, i) => `- item ${i + 1}`).join("\n");
  pageWith([event({ hook_event_name: "Stop", message: `Zrobione:\n\n${items}`, status: "idle" })]);

  const [row] = await steps();

  expect(within(row).getByText("Finished")).toBeInTheDocument();
  expect(within(row).getAllByRole("listitem")).toHaveLength(14);
  const more = within(row).getByRole("button", { name: "Show more" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(row.querySelector(".prose")).toHaveClass("prose-clamped");

  await userEvent.click(more);

  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(more).toHaveTextContent("Show less");
  expect(row.querySelector(".prose")).not.toHaveClass("prose-clamped");
});

test("a short finished step has nothing to expand", async () => {
  pageWith([event({ hook_event_name: "Stop", message: "Zrobione:\n\n- one\n- two\n- three\n- four", status: "idle" })]);
  const [row] = await steps();
  expect(within(row).getAllByRole("listitem")).toHaveLength(4);
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

/** A long final answer: paragraphs, a table and a list, cut at the end like the reporter's 8000-character limit. */
function longAnswer(): string {
  const paragraph = (n: number) => `Paragraph ${n}: ${"lorem ipsum dolor sit amet ".repeat(40).trim()}`;
  return [
    paragraph(1),
    paragraph(2),
    "| Check | Result |\n|---|---|\n| ruff | ok |\n| mypy | ok |",
    "- first point\n- second point",
    paragraph(3),
    paragraph(4),
    paragraph(5),
    paragraph(6),
  ].join("\n\n") + "\u2026";
}

test("a long finished answer is clamped in the list and opens and closes, and the Last message shows it whole", async () => {
  const answer = longAnswer();
  expect(answer.length).toBeGreaterThan(5000);
  pageWith([event({ hook_event_name: "Stop", message: answer, status: "idle" })], {
    status: "idle",
    last_message: answer,
  });

  const [row] = await steps();
  const prose = row.querySelector(".prose") as HTMLElement;
  const more = within(row).getByRole("button", { name: "Show more" });
  expect(prose).toHaveClass("prose-clamped");
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(more).toHaveAttribute("aria-controls", prose.id);

  await userEvent.click(more);

  expect(prose).not.toHaveClass("prose-clamped");
  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(more).toHaveTextContent("Show less");
  expect(within(row).getByRole("table")).toBeInTheDocument();
  expect(within(row).getByText("(cut)")).toBeInTheDocument();

  await userEvent.click(more);

  expect(prose).toHaveClass("prose-clamped");
  expect(more).toHaveAttribute("aria-expanded", "false");

  // The card for the last message is the main thing on the page: whole, table and list intact.
  const card = (await screen.findByRole("heading", { name: "Last message" })).closest(".card") as HTMLElement;
  expect(within(card).queryByRole("button", { name: /Show (more|less)/ })).not.toBeInTheDocument();
  expect(card.querySelector(".prose-clamped")).toBeNull();
  expect(within(card).getAllByRole("row")).toHaveLength(3);
  expect(within(card).getAllByRole("listitem")).toHaveLength(2);
  expect(within(card).getByText(/^Paragraph 6:/)).toBeInTheDocument();
  expect(within(card).getByText("Cut by the reporter.")).toBeInTheDocument();
});

test("a long command with the cut mark still opens by lines, and the mark follows its last line", async () => {
  const script = Array.from({ length: 30 }, (_, i) => `echo line ${i + 1}`).join("\n");
  pageWith([event({ hook_event_name: "PreToolUse", message: `Bash: ${script}\u2026` })]);

  const [row] = await allSteps();
  expect(within(row).queryByText("(cut)")).not.toBeInTheDocument();

  await userEvent.click(within(row).getByRole("button", { name: "Show 27 more lines" }));

  expect(row.querySelector("pre")).toHaveTextContent("echo line 30");
  expect(row.querySelector("pre")).not.toHaveTextContent("echo line 30\u2026\u2026");
  expect(within(row).getByText("(cut)")).toBeInTheDocument();
});

test("markup in a message is shown as text, never rendered", async () => {
  pageWith([event({ hook_event_name: "UserPromptSubmit", message: "<b>x</b> <img src=x onerror=alert(1)>" })], {
    last_message: "<b>x</b> <img src=x onerror=alert(1)>",
  });

  const [row] = await steps();

  expect(row).toHaveTextContent("<b>x</b> <img src=x onerror=alert(1)>");
  expect(document.querySelector(".session-page b, .session-page img")).toBeNull();
});

test("a session with no events says so", async () => {
  routes({ "GET /api/sessions/s1": () => json(200, detail({ recent_events: [] })) });
  renderWithProviders("/sessions/s1");
  expect(await screen.findByText("This session has not sent an event yet.")).toBeInTheDocument();
});

test("Ack on the page silences the alert and the page shows it", async () => {
  let acked = false;
  const alerting = detail({ status: "waiting", alerting: true });
  const fetchMock = routes({
    "GET /api/sessions/s1": () => json(200, acked ? { ...alerting, alerting: false } : alerting),
    "POST /api/sessions/s1/ack": () => {
      acked = true;
      return json(200, session({ status: "waiting", alerting: false }));
    },
  });
  renderWithProviders("/sessions/s1");

  await userEvent.click(await screen.findByRole("button", { name: /^Ack/ }));

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/sessions/s1/ack",
    expect.objectContaining({
      body: JSON.stringify({ seen_event_received_at: alerting.last_event_received_at }),
    }),
  );
  await vi.waitFor(() => expect(screen.queryByRole("button", { name: /^Ack/ })).not.toBeInTheDocument());
  expect(screen.queryByText("needs you")).not.toBeInTheDocument();
});

test("a session that does not need you has no Ack, and Quarantine needs a project", async () => {
  routes({ "GET /api/sessions/s1": () => json(200, detail({ project_id: "p1" })) });
  renderWithProviders("/sessions/s1");

  expect(await screen.findByRole("button", { name: /Quarantine/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Ack/ })).not.toBeInTheDocument();
});

test("a newer event from the stream makes the page read the session again", async () => {
  let events = [event()];
  routes({
    "GET /api/sessions/s1": () =>
      json(
        200,
        detail({
          recent_events: events,
          last_event_received_at: events[0].received_at,
        }),
      ),
  });
  renderWithProviders("/sessions/s1");
  act(() => FakeEventSource.latest().emit("hello", {}));
  await showAllEvents();
  await screen.findByText("uv run pytest");

  events = [
    event({ event_id: "e2", received_at: "2026-11-21T12:09:00Z", message: "Read: docs/board.md" }),
    ...events,
  ];
  act(() =>
    FakeEventSource.latest().emit("session", {
      type: "session",
      session: session({ last_event_received_at: "2026-11-21T12:09:00Z" }),
    }),
  );

  expect(await screen.findByText("board.md")).toBeInTheDocument();
});

test("the back link returns to the board", async () => {
  routes();
  const { router } = renderWithProviders("/sessions/s1");

  await userEvent.click(await screen.findByRole("link", { name: "Back to sessions" }));

  expect(router.state.location.pathname).toBe("/sessions");
});

// --- Recent events: prompts and answers by default, every event on request -----------

/** A prompt, two tool calls (a Pre and Post pair, and a lone Read), an answer: newest first. */
function mixedEvents(): SessionEvent[] {
  return [
    event({ event_id: "e5", hook_event_name: "Stop", message: "All green.", status: "idle", received_at: "2026-11-21T12:00:05Z" }),
    event({ event_id: "e4", hook_event_name: "PreToolUse", message: "Read: src/app.py", received_at: "2026-11-21T12:00:04Z" }),
    event({ event_id: "e3", hook_event_name: "PostToolUse", message: "Bash: uv run pytest", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "PreToolUse", message: "Bash: uv run pytest", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "Run the tests", received_at: "2026-11-21T12:00:01Z" }),
  ];
}

function modeButton(name: "Prompts & answers" | "All events") {
  return within(screen.getByRole("group", { name: "Events shown" })).getByRole("button", { name });
}

test("the events start as prompts and answers only, with the tool calls hidden", async () => {
  pageWith(mixedEvents());

  const rows = await steps();

  expect(rows).toHaveLength(2);
  expect(within(rows[0]).getByText("Finished")).toBeInTheDocument();
  expect(within(rows[0]).getByText("All green.")).toBeInTheDocument();
  expect(within(rows[1]).getByText("Prompt")).toBeInTheDocument();
  expect(within(rows[1]).getByText("Run the tests")).toBeInTheDocument();
  expect(modeButton("Prompts & answers")).toHaveAttribute("aria-pressed", "true");
  expect(modeButton("All events")).toHaveAttribute("aria-pressed", "false");
});

test("the header counts the events, the steps after pairing and how many are shown", async () => {
  pageWith(mixedEvents());
  await steps();

  // Five events, four steps (the Bash pair is one), two of them prompts or answers.
  expect(screen.getByText(/5 events · 4 steps · 2 shown · newest first/)).toBeInTheDocument();
  expect(screen.getByText(/a message longer than the reporter's limit is cut and ends in …/)).toBeInTheDocument();

  await userEvent.click(modeButton("All events"));

  expect(screen.getByText(/5 events · 4 steps · newest first/)).toBeInTheDocument();
  expect(screen.queryByText(/shown/)).not.toBeInTheDocument();
});

test("All events lists every step, and Prompts & answers goes back to two", async () => {
  pageWith(mixedEvents());
  await steps();

  await userEvent.click(modeButton("All events"));

  const all = await steps();
  expect(all).toHaveLength(4);
  expect(modeButton("All events")).toHaveAttribute("aria-pressed", "true");
  expect(modeButton("Prompts & answers")).toHaveAttribute("aria-pressed", "false");
  expect(within(all[1]).getByText("src/")).toBeInTheDocument();
  expect(within(all[2]).getByText("uv run pytest")).toBeInTheDocument();

  await userEvent.click(modeButton("Prompts & answers"));

  expect(await steps()).toHaveLength(2);
  expect(screen.queryByText("uv run pytest")).not.toBeInTheDocument();
});

test("a subagent's answer is hidden by default, shown under All events, and still counted", async () => {
  pageWith([
    event({ event_id: "e3", hook_event_name: "Stop", message: "All green.", status: "idle", received_at: "2026-11-21T12:00:03Z" }),
    event({ event_id: "e2", hook_event_name: "SubagentStop", message: "Subagent report", received_at: "2026-11-21T12:00:02Z" }),
    event({ event_id: "e1", hook_event_name: "UserPromptSubmit", message: "Run the tests", received_at: "2026-11-21T12:00:01Z" }),
  ]);

  expect(await steps()).toHaveLength(2);
  expect(screen.queryByText("Subagent report")).not.toBeInTheDocument();
  expect(screen.getByText(/3 events · 3 steps · 2 shown/)).toBeInTheDocument();

  await userEvent.click(modeButton("All events"));

  const all = await steps();
  expect(all).toHaveLength(3);
  expect(within(all[1]).getByText("Subagent finished")).toBeInTheDocument();
  expect(within(all[1]).getByText("Subagent report")).toBeInTheDocument();
});

test("with no prompt or answer in the events it says so and offers every event", async () => {
  pageWith([event({ hook_event_name: "PreToolUse", message: "Bash: ls" })]);

  expect(await screen.findByText(/No prompts or answers yet\./)).toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Recent events" })).not.toBeInTheDocument();
  expect(screen.getByText(/1 event · 1 step · 0 shown/)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Show all events" }));

  expect(await steps()).toHaveLength(1);
  expect(screen.queryByText(/No prompts or answers yet\./)).not.toBeInTheDocument();
  expect(modeButton("All events")).toHaveAttribute("aria-pressed", "true");
});

test("a session with no events at all keeps its own empty sentence in both modes", async () => {
  pageWith([]);

  expect(await screen.findByText("This session has not sent an event yet.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show all events" })).not.toBeInTheDocument();
});

// --- Last message: a prompt or an answer, unless the session needs you ---------------

async function lastMessageCard(): Promise<HTMLElement> {
  return (await screen.findByRole("heading", { name: "Last message" })).closest(".card") as HTMLElement;
}

test("the Last message of a working session is its prompt, with a kicker, not the tool call", async () => {
  pageWith(mixedEvents(), {
    status: "working",
    last_message: "Read: src/app.py",
    last_turn_kind: "prompt",
    last_turn_message: "Run the tests\n\nand **fix** what fails",
  });

  const card = await lastMessageCard();

  expect(within(card).getByText("Prompt")).toHaveClass("kicker");
  expect(within(card).getByText("fix").tagName).toBe("STRONG");
  expect(within(card).queryByText("Read")).not.toBeInTheDocument();
  await userEvent.click(within(card).getByText("Show raw text"));
  expect(card.querySelector("pre")).toHaveTextContent("and **fix** what fails");
});

test("the Last message of an idle session is its whole answer under FINISHED", async () => {
  const answer = longAnswer();
  pageWith(mixedEvents(), {
    status: "idle",
    last_message: "Read: src/app.py",
    last_turn_kind: "finished",
    last_turn_message: answer,
  });

  const card = await lastMessageCard();

  expect(within(card).getByText("Finished")).toHaveClass("kicker");
  expect(within(card).getAllByRole("row")).toHaveLength(3);
  expect(within(card).getByText(/^Paragraph 6:/)).toBeInTheDocument();
  expect(within(card).getByText("Cut by the reporter.")).toBeInTheDocument();
});

test("a waiting session's Last message is still the permission request", async () => {
  pageWith(mixedEvents(), {
    status: "waiting",
    alerting: true,
    last_message: "Bash: rm -rf .pytest_cache",
    last_turn_kind: "finished",
    last_turn_message: "An old answer",
  });

  const card = await lastMessageCard();

  expect(within(card).getByText("wants to run")).toBeInTheDocument();
  expect(within(card).getByText("rm -rf .pytest_cache")).toBeInTheDocument();
  expect(within(card).queryByText("An old answer")).not.toBeInTheDocument();
});

test("a session with no turn yet shows its current message in the Last message", async () => {
  pageWith([event()], { status: "working", last_message: "Bash: uv run pytest", last_turn_kind: null });

  const card = await lastMessageCard();

  expect(within(card).getByText("Bash")).toBeInTheDocument();
  expect(within(card).getByText("uv run pytest")).toBeInTheDocument();
});

test("a session with no message at all says there is none yet", async () => {
  pageWith([], { status: "working", last_message: null, last_turn_kind: null });

  expect(within(await lastMessageCard()).getByText("No message yet")).toBeInTheDocument();
});

test("showing every event from the empty state keeps the keyboard focus on the toggle", async () => {
  pageWith([event({ hook_event_name: "PreToolUse", message: "Bash: ls" })]);
  const link = await screen.findByRole("button", { name: "Show all events" });

  link.focus();
  await userEvent.keyboard("{Enter}");

  // The link is gone with the empty state; focus must not fall back to the page body.
  expect(await steps()).toHaveLength(1);
  expect(modeButton("All events")).toHaveFocus();
});
