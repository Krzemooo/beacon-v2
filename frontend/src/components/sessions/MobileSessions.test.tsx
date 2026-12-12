import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  health,
  json,
  renderWithProviders,
  routeFetch,
  session,
} from "../../test/fakes";
import { stubViewport } from "../../test/viewport";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  stubViewport(true);
});
afterEach(() => vi.unstubAllGlobals());

const needsYou = session({
  session_id: "w",
  machine: "mac-mini",
  project: "beacon",
  status: "waiting",
  alerting: true,
  last_message: "Which database should the importer use?",
});
const working = session({
  session_id: "k",
  machine: "studio",
  project: "mopla",
  status: "working",
});
const idle = session({ session_id: "i", machine: "laptop", project: "stampulse", status: "idle" });

function routes(sessions: ReturnType<typeof session>[], overrides = {}) {
  return routeFetch({
    "GET /api/sessions": () => json(200, sessions),
    "GET /api/tasks": () => json(200, []),
    "GET /api/machines": () => json(200, []),
    "GET /api/projects": () => json(200, []),
    "GET /api/health": () => json(200, health()),
    "GET /api/ledger/health": () => json(200, { pending_reviews: 0, default_partition_rows: 0 }),
    ...overrides,
  });
}

const chip = (name: RegExp) => screen.findByRole("button", { name });
const cards = () => within(screen.getByRole("list")).getAllByRole("listitem");

test("opens on the sessions that need you, and the other filters show the rest", async () => {
  routes([working, needsYou, idle]);
  renderWithProviders("/sessions");

  // Counts are in the chips; the default is what a phone is picked up for.
  expect(await chip(/^Needs you 1$/)).toHaveAttribute("aria-pressed", "true");
  expect(cards()).toHaveLength(1);
  expect(within(cards()[0]!).getByText(/Which database/)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /^Working 1$/ }));
  expect(cards().map((card) => within(card).getByRole("link").textContent)).toEqual([
    "studio · mopla",
  ]);

  await userEvent.click(screen.getByRole("button", { name: /^All 3$/ }));
  expect(cards()).toHaveLength(3);
});

test("a card is one link to its session, and the summary tiles and table are gone", async () => {
  routes([needsYou]);
  renderWithProviders("/sessions");
  const link = await screen.findByRole("link", { name: "mac-mini · beacon" });
  expect(link).toHaveAttribute("href", "/sessions/w");

  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Summary" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Needs you" })).not.toBeInTheDocument();
});

test("opens on All when nothing needs you", async () => {
  routes([working, idle]);
  renderWithProviders("/sessions");
  expect(await chip(/^All 2$/)).toHaveAttribute("aria-pressed", "true");
  expect(cards()).toHaveLength(2);
});

test("acking the last alert stays on the filter and offers the full list", async () => {
  let acked = false;
  routes([needsYou], {
    "GET /api/sessions": () => json(200, [acked ? { ...needsYou, alerting: false } : needsYou]),
    "POST /api/sessions/w/ack": () => {
      acked = true;
      return json(200, { ...needsYou, alerting: false });
    },
  });
  renderWithProviders("/sessions");
  await userEvent.click(await screen.findByRole("button", { name: "Ack mac-mini · beacon" }));

  expect(await screen.findByText(/Nothing needs you/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Show all sessions" }));
  expect(cards()).toHaveLength(1);
});

test("with no sessions at all it says how to start", async () => {
  routes([]);
  renderWithProviders("/sessions");
  expect(await screen.findByText(/No sessions yet/)).toBeInTheDocument();
});

test("a card copies its session's ID", async () => {
  const user = userEvent.setup();
  routes([working]);
  renderWithProviders("/sessions");

  await user.click(await screen.findByRole("button", { name: "Copy ID of studio \u00b7 mopla" }));
  expect(await navigator.clipboard.readText()).toBe("k");
});
