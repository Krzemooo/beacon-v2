import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { SessionSummary } from "./api/client";
import {
  FakeEventSource,
  health,
  json,
  machine,
  renderWithProviders,
  routeFetch,
  session,
} from "./test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const frame = (s: SessionSummary) => ({ type: "session", session: s });
const secondsAgo = (s: number) => new Date(Date.now() - s * 1000).toISOString();
const systemStatus = () => screen.getByRole("region", { name: "System status" });

test("the root path redirects to the board", async () => {
  routeFetch({ "GET /api/sessions": () => json(200, [session({ machine: "studio" })]) });
  const { router } = renderWithProviders("/");
  expect(await screen.findByText("studio")).toBeInTheDocument();
  expect(router.state.location.pathname).toBe("/sessions");
});

test("an unknown path says so inside the layout", async () => {
  routeFetch({ "GET /api/sessions": () => json(200, []) });
  renderWithProviders("/nope");
  expect(await screen.findByText("Page not found.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Sessions" })).toBeInTheDocument();
});

test("the sidebar groups the pages and marks the current one", async () => {
  routeFetch({ "GET /api/machines": () => json(200, []) });
  renderWithProviders("/machines");
  await screen.findByRole("button", { name: "Add machine" });

  const links = (group: string) =>
    within(screen.getByRole("list", { name: group }))
      .getAllByRole("link")
      .map((link) => link.textContent);
  expect(links("Monitor")).toEqual(["Sessions", "Tasks", "Machines", "Projects"]);
  expect(links("Orchestrate")).toEqual(["Chat", "Review"]);
  expect(links("System")).toEqual(["Audit", "Settings"]);

  const nav = screen.getByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Machines" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(nav).getByRole("link", { name: "Tasks" })).not.toHaveAttribute("aria-current");
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(within(crumbs).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "Monitor",
    "Machines",
  ]);
});

test("a page below a section keeps the section active in the sidebar and the breadcrumb", async () => {
  routeFetch({});
  renderWithProviders("/settings/actions");
  const nav = screen.getByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(crumbs).toHaveTextContent("SystemSettings");
});

test("the badges count the sessions that need you and the entries waiting for review", async () => {
  routeFetch({
    "GET /api/sessions": () =>
      json(200, [
        session({ session_id: "a", status: "waiting", alerting: true }),
        session({ session_id: "b", status: "error", alerting: true }),
        session({ session_id: "c" }),
      ]),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 3, default_partition_rows: 0 }),
  });
  renderWithProviders("/sessions");

  const nav = screen.getByRole("navigation", { name: "Main" });
  expect(await within(nav).findByRole("link", { name: "Sessions 2 need you" })).toBeInTheDocument();
  expect(await within(nav).findByRole("link", { name: "Review 3 waiting for review" })).toBeInTheDocument();
  // A page with nothing to count has no badge.
  expect(within(nav).getByRole("link", { name: "Tasks" })).toBeInTheDocument();
  // The top bar repeats the sessions count, as a way to the board.
  const top = screen.getByRole("banner");
  expect(within(top).getByRole("link", { name: "2 need you" })).toHaveAttribute("href", "/sessions");
  await vi.waitFor(() => expect(document.title).toBe("(2) Beacon"));
});

test("nothing to count shows no badge and no need-you pill", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, [session()]),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 0, default_partition_rows: 0 }),
  });
  renderWithProviders("/sessions");
  await screen.findByRole("cell", { name: /working/ }); // the monitor row; the strip and Needs you repeat the word
  expect(screen.getByRole("link", { name: "Sessions" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Review" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /need you/ })).toBeNull();
});

test("the system status shows a healthy backend", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, []),
    "GET /api/health": () => json(200, health({ worker_seen_at: secondsAgo(6) })),
    "GET /api/machines": () =>
      json(200, [
        machine({ machine_id: "m1", last_seen_at: secondsAgo(60) }),
        machine({ machine_id: "m2", last_seen_at: secondsAgo(3 * 3600) }),
        // A revoked machine is not counted at all.
        machine({ machine_id: "m3", revoked_at: secondsAgo(60), last_seen_at: secondsAgo(60) }),
      ]),
    "GET /api/ai/status": () => json(200, { configured: true, reachable: true, models: [] }),
  });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));

  const status = systemStatus();
  expect(await within(status).findByText("Beacon 2.0.0.dev0")).toBeInTheDocument();
  expect(status).toHaveTextContent(/Live updates\s*live/);
  expect(status).toHaveTextContent(/Database\s*ok/);
  expect(status).toHaveTextContent(/Worker\s*\d+ s ago/);
  expect(await within(status).findByText("1 / 2")).toBeInTheDocument();
  expect(await within(status).findByText("reachable")).toBeInTheDocument();
  expect(status).toHaveTextContent(/AI endpoint\s*reachable/);
});

test("the system status says what it could not reach, without breaking the page", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, [session({ machine: "studio" })]),
    // /api/health answers 503 exactly when the database is down.
    "GET /api/health": () => json(503, { status: "degraded" }),
    "GET /api/machines": () => json(500, { detail: "boom" }),
    "GET /api/ai/status": () => json(200, { configured: true, reachable: false, models: [] }),
  });
  renderWithProviders("/sessions");

  // The page itself is unaffected.
  expect(await screen.findByText("studio")).toBeInTheDocument();
  const status = systemStatus();
  expect(await within(status).findByText("Beacon, version unknown")).toBeInTheDocument();
  await vi.waitFor(() => expect(status).toHaveTextContent(/Database\s*unreachable/));
  expect(status).toHaveTextContent(/Worker\s*unknown/);
  expect(status).toHaveTextContent(/Machines\s*unknown/);
  await vi.waitFor(() => expect(status).toHaveTextContent(/AI endpoint\s*unreachable/));
});

