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
  const facts = screen.getByRole("heading", { name: "Details" }).closest(".card")!;
  expect(within(facts as HTMLElement).getByText("/work/billing-api")).toBeInTheDocument();
  expect(within(facts as HTMLElement).getByText("main")).toBeInTheDocument();
  expect(within(facts as HTMLElement).getByText("2 min ago")).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "task: Fix flaky invoice test" })).toHaveAttribute(
    "href",
    "/tasks/t9",
  );

  const events = within(screen.getByRole("list", { name: "Recent events" })).getAllByRole("listitem");
  expect(events).toHaveLength(2);
  expect(within(events[0]).getByText("waiting")).toBeInTheDocument();
  expect(within(events[0]).getByText("PermissionRequest")).toBeInTheDocument();
  expect(within(events[0]).getByText("Bash")).toBeInTheDocument();
  expect(within(events[1]).getByText("Edit")).toBeInTheDocument();
  expect(within(events[1]).getByText("src/invoices.py")).toBeInTheDocument();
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

  expect(await screen.findByText("docs/board.md")).toBeInTheDocument();
});

test("the back link returns to the board", async () => {
  routes();
  const { router } = renderWithProviders("/sessions/s1");

  await userEvent.click(await screen.findByRole("link", { name: "Back to sessions" }));

  expect(router.state.location.pathname).toBe("/sessions");
});
