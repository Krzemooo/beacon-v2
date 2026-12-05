import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  health,
  json,
  machine,
  renderWithProviders,
  routeFetch,
  session,
} from "./test/fakes";
import { setViewport, stubViewport } from "./test/viewport";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

function routes(overrides: Parameters<typeof routeFetch>[0] = {}) {
  return routeFetch({
    "GET /api/sessions": () =>
      json(200, [session({ session_id: "a", status: "waiting", alerting: true })]),
    "GET /api/tasks": () => json(200, []),
    "GET /api/machines": () => json(200, [machine()]),
    "GET /api/projects": () => json(200, []),
    "GET /api/health": () => json(200, health()),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 2, default_partition_rows: 0 }),
    ...overrides,
  });
}

const tabBar = () => screen.getByRole("navigation", { name: "Main" });

test("a phone gets a tab bar with the pages used from a pocket, and no sidebar", async () => {
  stubViewport(true);
  routes();
  renderWithProviders("/sessions");

  const tabs = within(tabBar());
  // Badges are part of the link's name, as in the sidebar.
  expect(await tabs.findByRole("link", { name: "Sessions 1 need you" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(
    await tabs.findByRole("link", { name: "Review 2 waiting for review" }),
  ).toBeInTheDocument();
  expect(tabs.getByRole("link", { name: "Tasks" })).toBeInTheDocument();
  expect(tabs.getByRole("link", { name: "Chat" })).toBeInTheDocument();
  expect(tabs.getByRole("button", { name: "More" })).toBeInTheDocument();
  // The pages that do not fit are behind More, not in the bar.
  expect(tabs.queryByRole("link", { name: "Machines" })).not.toBeInTheDocument();
  expect(screen.queryByText("Control room")).not.toBeInTheDocument();
  // One heading names the page; the breadcrumb is the desktop's.
  expect(screen.getByRole("heading", { level: 1, name: "Sessions" })).toBeInTheDocument();
  expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).not.toBeInTheDocument();
});

test("a desktop window keeps the sidebar and has no tab bar", async () => {
  stubViewport(false);
  routes();
  renderWithProviders("/sessions");

  expect(await screen.findByText("Control room")).toBeInTheDocument();
  expect(within(tabBar()).queryByRole("button", { name: "More" })).not.toBeInTheDocument();
});

test("rotating the phone to a wide window swaps the navigation without a reload", async () => {
  stubViewport(true);
  routes();
  renderWithProviders("/sessions");
  await screen.findByRole("button", { name: "More" });

  act(() => setViewport(false));
  expect(await screen.findByText("Control room")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "More" })).not.toBeInTheDocument();
});

test("More lists the other pages and the status, and a link closes it", async () => {
  stubViewport(true);
  routes();
  const { router } = renderWithProviders("/sessions");
  await userEvent.click(await screen.findByRole("button", { name: "More" }));

  const sheet = screen.getByRole("dialog", { name: "More" });
  expect(
    within(sheet)
      .getAllByRole("link")
      .map((link) => link.textContent),
  ).toEqual(["Machines", "Projects", "Audit", "Settings"]);
  expect(within(sheet).getByRole("region", { name: "System status" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "More" })).toHaveAttribute("aria-expanded", "true");

  await userEvent.click(within(sheet).getByRole("link", { name: "Projects" }));
  expect(router.state.location.pathname).toBe("/projects");
  expect(screen.queryByRole("dialog", { name: "More" })).not.toBeInTheDocument();
  // On a page that lives behind More, More is the lit tab.
  expect(screen.getByRole("button", { name: "More" })).toHaveClass("active");
});

test("More closes by Escape and by a tap outside", async () => {
  stubViewport(true);
  routes();
  renderWithProviders("/sessions");
  const more = await screen.findByRole("button", { name: "More" });

  await userEvent.click(more);
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "More" })).not.toBeInTheDocument();

  await userEvent.click(more);
  await userEvent.click(screen.getByRole("button", { name: "Close menu" }));
  expect(screen.queryByRole("dialog", { name: "More" })).not.toBeInTheDocument();
});

test("Log out is in More", async () => {
  stubViewport(true);
  const fetchMock = routes({ "POST /api/auth/logout": () => json(204, null) });
  const onLoggedOut = vi.fn();
  renderWithProviders("/sessions", { onLoggedOut });
  await userEvent.click(await screen.findByRole("button", { name: "More" }));
  await userEvent.click(screen.getByRole("button", { name: "Log out" }));

  await vi.waitFor(() => expect(onLoggedOut).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/auth/logout",
    expect.objectContaining({ method: "POST" }),
  );
});
