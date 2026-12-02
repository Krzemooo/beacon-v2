import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, vi } from "vitest";
import type { ReviewItem } from "../../api/ledger";
import { FakeEventSource, json, ledgerEntry, routeFetch } from "../../test/fakes";
import { ReviewQueue } from "./ReviewQueue";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const proposal = ledgerEntry({
  id: "01JBBBBBBBBBBBBBBBBBBBBBBB",
  seq: 9,
  project: "billing-api",
  type: "decision",
  subject: "invoices/rounding",
  status: "proposed",
  summary: "Round tax once per invoice, not per line",
  body: [{ kind: "text", text: "Summing exact line tax and rounding once removes the drift." }],
  confidence: "medium",
});
const replaced = ledgerEntry({
  id: "01JCCCCCCCCCCCCCCCCCCCCCCC",
  seq: 10,
  project: "billing-api",
  type: "decision",
  subject: "invoices/rounding",
  status: "accepted",
  summary: "Round tax per line (keep the current behaviour)",
});
const billing: ReviewItem = {
  project: "billing-api",
  subject: "invoices/rounding",
  proposal,
  accepted: replaced,
};
const infra: ReviewItem = {
  project: "infra",
  subject: "deploy/canary",
  proposal: ledgerEntry({
    id: "01JDDDDDDDDDDDDDDDDDDDDDDD",
    seq: 3,
    project: "infra",
    type: "convention",
    subject: "deploy/canary",
    summary: "Roll out new runner images to one runner first",
    confidence: null,
    provenance: { ...ledgerEntry().provenance, machine: "build-box", agent: "claude-code" },
  }),
  accepted: null,
};

/** The queue on its own, in the router and query cache it needs. */
function renderQueue(slug?: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <ReviewQueue slug={slug} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

test("the queue is loading until the review list arrives", async () => {
  routeFetch({ "GET /api/ledger/review": () => new Promise<Response>(() => {}) });
  renderQueue();
  expect(await screen.findByText("Loading the review queue…")).toBeInTheDocument();
});

test("a failed review list is shown as an alert, not as an empty queue", async () => {
  routeFetch({ "GET /api/ledger/review": () => json(500, { detail: "the ledger is down" }) });
  renderQueue();
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.queryByText("Nothing waits for review.")).toBeNull();
});

test("an empty queue says so and what fills it", async () => {
  routeFetch({ "GET /api/ledger/review": () => json(200, []) });
  renderQueue();
  expect(await screen.findByText("Nothing waits for review.")).toBeInTheDocument();
  expect(screen.getByText("Proposed decisions and conventions appear here.")).toBeInTheDocument();
});

test("each proposal is a card with its project, kind, id, key, title and supersession", async () => {
  routeFetch({ "GET /api/ledger/review": () => json(200, [billing, infra]) });
  renderQueue();

  const card = (await screen.findByText("Round tax once per invoice, not per line")).closest("li")!;
  const head = screen.getByRole("heading", { name: "Review queue" }).parentElement!;
  expect(within(head).getByText("2")).toBeInTheDocument();
  expect(within(card).getByRole("link", { name: "billing-api" })).toHaveAttribute(
    "href",
    "/projects/billing-api?tab=ledger",
  );
  expect(within(card).getByText("decision")).toBeInTheDocument();
  expect(within(card).getByText("#9")).toBeInTheDocument();
  expect(within(card).getByText("invoices/rounding")).toBeInTheDocument();
  expect(card.querySelector(".card-meta")).toHaveTextContent(/^claude-code on mac-mini · \d+ \w+ ago · confidence medium$/);
  expect(
    within(card).getByText("Summing exact line tax and rounding once removes the drift."),
  ).toBeInTheDocument();
  expect(within(card).getByText("Replaces")).toBeInTheDocument();
  expect(within(card).getByText("#10")).toBeInTheDocument();
  expect(
    within(card).getByText("Round tax per line (keep the current behaviour)"),
  ).toBeInTheDocument();

  // No confidence on the proposal: the meta line has no confidence part, and no supersession block.
  const other = screen.getByText("Roll out new runner images to one runner first").closest("li")!;
  expect(within(other).getByText("convention")).toBeInTheDocument();
  expect(within(other).queryByText("Replaces")).toBeNull();
  expect(other.querySelector(".card-meta")?.textContent).not.toMatch(/confidence/);
});

