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

test("an unknown slug says so", async () => {
  routeFetch({
    "GET /api/projects/nope": () => json(404, { detail: "no project 'nope'" }),
  });
  renderWithProviders("/projects/nope");
  expect(await screen.findByText(/No project/)).toBeInTheDocument();
});

test("shows the project's recent sessions, from the filtered list", async () => {
  const fetchMock = routeFetch({
    "GET /api/projects/demo": () => json(200, project({ repos: ["github.com/example/demo"] })),
    "GET /api/sessions?project=demo": () =>
      json(200, [session({ last_message: "in the project" })]),
  });
  renderWithProviders("/projects/demo");
  expect(await screen.findByText("in the project")).toBeInTheDocument();
  expect(screen.getByText("github.com/example/demo")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith("/api/sessions?project=demo", expect.anything());
});

test("edits the name, and Clear KB path saves null at once", async () => {
  let current = project({ kb_path: "notes/demo" });
  const fetchMock = routeFetch({
    "GET /api/projects/demo": () => json(200, current),
    "GET /api/sessions?project=demo": () => json(200, []),
    "PATCH /api/projects/demo": (init) => {
      const body = JSON.parse(String(init?.body)) as { name?: string; kb_path?: string | null };
      current = { ...current, ...body };
      return json(200, current);
    },
  });
  renderWithProviders("/projects/demo");
  const kb = await screen.findByLabelText("KB path");
  expect(kb).toHaveValue("notes/demo");

  // No Save needed: the button's label says it clears the path.
  await userEvent.click(screen.getByRole("button", { name: "Clear KB path" }));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo",
    expect.objectContaining({ method: "PATCH", body: JSON.stringify({ kb_path: null }) }),
  );
  await vi.waitFor(() => expect(screen.getByLabelText("KB path")).toHaveValue(""));
  expect(screen.getByRole("button", { name: "Clear KB path" })).toBeDisabled();

  await userEvent.type(screen.getByLabelText("Name"), " 2");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByDisplayValue("Demo 2")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo",
    expect.objectContaining({
      method: "PATCH",
      body: JSON.stringify({ name: "Demo 2", kb_path: null, review_guidelines: null }),
    }),
  );
});

test("archives a project, then offers to unarchive it", async () => {
  let current = project();
  routeFetch({
    "GET /api/projects/demo": () => json(200, current),
    "GET /api/sessions?project=demo": () => json(200, []),
    "POST /api/projects/demo/archive": () => {
      current = { ...current, archived_at: "2026-11-22T00:00:00Z" };
      return json(200, current);
    },
  });
  renderWithProviders("/projects/demo");
  await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
  expect(await screen.findByRole("button", { name: "Unarchive" })).toBeInTheDocument();
});

test("adds and removes a repository", async () => {
  let current = project({ repos: ["github.com/example/one"] });
  const fetchMock = routeFetch({
    "GET /api/projects/demo": () => json(200, current),
    "GET /api/sessions?project=demo": () => json(200, []),
    "POST /api/projects/demo/repos": () => {
      current = {
        ...current,
        repos: [...current.repos, "github.com/example/two"],
      };
      return json(200, current);
    },
    "DELETE /api/projects/demo/repos?remote=github.com%2Fexample%2Fone": () => {
      current = { ...current, repos: ["github.com/example/two"] };
      return json(200, current);
    },
  });
  renderWithProviders("/projects/demo");
  await userEvent.type(await screen.findByLabelText("Repository remote"), "github.com/example/two");
  await userEvent.click(screen.getByRole("button", { name: "Add repository" }));
  expect(await screen.findByText("github.com/example/two")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Remove github.com/example/one" }));
  await act(async () => {});
  expect(screen.queryByText("github.com/example/one")).not.toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo/repos?remote=github.com%2Fexample%2Fone",
    expect.objectContaining({ method: "DELETE" }),
  );
});