test("an AI endpoint that is not configured reads as off", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, []),
    "GET /api/ai/status": () => json(200, { configured: false, reachable: null, models: [] }),
  });
  renderWithProviders("/sessions");
  const status = systemStatus();
  await vi.waitFor(() => expect(status).toHaveTextContent(/AI endpoint\s*off/));
});

test("the Live pill and the status follow the stream: connecting, live, reconnecting", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, []),
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: true }),
  });
  const onLoggedOut = vi.fn();
  renderWithProviders("/sessions", { onLoggedOut });
  const top = screen.getByRole("banner");
  const status = systemStatus();
  expect(within(top).getByText("Connecting")).toBeInTheDocument();
  expect(status).toHaveTextContent(/Live updates\s*connecting/);

  act(() => FakeEventSource.latest().emit("hello", {}));
  expect(within(top).getByText("Live")).toBeInTheDocument();
  expect(status).toHaveTextContent(/Live updates\s*live/);

  act(() => FakeEventSource.latest().onerror?.());
  expect(within(top).getByText("Reconnecting")).toBeInTheDocument();
  expect(status).toHaveTextContent(/Live updates\s*reconnecting/);
  // Still logged in: a network blip does not log out.
  await vi.waitFor(() => expect(onLoggedOut).not.toHaveBeenCalled());
});

test("a stream error with an expired login logs out", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, []),
    "GET /api/auth/me": () => json(200, { configured: true, authenticated: false }),
  });
  const onLoggedOut = vi.fn();
  renderWithProviders("/sessions", { onLoggedOut });
  act(() => FakeEventSource.latest().onerror?.());
  await vi.waitFor(() => expect(onLoggedOut).toHaveBeenCalled());
});

test("Log out ends the session", async () => {
  const fetchMock = routeFetch({
    "GET /api/sessions": () => json(200, []),
    "POST /api/auth/logout": () => json(204, null),
  });
  const onLoggedOut = vi.fn();
  renderWithProviders("/sessions", { onLoggedOut });
  await userEvent.click(screen.getByRole("button", { name: "Log out" }));
  await vi.waitFor(() => expect(onLoggedOut).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledWith("/api/auth/logout", expect.anything());
});

test("a session frame updates the board while on the machines page", async () => {
  let onServer = session();
  routeFetch({
    "GET /api/sessions": () => json(200, [onServer]),
    "GET /api/machines": () => json(200, []),
  });
  const { queryClient } = renderWithProviders("/sessions");
  await screen.findByRole("cell", { name: /working/ }); // the monitor row; the strip and Needs you repeat the word
  await userEvent.click(screen.getByRole("link", { name: "Machines" }));
  await screen.findByRole("button", { name: "Add machine" });

  const waiting = session({ status: "waiting", alerting: true });
  onServer = waiting; // what a refetch on returning to the board will see
  act(() => FakeEventSource.latest().emit("session", frame(waiting)));
  // The frame went straight into the cache while the board was not on screen.
  expect(queryClient.getQueryData(["sessions"])).toEqual([waiting]);

  // The title and the badge follow the stream on a page that does not show the board...
  await vi.waitFor(() => expect(document.title).toBe("(1) Beacon"));
  // ...and the board is current when we go back, with the one stream still open.
  await userEvent.click(screen.getByRole("link", { name: "Sessions 1 need you" }));
  expect(await screen.findByRole("cell", { name: /waiting/ })).toBeInTheDocument();
  expect(FakeEventSource.instances).toHaveLength(1);
  expect(FakeEventSource.latest().closed).toBe(false);
});

test("a frame for a session that lost its project removes it from the list", async () => {
  const kept = session({ session_id: "kept", machine: "studio" });
  const unlinked = session({ session_id: "gone", machine: "laptop" });
  routeFetch({ "GET /api/sessions": () => json(200, [kept, unlinked]) });
  const { queryClient } = renderWithProviders("/sessions");
  expect(await screen.findByText("laptop")).toBeInTheDocument();

  act(() =>
    FakeEventSource.latest().emit("session", frame({ ...unlinked, project_id: null })),
  );

  expect(queryClient.getQueryData<SessionSummary[]>(["sessions"])).toEqual([kept]);
  await vi.waitFor(() => expect(screen.queryByText("laptop")).not.toBeInTheDocument());
  expect(screen.getByText("studio")).toBeInTheDocument();
});

test("resync reloads what is on screen", async () => {
  let machineName = "studio";
  const fetchMock = routeFetch({
    "GET /api/sessions": () => json(200, [session({ machine: machineName })]),
  });
  renderWithProviders("/sessions");
  await screen.findByText("studio");
  const loads = () => fetchMock.mock.calls.filter(([url]) => url === "/api/sessions").length;
  const before = loads();

  machineName = "laptop";
  act(() => FakeEventSource.latest().emit("resync", { type: "resync" }));

  expect(await screen.findByText("laptop")).toBeInTheDocument();
  expect(loads()).toBeGreaterThan(before);
});

test("hello reloads, and unknown frames are ignored", async () => {
  const fetchMock = routeFetch({ "GET /api/sessions": () => json(200, [session()]) });
  renderWithProviders("/sessions");
  await screen.findByRole("cell", { name: /working/ }); // the monitor row; the strip and Needs you repeat the word
  const loads = () => fetchMock.mock.calls.filter(([url]) => url === "/api/sessions").length;

  act(() => FakeEventSource.latest().emit("something-new", { type: "something-new" }));
  const afterUnknown = loads();
  expect(screen.getByRole("cell", { name: /working/ })).toBeInTheDocument();

  act(() => FakeEventSource.latest().emit("hello", {}));
  await vi.waitFor(() => expect(loads()).toBeGreaterThan(afterUnknown));
});
