import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import {
  FakeEventSource,
  json,
  project,
  renderWithProviders,
  routeFetch } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const unassigned = {
  git_remote: "github.com/example/demo",
  event_count: 2,
  last_seen_at: "2026-11-21T12:00:00Z",
  example_cwd: "/home/dev/demo",
};

test("lists live projects before archived ones, linked to their detail", async () => {
  routeFetch({
    "GET /api/projects": () =>
      json(200, [
        project({
          slug: "live",
          name: "Live",
          repos: ["a", "b"],
          session_count: 3,
        }),
        project({
          project_id: "p2",
          slug: "old",
          name: "Old",
          archived_at: "2026-11-22T00:00:00Z",
        }),
      ]),
    "GET /api/repos/unassigned": () => json(200, []),
  });
  renderWithProviders("/projects");
  const link = await screen.findByRole("link", { name: "live" });
  expect(link).toHaveAttribute("href", "/projects/live");
  expect(screen.getByText("archived")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "old" }).closest("tr")).toHaveClass("stale");
});

test("creates a project and shows a 409 next to the form", async () => {
  let created = false;
  const fetchMock = routeFetch({
    "GET /api/projects": () => json(200, created ? [project({ slug: "new" })] : []),
    "GET /api/repos/unassigned": () => json(200, []),
    "POST /api/projects": (init) => {
      const body = JSON.parse(String(init?.body)) as { slug: string };
      if (body.slug === "taken") return json(409, { detail: "project 'taken' already exists" });
      created = true;
      return json(201, project({ slug: body.slug }));
    },
  });
  renderWithProviders("/projects");
  await userEvent.type(await screen.findByLabelText("Slug"), "taken");
  await userEvent.type(screen.getByLabelText("Name"), "Taken");
  await userEvent.click(screen.getByRole("button", { name: "New project" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("already exists");

  await userEvent.clear(screen.getByLabelText("Slug"));
  await userEvent.type(screen.getByLabelText("Slug"), "new");
  await userEvent.click(screen.getByRole("button", { name: "New project" }));
  expect(await screen.findByRole("link", { name: "new" })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  // kb_path was left empty, so it is not sent.
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects",
    expect.objectContaining({
      body: JSON.stringify({ slug: "new", name: "Taken" }),
    }),
  );
});

test("assigning an unassigned repo refetches projects, repos and sessions", async () => {
  let assigned = false;
  const fetchMock = routeFetch({
    "GET /api/projects": () =>
      json(200, [
        project({
          repos: assigned ? ["github.com/example/demo"] : [],
          session_count: assigned ? 2 : 0,
        }),
      ]),
    "GET /api/repos/unassigned": () => json(200, assigned ? [] : [unassigned]),
    "GET /api/sessions": () => json(200, []),
    "POST /api/projects/demo/repos": () => {
      assigned = true;
      return json(200, project({ repos: ["github.com/example/demo"] }));
    },
  });
  renderWithProviders("/projects");
  const row = (await screen.findByText("github.com/example/demo")).closest("tr")!;
  expect(within(row).getByRole("button", { name: "Add" })).toBeDisabled();
  await userEvent.selectOptions(within(row).getByRole("combobox"), "demo");
  await userEvent.click(within(row).getByRole("button", { name: "Add" }));

  expect(await screen.findByText(/Every repository seen so far/)).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/projects/demo/repos",
    expect.objectContaining({
      body: JSON.stringify({ remote_url: "github.com/example/demo" }),
    }),
  );
  expect(screen.getByRole("link", { name: "demo" }).closest("tr")).toHaveTextContent("1");
});

test("an empty list tells you to create the first project", async () => {
  routeFetch({
    "GET /api/projects": () => json(200, []),
    "GET /api/repos/unassigned": () => json(200, []),
  });
  renderWithProviders("/projects");
  expect(await screen.findByText(/No projects yet/)).toBeInTheDocument();
});

test("the list says it is loading while the projects load", () => {
  routeFetch({
    "GET /api/projects": () => new Promise<Response>(() => undefined),
    "GET /api/repos/unassigned": () => json(200, []),
  });
  renderWithProviders("/projects");
  expect(screen.getAllByText("Loading…").length).toBeGreaterThan(0);
  expect(screen.queryByText(/No projects yet/)).toBeNull();
});

test("a failed load shows the error and no empty sentence", async () => {
  routeFetch({
    "GET /api/projects": () => json(500, { detail: "database is down" }),
    "GET /api/repos/unassigned": () => json(200, []),
  });
  renderWithProviders("/projects");
  expect(await screen.findByRole("alert")).toHaveTextContent("database is down");
  expect(screen.queryByText(/No projects yet/)).toBeNull();
});

test("a project shows its KB path, or says it has none", async () => {
  routeFetch({
    "GET /api/projects": () =>
      json(200, [
        project({ slug: "with-kb", kb_path: "notes/with-kb" }),
        project({ project_id: "p2", slug: "bare" }),
      ]),
    "GET /api/repos/unassigned": () => json(200, []),
  });
  renderWithProviders("/projects");
  const withKb = (await screen.findByRole("link", { name: "with-kb" })).closest("tr")!;
  expect(within(withKb).getByText("KB: notes/with-kb")).toBeInTheDocument();
  const bare = screen.getByRole("link", { name: "bare" }).closest("tr")!;
  expect(within(bare).getByText("none")).toBeInTheDocument();
});

test("an unassigned repo shows how many events were seen, not sessions", async () => {
  routeFetch({
    "GET /api/projects": () => json(200, [project()]),
    "GET /api/repos/unassigned": () => json(200, [{ ...unassigned, event_count: 7 }]),
  });
  renderWithProviders("/projects");
  const row = (await screen.findByText("github.com/example/demo")).closest("tr")!;
  expect(within(row).getByText("7")).toHaveAttribute("data-label", "Events");
  expect(screen.getByRole("columnheader", { name: "Events" })).toBeInTheDocument();
});

test("a failed assignment is shown on its row", async () => {
  routeFetch({
    "GET /api/projects": () => json(200, [project()]),
    "GET /api/repos/unassigned": () => json(200, [unassigned]),
    "POST /api/projects/demo/repos": () => json(409, { detail: "already in another project" }),
  });
  renderWithProviders("/projects");
  const row = (await screen.findByText("github.com/example/demo")).closest("tr")!;
  await userEvent.selectOptions(within(row).getByRole("combobox"), "demo");
  await userEvent.click(within(row).getByRole("button", { name: "Add" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent("already in another project");
});
