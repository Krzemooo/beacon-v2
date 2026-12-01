import { screen } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  json,
  project,
  renderWithProviders,
  routeFetch,
} from "../../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const base = {
  "GET /api/projects/demo": () => json(200, project()),
  "GET /api/sessions?project=demo": () => json(200, []),
};

test("the current tab says it is loading, not that nothing is decided", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/ledger/current": () => new Promise<Response>(() => undefined),
  });
  renderWithProviders("/projects/demo?tab=current");
  expect(await screen.findByRole("heading", { name: /Current decisions/ })).toBeInTheDocument();
  expect(screen.getByText("Loading…")).toBeInTheDocument();
  expect(screen.queryByText("Nothing decided yet.")).toBeNull();
});

test("the current tab says so when nothing is decided", async () => {
  routeFetch({ ...base, "GET /api/projects/demo/ledger/current": () => json(200, []) });
  renderWithProviders("/projects/demo?tab=current");
  expect(await screen.findByText("Nothing decided yet.")).toBeInTheDocument();
});

test("a failed read of the current decisions shows the error", async () => {
  routeFetch({
    ...base,
    "GET /api/projects/demo/ledger/current": () => json(500, { detail: "ledger is down" }),
  });
  renderWithProviders("/projects/demo?tab=current");
  expect(await screen.findByRole("alert")).toHaveTextContent("ledger is down");
});
