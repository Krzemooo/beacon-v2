import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import { FakeEventSource, json, renderWithProviders, routeFetch, session } from "./test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const frame = (s: ReturnType<typeof session>) => ({ type: "session", session: s });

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

test("a session frame updates the board while on the machines page", async () => {
  let onServer = session();
  routeFetch({
    "GET /api/sessions": () => json(200, [onServer]),
    "GET /api/machines": () => json(200, []),
  });
  const { queryClient } = renderWithProviders("/sessions");
  await screen.findByText("working");
  await userEvent.click(screen.getByRole("link", { name: "Machines" }));
  await screen.findByRole("button", { name: "Add machine" });

  const waiting = session({ status: "waiting", alerting: true });
  onServer = waiting; // what a refetch on returning to the board will see
  act(() => FakeEventSource.latest().emit("session", frame(waiting)));
  // The frame went straight into the cache while the board was not on screen.
  expect(queryClient.getQueryData(["sessions"])).toEqual([waiting]);

  // The title follows the stream on a page that does not show the board...
  await vi.waitFor(() => expect(document.title).toBe("(1) Beacon"));
  // ...and the board is current when we go back, with the one stream still open.
  await userEvent.click(screen.getByRole("link", { name: "Sessions" }));
  expect(await screen.findByText("waiting")).toBeInTheDocument();
  expect(FakeEventSource.instances).toHaveLength(1);
  expect(FakeEventSource.latest().closed).toBe(false);
});

test("resync reloads what is on screen", async () => {
  let machine = "studio";
  const fetchMock = routeFetch({
    "GET /api/sessions": () => json(200, [session({ machine })]),
  });
  renderWithProviders("/sessions");
  await screen.findByText("studio");
  const loads = () => fetchMock.mock.calls.filter(([url]) => url === "/api/sessions").length;
  const before = loads();

  machine = "laptop";
  act(() => FakeEventSource.latest().emit("resync", { type: "resync" }));

  expect(await screen.findByText("laptop")).toBeInTheDocument();
  expect(loads()).toBeGreaterThan(before);
});

test("hello reloads, and unknown frames are ignored", async () => {
  const fetchMock = routeFetch({ "GET /api/sessions": () => json(200, [session()]) });
  renderWithProviders("/sessions");
  await screen.findByText("working");
  const loads = () => fetchMock.mock.calls.filter(([url]) => url === "/api/sessions").length;

  act(() => FakeEventSource.latest().emit("something-new", { type: "something-new" }));
  const afterUnknown = loads();
  expect(screen.getByText("working")).toBeInTheDocument();

  act(() => FakeEventSource.latest().emit("hello", {}));
  await vi.waitFor(() => expect(loads()).toBeGreaterThan(afterUnknown));
});