test("the aside explains what accepting does", async () => {
  routeFetch({ "GET /api/ledger/review": () => json(200, [billing]) });
  renderQueue();
  const aside = (await screen.findByRole("heading", { name: "When you accept" })).closest("aside")!;
  expect(within(aside).getByText(/nothing is edited/)).toBeInTheDocument();
  expect(within(aside).getByText(/next free ADR page/)).toBeInTheDocument();
  expect(within(aside).getByText(/never overwritten/)).toBeInTheDocument();
  expect(screen.getByText("Agents propose · only you decide")).toBeInTheDocument();
});

test("a project's review tab shows only that project's proposals, without the project chip", async () => {
  routeFetch({ "GET /api/ledger/review": () => json(200, [billing, infra]) });
  renderQueue("infra");
  expect(await screen.findByText("Roll out new runner images to one runner first")).toBeInTheDocument();
  expect(screen.queryByText("Round tax once per invoice, not per line")).toBeNull();
  expect(screen.queryByRole("link", { name: "infra" })).toBeNull();
});

test("accepting sends the trimmed reason and the list is re-read", async () => {
  let queue = [billing];
  const fetchMock = routeFetch({
    "GET /api/ledger/review": () => json(200, queue),
    "POST /api/projects/billing-api/ledger/entries/01JBBBBBBBBBBBBBBBBBBBBBBB/accept": () => {
      queue = [];
      return json(200, { ...proposal, status: "accepted" });
    },
  });
  renderQueue();
  await userEvent.type(await screen.findByLabelText("Reason for invoices/rounding"), "  matches the spec  ");
  await userEvent.click(screen.getByRole("button", { name: "Accept" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/billing-api/ledger/entries/01JBBBBBBBBBBBBBBBBBBBBBBB/accept",
    expect.objectContaining({ body: JSON.stringify({ reason: "matches the spec" }) }),
  );
  expect(await screen.findByText("Nothing waits for review.")).toBeInTheDocument();
});

test("a failed decision shows its error next to the card and the buttons stay usable", async () => {
  routeFetch({
    "GET /api/ledger/review": () => json(200, [billing]),
    "POST /api/projects/billing-api/ledger/entries/01JBBBBBBBBBBBBBBBBBBBBBBB/reject": () =>
      json(409, { detail: "the proposal was already decided" }),
  });
  renderQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Reject" }));
  const card = screen.getByText("Round tax once per invoice, not per line").closest("li")!;
  expect(await within(card).findByRole("alert")).toHaveTextContent("already decided");
  expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
});

test("both decision buttons are disabled while a decision is pending", async () => {
  routeFetch({
    "GET /api/ledger/review": () => json(200, [billing]),
    "POST /api/projects/billing-api/ledger/entries/01JBBBBBBBBBBBBBBBBBBBBBBB/accept": () =>
      new Promise<Response>(() => {}),
  });
  renderQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Accept" }));
  expect(await screen.findByRole("button", { name: "Accept" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
});

test("the ADR preview opens and closes", async () => {
  routeFetch({
    "GET /api/ledger/review": () => json(200, [billing]),
    "GET /api/projects/billing-api/decisions/9/adr-preview": () =>
      json(200, {
        path: "projects/billing-api/30-Decisions/ADR-005-rounding",
        number: 5,
        template_path: null,
        markdown: "# ADR-005: Round tax once per invoice\n",
      }),
  });
  renderQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Preview ADR page" }));
  expect(await screen.findByText(/# ADR-005/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Hide ADR page" }));
  expect(screen.queryByText(/# ADR-005/)).toBeNull();
});
