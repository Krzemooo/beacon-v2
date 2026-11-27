import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { FakeEventSource, json, routeFetch, session } from "../test/fakes";
import { BoardView } from "./BoardView";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

test("lists sessions once the stream says hello", async () => {
  routeFetch({ "GET /api/sessions": () => json(200, [session({ project: "mopla" })]) });
  render(<BoardView onLoggedOut={() => {}} />);
  act(() => FakeEventSource.latest().emit("hello", {}));
  expect(await screen.findByText("mopla")).toBeInTheDocument();
  expect(screen.getByText("live")).toBeInTheDocument();
});

test("a streamed session update replaces its row", async () => {
  routeFetch({ "GET /api/sessions": () => json(200, [session()]) });
  render(<BoardView onLoggedOut={() => {}} />);
  act(() => FakeEventSource.latest().emit("hello", {}));
  await screen.findByText("working");

  const waiting = session({
    status: "waiting",
    alerting: true,
    last_message: "Claude needs your permission to use Bash",
    last_event_received_at: "2026-11-21T12:01:00Z",
  });
  act(() => FakeEventSource.latest().emit("session", { type: "session", session: waiting }));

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
  render(<BoardView onLoggedOut={() => {}} />);
  act(() => FakeEventSource.latest().emit("hello", {}));

  const row = (await screen.findByText("waiting")).closest("tr")!;
  await userEvent.click(within(row).getByRole("button", { name: "Ack" }));

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/sessions/s1/ack",
    expect.objectContaining({
      body: JSON.stringify({ seen_event_received_at: alerting.last_event_received_at }),
    }),
  );
  expect(within(row).queryByRole("button", { name: "Ack" })).not.toBeInTheDocument();
});

test("an expired login goes back to the login screen", async () => {
  routeFetch({ "GET /api/sessions": () => json(401, { detail: "not logged in" }) });
  const onLoggedOut = vi.fn();
  render(<BoardView onLoggedOut={onLoggedOut} />);
  act(() => FakeEventSource.latest().emit("hello", {}));
  await vi.waitFor(() => expect(onLoggedOut).toHaveBeenCalled());
});

test("closes the stream when the board goes away", () => {
  routeFetch({});
  const { unmount } = render(<BoardView onLoggedOut={() => {}} />);
  unmount();
  expect(FakeEventSource.latest().closed).toBe(true);
});