test("delete needs the slug typed, then returns to the list", async () => {
  const fetchMock = routeFetch({
    "GET /api/projects/demo": () => json(200, project()),
    "GET /api/projects": () => json(200, []),
    "GET /api/repos/unassigned": () => json(200, []),
    "GET /api/sessions?project=demo": () => json(200, []),
    "DELETE /api/projects/demo?confirm=demo": () => json(204, null),
  });
  const { router } = renderWithProviders("/projects/demo");
  const button = await screen.findByRole("button", { name: "Delete project" });
  expect(button).toBeDisabled();
  await userEvent.type(screen.getByLabelText(/to delete the project for good/), "dem");
  expect(button).toBeDisabled();
  await userEvent.type(screen.getByLabelText(/to delete the project for good/), "o");
  expect(button).toBeEnabled();
  await userEvent.click(button);

  expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
  expect(router.state.location.pathname).toBe("/projects");
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo?confirm=demo",
    expect.objectContaining({ method: "DELETE" }),
  );
});

test("a failed load shows the error", async () => {
  routeFetch({ "GET /api/projects/demo": () => json(500, { detail: "database is down" }) });
  renderWithProviders("/projects/demo");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
});

test("the project says it is loading", () => {
  routeFetch({ "GET /api/projects/demo": () => new Promise<Response>(() => undefined) });
  renderWithProviders("/projects/demo");
  expect(screen.getByText("Loading…")).toBeInTheDocument();
});

test("an empty project says what to do in its repositories and sessions", async () => {
  routeFetch({
    "GET /api/projects/demo": () => json(200, project()),
    "GET /api/sessions?project=demo": () => json(200, []),
  });
  renderWithProviders("/projects/demo");
  expect(await screen.findByText(/No repositories yet/)).toBeInTheDocument();
  expect(screen.getByText(/No sessions in this project yet/)).toBeInTheDocument();
});

test("the tabs mark the open one, and a tab opens in the URL", async () => {
  routeFetch({
    "GET /api/projects/demo": () => json(200, project()),
    "GET /api/sessions?project=demo": () => json(200, []),
    "GET /api/projects/demo/ledger/digest?audience=cloud&budget_chars=6000": () =>
      new Response("digest text"),
  });
  const { router } = renderWithProviders("/projects/demo");
  const nav = await screen.findByRole("navigation", { name: "Project sections" });
  expect(within(nav).getByRole("button", { name: "Overview" })).toHaveAttribute(
    "aria-current",
    "page",
  );

  await userEvent.click(within(nav).getByRole("button", { name: "Digest" }));
  expect(router.state.location.search).toBe("?tab=digest");
  expect(within(nav).getByRole("button", { name: "Digest" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(within(nav).getByRole("button", { name: "Overview" })).not.toHaveAttribute("aria-current");
  expect(await screen.findByRole("heading", { name: "Digest preview" })).toBeInTheDocument();
});

test("an archived project is marked as such", async () => {
  routeFetch({
    "GET /api/projects/demo": () => json(200, project({ archived_at: "2026-11-22T00:00:00Z" })),
    "GET /api/sessions?project=demo": () => json(200, []),
  });
  renderWithProviders("/projects/demo");
  expect(await screen.findByText("archived")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Unarchive" })).toBeInTheDocument();
});

test("saves the review guidelines through the project update", async () => {
  let current = project({ review_guidelines: "Check the tests." });
  const fetchMock = routeFetch({
    "GET /api/projects/demo": () => json(200, current),
    "GET /api/sessions?project=demo": () => json(200, []),
    "PATCH /api/projects/demo": (init) => {
      current = { ...current, ...JSON.parse(String(init?.body)) };
      return json(200, current);
    },
  });
  renderWithProviders("/projects/demo");
  const box = await screen.findByLabelText("Review guidelines");
  expect(box).toHaveValue("Check the tests.");
  expect(box).toHaveAttribute("maxlength", "20000");

  await userEvent.clear(box);
  await userEvent.type(box, "Flag missing migrations.");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await vi.waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/projects/demo",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({
          name: "Demo",
          kb_path: null,
          review_guidelines: "Flag missing migrations.",
        }),
      }),
    ),
  );
});
