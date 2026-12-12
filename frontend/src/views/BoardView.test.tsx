import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  health,
  json,
  lease,
  machine,
  project,
  renderWithProviders,
  routeFetch,
  session,
  task,
} from "../test/fakes";

const NOW = "2026-11-21T12:10:00Z";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  // Only the clock: ages ("2 min") are computed from it, the timers stay real.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** Every query the page makes, with an empty answer unless a test says otherwise. */
function routes(overrides: Parameters<typeof routeFetch>[0] = {}) {
  return routeFetch({
    "GET /api/sessions": () => json(200, []),
    "GET /api/tasks": () => json(200, []),
    "GET /api/machines": () => json(200, []),
    "GET /api/projects": () => json(200, []),
    "GET /api/health": () => json(200, health()),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 0, default_partition_rows: 0 }),
    ...overrides,
  });
}

// The regions appear once the sessions have loaded, so they are awaited.
function monitor() {
  return screen.findByRole("region", { name: "Session monitor" });
}
function needsYou() {
  return screen.findByRole("region", { name: "Needs you" });
}
function strip() {
  return screen.findByRole("region", { name: "Summary" });
}

/** A session that waits for permission since `at`. */
function waiting(id: string, at: string, overrides = {}) {
  return session({
    session_id: id,
    status: "waiting",
    alerting: true,
    last_message: "Bash: rm -rf .pytest_cache",
    last_event_received_at: at,
    ...overrides,
  });
}

test("says it is loading until the sessions arrive", () => {
  routes({ "GET /api/sessions": () => new Promise<Response>(() => {}) });
  renderWithProviders("/sessions");
  expect(screen.getByText("Loading…")).toBeInTheDocument();
});

test("a failed read says why, with no board to mislead", async () => {
  routes({ "GET /api/sessions": () => json(500, { detail: "database is down" }) });
  renderWithProviders("/sessions");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
  expect(screen.queryByRole("region", { name: "Session monitor" })).not.toBeInTheDocument();
});

test("no sessions leaves the monitor with its empty hint, and nothing needs you", async () => {
  routes();
  renderWithProviders("/sessions");

  expect((await monitor()).querySelector(".empty")).not.toBeNull();
  expect(within(await needsYou()).getByText(/Nothing needs you/)).toBeInTheDocument();
});

test("lists sessions once the stream says hello", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({ project: "mopla", last_turn_kind: "prompt", last_turn_message: "run the tests" }),
      ]),
  });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));

  const row = (await within(await monitor()).findByText("mopla")).closest("tr")!;
  expect(within(row).getByText("working")).toBeInTheDocument();
  expect(within(row).getByText("mac-mini")).toBeInTheDocument();
  expect(within(row).getByText("\u201crun the tests\u201d")).toBeInTheDocument();
  // 12:00:00 against the 12:10:00 clock.
  expect(within(row).getByText("10 min ago")).toBeInTheDocument();
});

test("a streamed session update replaces its row", async () => {
  routes({ "GET /api/sessions": () => json(200, [session()]) });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));
  await within(await monitor()).findByText("working");

  const update = session({
    status: "waiting",
    alerting: true,
    last_message: "Claude needs your permission to use Bash",
    last_event_received_at: "2026-11-21T12:01:00Z",
  });
  act(() => FakeEventSource.latest().emit("session", { type: "session", session: update }));

  expect(await within(await monitor()).findByText("waiting")).toBeInTheDocument();
  expect(within(await monitor()).queryByText("working")).not.toBeInTheDocument();
  expect(within(await needsYou()).getByText("waiting")).toBeInTheDocument();
  expect(document.title).toBe("(1) Beacon");
});

