import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { createMemoryRouter, Link } from "react-router";
import { RouterProvider } from "react-router/dom";
import { afterEach, beforeEach, vi } from "vitest";
import { PanelLayout } from "../PanelLayout";
import { FakeEventSource, json, routeFetch } from "../test/fakes";
import { TopbarActions } from "./TopbarActions";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  routeFetch({ "GET /api/sessions": () => json(200, []) });
});
afterEach(() => vi.unstubAllGlobals());

/** A page that puts its main action in the top bar, as the Tasks page does. */
function PageWithAction() {
  const [clicks, setClicks] = useState(0);
  return (
    <section>
      <TopbarActions>
        <button type="button" className="btn-primary" onClick={() => setClicks(clicks + 1)}>
          New task
        </button>
      </TopbarActions>
      <p>Clicked {clicks} times</p>
      <Link to="/other">Elsewhere</Link>
    </section>
  );
}

function renderLayout() {
  const router = createMemoryRouter(
    [
      {
        element: <PanelLayout onLoggedOut={() => {}} />,
        children: [
          { path: "/tasks", element: <PageWithAction /> },
          { path: "/other", element: <p>Another page</p> },
        ],
      },
    ],
    { initialEntries: ["/tasks"] },
  );
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

test("a page's action shows in the top bar, between the breadcrumb and the Live pill", async () => {
  renderLayout();
  const top = screen.getByRole("banner");
  const action = await within(top).findByRole("button", { name: "New task" });
  const crumbs = within(top).getByRole("navigation", { name: "Breadcrumb" });
  const live = within(top).getByText("Connecting");
  expect(crumbs.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(action.compareDocumentPosition(live) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // Not in the page's own markup.
  expect(within(screen.getByRole("main")).queryByRole("button", { name: "New task" })).toBeNull();
});

test("the action stays wired to its page and leaves with it", async () => {
  renderLayout();
  await userEvent.click(await screen.findByRole("button", { name: "New task" }));
  expect(screen.getByText("Clicked 1 times")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("link", { name: "Elsewhere" }));
  expect(await screen.findByText("Another page")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "New task" })).toBeNull();
});

test("outside the layout there is no top bar, and nothing is rendered", () => {
  render(
    <TopbarActions>
      <button type="button">New task</button>
    </TopbarActions>,
  );
  expect(screen.queryByRole("button", { name: "New task" })).toBeNull();
});
