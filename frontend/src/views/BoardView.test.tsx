import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  json,
  project,
  renderWithProviders,
  routeFetch,
  session,
} from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

test("lists sessions once the stream says hello", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, [session({ project: "mopla" })]),
  });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));
  expect(await screen.findByText("mopla")).toBeInTheDocument();
  expect(screen.getByText("live")).toBeInTheDocument();
});

test("a streamed session update replaces its row", async () => {
  routeFetch({ "GET /api/sessions": () => json(200, [session()]) });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));
  await screen.findByText("working");

  const waiting = session({
    status: "waiting",
    alerting: true,
    last_message: "Claude needs your permission to use Bash",
    last_event_received_at: "2026-11-21T12:01:00Z",
  });
  act(() =>
    FakeEventSource.latest().emit("session", {
      type: "session",
      session: waiting,
    }),
  );

  expect(await screen.findByText("waiting")).toBeInTheDocument();
  expect(screen.queryByText("working")).not.toBeInTheDocument();
  expect(screen.getByText("1 need you")).toBeInTheDocument();
  expect(document.title).toBe("(1) Beacon");
});

test("ack silences an alerting session", async () => {
  const alerting = session({ status: "waiting", alerting: true });
  const fetchMock = routeFetch({
    "GET /api/sessions": () => json(200, [alerting]),
    "POST /api/sessions/s1/ack": () => json(200, { ...alerting, alerting: false }),
  });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));

  const row = (await screen.findByText("waiting")).closest("tr")!;
  await userEvent.click(within(row).getByRole("button", { name: "Ack" }));

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/sessions/s1/ack",
    expect.objectContaining({
      body: JSON.stringify({
        seen_event_received_at: alerting.last_event_received_at,
      }),
    }),
  );
  expect(within(row).queryByRole("button", { name: "Ack" })).not.toBeInTheDocument();
});

// An expired login (401) is handled once for every query and mutation by the
// QueryCache in App; see "a 401 from a query shows the login screen" in App.test.tsx.

test("closes the stream when the board goes away", () => {
  routeFetch({});
  const { unmount } = renderWithProviders("/sessions");
  unmount();
  expect(FakeEventSource.latest().closed).toBe(true);
});

test("a session in a project links to the project", async () => {
  routeFetch({
    "GET /api/sessions": () => json(200, [session({ project: "beacon", project_id: "p1" })]),
    "GET /api/projects": () => json(200, [project({ slug: "demo" })]),
  });
  renderWithProviders("/sessions");
  act(() => FakeEventSource.latest().emit("hello", {}));
  const link = await screen.findByRole("link", { name: "beacon" });
  expect(link).toHaveAttribute("href", "/projects/demo");
});