test("a row shows its tool, what the session wants to run and the task it holds", async () => {
  routes({
    "GET /api/sessions": () => json(200, [waiting("s1", "2026-11-21T12:08:00Z", { project: "billing-api" })]),
    "GET /api/tasks": () =>
      json(200, [task({ task_id: "t9", title: "Fix flaky invoice test", status: "in_progress", assignment: lease({ session_id: "s1", task_id: "t9" }) })]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("wants to run", { exact: false })).closest("tr")!;
  expect(within(row).getByText("Bash")).toBeInTheDocument();
  expect(within(row).getByText("rm -rf .pytest_cache")).toBeInTheDocument();
  expect(await within(row).findByRole("link", { name: "task: Fix flaky invoice test" })).toHaveAttribute(
    "href",
    "/tasks/t9",
  );
});

test("a row shows the command without the set and cd noise, and the whole text in the tooltip", async () => {
  const message = "Bash: set -euo pipefail\ncd /home/dev/beacon && uv run pytest -q";
  routes({
    "GET /api/sessions": () => json(200, [waiting("s1", "2026-11-21T12:08:00Z", { last_message: message })]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("wants to run", { exact: false })).closest("tr")!;

  expect(within(row).getByText("uv run pytest -q")).toBeInTheDocument();
  expect(row).not.toHaveTextContent("set -euo pipefail");
  expect(row.querySelector(".msg")).toHaveAttribute("title", message);
  // Needs you shows the same line, cleaned the same way.
  expect(within(await needsYou()).getByText("uv run pytest -q")).toBeInTheDocument();
});

test("a row shows a file as its directory, muted, and its name", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "waiting",
          alerting: true,
          last_message: "Read: /home/dev/beacon/src/lib/format.ts",
          cwd: "/home/dev/beacon",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("format.ts")).closest("tr")!;

  expect(within(row).getByText("src/lib/")).toBeInTheDocument();
  expect(within(row).getByText("Read")).toBeInTheDocument();
});

test("a finished answer in a row is plain text: no markdown marks, a table as cells", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "idle",
          last_turn_kind: "finished",
          last_turn_message: "**Done** with `x`\n\n| Co | Wynik |\n|---|---|\n| a | b |",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Finished")).closest("tr")!;

  expect(row.querySelector(".msg-text")).toHaveTextContent("Done with x \u21b5 Co \u00b7 Wynik \u21b5 a \u00b7 b");
  expect(row.querySelector(".msg-text")).not.toHaveTextContent(/[*`|]/);
});

test("a row keeps the ellipsis of a message the server clipped, once", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({ status: "idle", last_turn_kind: "finished", last_turn_message: `All done, here is why\u2026` }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Finished")).closest("tr")!;

  expect(row.querySelector(".msg-text")).toHaveTextContent(/^\u201cAll done, here is why\u2026\u201d$/);
});

test("a session's own words are text, never markup", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "idle",
          last_turn_kind: "finished",
          last_turn_message: "<img src=x onerror=alert(1)> done",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Finished")).closest("tr")!;
  expect(row.querySelector("img")).toBeNull();
  expect(within(row).getByText(/<img src=x onerror=alert\(1\)> done/)).toBeInTheDocument();
});

test("a working session shows its last prompt, not the tool call it is running", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "working",
          last_message: "Bash: uv run pytest -q",
          last_turn_kind: "prompt",
          last_turn_message: "Fix the flaky invoice test",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Prompt")).closest("tr")!;

  expect(row.querySelector(".msg-text")).toHaveTextContent(/^\u201cFix the flaky invoice test\u201d$/);
  expect(within(row).queryByText("Bash")).not.toBeInTheDocument();
  expect(within(row).queryByText("uv run pytest -q")).not.toBeInTheDocument();
  expect(row.querySelector(".msg")).toHaveAttribute("title", "Fix the flaky invoice test");
});

test("an idle session shows its last answer under FINISHED, whatever tool ran after it", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "idle",
          last_message: "Read: src/app.py",
          last_turn_kind: "finished",
          last_turn_message: "All green.",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Finished")).closest("tr")!;

  expect(row.querySelector(".msg-text")).toHaveTextContent(/^\u201cAll green\.\u201d$/);
  expect(within(row).queryByText("Read")).not.toBeInTheDocument();
});

test("a prompt that looks like a tool call is still shown as the prompt's words", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [session({ last_turn_kind: "prompt", last_turn_message: "Bash: explain what this does" })]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Prompt")).closest("tr")!;

  expect(row.querySelector(".msg-text")).toHaveTextContent("\u201cBash: explain what this does\u201d");
  expect(row.querySelector(".chip-tool-call")).toBeNull();
});

test("a waiting session still shows the permission request, not an old answer", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        waiting("s1", "2026-11-21T12:08:00Z", {
          last_turn_kind: "finished",
          last_turn_message: "An old answer",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("wants to run", { exact: false })).closest("tr")!;

  expect(within(row).getByText("Bash")).toBeInTheDocument();
  expect(within(row).getByText("rm -rf .pytest_cache")).toBeInTheDocument();
  expect(within(row).queryByText(/An old answer/)).not.toBeInTheDocument();
  // Needs you shows the same request.
  expect(within(await needsYou()).getByText("rm -rf .pytest_cache")).toBeInTheDocument();
});

test("a failed session shows its failure, not an old prompt", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "error",
          alerting: true,
          last_message: "rate_limit",
          last_turn_kind: "prompt",
          last_turn_message: "An old prompt",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("Failed")).closest("tr")!;

  expect(within(row).getByText("rate_limit")).toBeInTheDocument();
  expect(within(row).queryByText(/An old prompt/)).not.toBeInTheDocument();
});

test("Needs you shows a finished session's last answer", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({
          status: "done",
          alerting: true,
          last_turn_kind: "finished",
          last_turn_message: "Shipped it.",
        }),
      ]),
  });
  renderWithProviders("/sessions");

  const card = await needsYou();

  expect(await within(card).findByText("\u201cShipped it.\u201d")).toBeInTheDocument();
  expect(within(card).getByText("Finished")).toBeInTheDocument();
});

test("a closed session with no turn says the session closed", async () => {
  routes({
    "GET /api/sessions": () => json(200, [session({ status: "done", last_message: null })]),
  });
  renderWithProviders("/sessions");

  expect(await within(await monitor()).findByText("session closed")).toBeInTheDocument();
});

test("a session with no turn yet says there is no message, whatever tool it ran", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [session({ status: "idle", last_message: "Bash: ls", last_turn_kind: null })]),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("No message yet")).closest("tr")!;

  expect(within(row).queryByText("ls")).not.toBeInTheDocument();
});

test("a session in a project links to the project", async () => {
  routes({
    "GET /api/sessions": () => json(200, [session({ project: "beacon", project_id: "p1" })]),
    "GET /api/projects": () => json(200, [project({ slug: "demo" })]),
  });
  renderWithProviders("/sessions");
  const link = await within(await monitor()).findByRole("link", { name: "beacon" });
  expect(link).toHaveAttribute("href", "/projects/demo");
});

test("a row opens its session", async () => {
  routes({
    "GET /api/sessions": () => json(200, [session({ session_id: "s7" })]),
    "GET /api/sessions/s7": () =>
      json(200, { ...session({ session_id: "s7" }), recent_events: [] }),
  });
  const { router } = renderWithProviders("/sessions");

  await userEvent.click(await within(await monitor()).findByRole("link", { name: "mac-mini, open session" }));

  expect(router.state.location.pathname).toBe("/sessions/s7");
});

test("Quarantine is offered for a session in a project only", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        session({ session_id: "in", machine: "alpha", project_id: "p1" }),
        session({ session_id: "out", machine: "beta", project_id: null }),
      ]),
    "GET /api/ledger/quarantine": () => json(200, []),
  });
  renderWithProviders("/sessions");

  const inProject = (await within(await monitor()).findByText("alpha")).closest("tr")!;
  const outside = within(await monitor()).getByText("beta").closest("tr")!;
  expect(within(inProject).getByRole("button", { name: /Quarantine/ })).toBeInTheDocument();
  expect(within(outside).queryByRole("button", { name: /Quarantine/ })).not.toBeInTheDocument();
});

test("Needs you lists the alerting sessions, the longest wait first", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        waiting("recent", "2026-11-21T12:08:00Z", { machine: "recent-box" }),
        session({ session_id: "fine", machine: "fine-box" }),
        waiting("long", "2026-11-21T11:56:00Z", { machine: "long-box" }),
      ]),
  });
  renderWithProviders("/sessions");

  const items = await within(await needsYou()).findAllByRole("listitem");
  expect(items.map((item) => within(item).getByRole("link", { name: /box/ }).textContent)).toEqual([
    "long-box \u00b7 beacon",
    "recent-box \u00b7 beacon",
  ]);
  // The age of each wait, from Beacon's receive time.
  expect(within(items[0]).getByText("14 min")).toBeInTheDocument();
  expect(within(items[1]).getByText("2 min")).toBeInTheDocument();
});

test("ledger proposals waiting are counted under Needs you, and link to Review", async () => {
  routes({
    "GET /api/sessions": () => json(200, [waiting("a", "2026-11-21T12:08:00Z")]),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 2, default_partition_rows: 0 }),
  });
  renderWithProviders("/sessions");

  expect(await within(await needsYou()).findByText("2 ledger proposals wait")).toBeInTheDocument();
  expect(within(await needsYou()).getByRole("link", { name: "Review" })).toHaveAttribute("href", "/review");
});

test("with no proposals waiting the Needs you card has no Review line", async () => {
  routes({ "GET /api/sessions": () => json(200, [waiting("a", "2026-11-21T12:08:00Z")]) });
  renderWithProviders("/sessions");

  await within(await needsYou()).findByText("waiting");
  expect(within(await needsYou()).queryByRole("link", { name: "Review" })).not.toBeInTheDocument();
});

test("the summary strip counts what needs you, the sessions by status, tasks and stale ones", async () => {
  routes({
    "GET /api/sessions": () =>
      json(200, [
        waiting("w", "2026-11-21T11:56:00Z"),
        session({ session_id: "e", status: "error", alerting: true, last_event_received_at: "2026-11-21T12:04:00Z" }),
        session({ session_id: "d", status: "done", alerting: true, last_event_received_at: "2026-11-21T12:05:00Z" }),
        session({ session_id: "k", status: "idle", stale: true, machine: "edge-box" }),
        session({ session_id: "g" }),
      ]),
    "GET /api/tasks": () =>
      json(200, [
        task({ task_id: "1", status: "in_progress" }),
        task({ task_id: "2", status: "blocked" }),
        task({ task_id: "3", status: "review" }),
        task({ task_id: "4", status: "queued" }),
      ]),
  });
  renderWithProviders("/sessions");

  const needs = within(await within(await strip()).findByRole("group", { name: "Needs you" }));
  expect(needs.getByText("3")).toBeInTheDocument();
  expect(needs.getByText("1 waiting")).toBeInTheDocument();
  expect(needs.getByText("1 error")).toBeInTheDocument();
  expect(needs.getByText("1 done")).toBeInTheDocument();
  expect(needs.getByText("14 min")).toBeInTheDocument(); // the oldest wait

  const all = within(within(await strip()).getByRole("group", { name: "Sessions" }));
  expect(all.getByText("5")).toBeInTheDocument();
  expect(all.getByText("working", { exact: false })).toHaveTextContent("working 1");

  const tasks = within(await within(await strip()).findByRole("group", { name: "Tasks in flight" }));
  await tasks.findByText("2"); // in progress and blocked
  expect(tasks.getByRole("link", { name: "Open the board" })).toHaveAttribute("href", "/tasks");

  const stale = within(within(await strip()).getByRole("group", { name: "Stale" }));
  expect(stale.getByText("1")).toBeInTheDocument();
  expect(stale.getByText("edge-box")).toBeInTheDocument();
});

test("the machines tile counts the machines reporting and names the quietest", async () => {
  routes({
    "GET /api/machines": () =>
      json(200, [
        machine({ machine_id: "a", name: "mac-mini", last_seen_at: "2026-11-21T12:09:00Z" }),
        machine({ machine_id: "b", name: "edge-box", last_seen_at: "2026-11-21T09:10:00Z" }),
      ]),
  });
  renderWithProviders("/sessions");

  const tile = within(await within(await strip()).findByRole("group", { name: "Machines" }));
  expect(await tile.findByText(/reported in the last 15 min/)).toBeInTheDocument();
  expect(tile.getByText("1")).toBeInTheDocument();
  expect(tile.getByText("edge-box")).toBeInTheDocument();
  expect(tile.getByText(/last seen 3 h ago/)).toBeInTheDocument();
});

test("a tile whose data cannot be read says so without hiding the rest", async () => {
  routes({
    "GET /api/sessions": () => json(200, [session()]),
    "GET /api/tasks": () => json(500, { detail: "tasks are down" }),
  });
  renderWithProviders("/sessions");

  expect(await within(await strip()).findByRole("alert")).toHaveTextContent("tasks are down");
  expect(within(await monitor()).getByText("working")).toBeInTheDocument();
});

test("ack silences an alerting session in the monitor and in Needs you", async () => {
  const alerting = waiting("s1", "2026-11-21T12:08:00Z");
  const fetchMock = routes({
    "GET /api/sessions": () => json(200, [alerting]),
    "POST /api/sessions/s1/ack": () => json(200, { ...alerting, alerting: false }),
  });
  renderWithProviders("/sessions");

  const row = (await within(await monitor()).findByText("waiting")).closest("tr")!;
  await userEvent.click(within(row).getByRole("button", { name: /^Ack/ }));

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/sessions/s1/ack",
    expect.objectContaining({
      body: JSON.stringify({ seen_event_received_at: alerting.last_event_received_at }),
    }),
  );
  expect(within(row).queryByRole("button", { name: /^Ack/ })).not.toBeInTheDocument();
  expect(within(await needsYou()).getByText(/Nothing needs you/)).toBeInTheDocument();
  // The row itself stays: an Ack silences the alert, it does not hide the session.
  expect(within(await monitor()).getByText("waiting")).toBeInTheDocument();
});

test("a failed Ack says why and leaves the session needing you", async () => {
  routes({
    "GET /api/sessions": () => json(200, [waiting("s1", "2026-11-21T12:08:00Z")]),
    "POST /api/sessions/s1/ack": () => json(404, { detail: "unknown session" }),
  });
  renderWithProviders("/sessions");

  await userEvent.click(await within(await needsYou()).findByRole("button", { name: /^Ack/ }));

  expect(await within(await needsYou()).findByRole("alert")).toHaveTextContent("unknown session");
  expect(within(await needsYou()).getByRole("button", { name: /^Ack/ })).toBeEnabled();
});

// An expired login (401) is handled once for every query and mutation by the
// QueryCache in App; see "a 401 from a query shows the login screen" in App.test.tsx.

test("closes the stream when the board goes away", () => {
  routes();
  const { unmount } = renderWithProviders("/sessions");
  unmount();
  expect(FakeEventSource.latest().closed).toBe(true);
});

test("a monitor row copies its session's ID without opening the session", async () => {
  const user = userEvent.setup();
  routes({
    "GET /api/sessions": () =>
      json(200, [session({ session_id: "01a25288-09e2-7551-a1c0-da5be035e8f2", machine: "studio", project: "mopla" })]),
  });
  renderWithProviders("/sessions");

  await user.click(await screen.findByRole("button", { name: "Copy ID of studio \u00b7 mopla" }));
  expect(await navigator.clipboard.readText()).toBe("01a25288-09e2-7551-a1c0-da5be035e8f2");
  expect(screen.getByRole("heading", { name: "Session monitor" })).toBeInTheDocument();
});
