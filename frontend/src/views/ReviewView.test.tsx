import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, vi } from "vitest";
import type { CodeReview, ReviewComment, ReviewPage, ReviewRun } from "../api/client";
import { FakeEventSource, json, renderWithProviders, routeFetch, task } from "../test/fakes";

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});
afterEach(() => vi.unstubAllGlobals());

const PATCH = "@@ -1,3 +1,4 @@\n line one\n-old two\n+new two\n+new three\n line four";

function comment(overrides: Partial<ReviewComment> = {}): ReviewComment {
  return {
    comment_id: "c1",
    pr_number: 7,
    commit_sha: "abcdef1234567",
    path: "src/app.py",
    line: 2,
    side: "RIGHT",
    body: "Why not a constant?",
    evidence: null,
    author_kind: "human",
    run_id: null,
    state: "draft",
    review_id: null,
    created_at: "2026-11-21T12:00:00Z",
    updated_at: "2026-11-21T12:00:00Z",
    submitted_at: null,
    outdated: false,
    ...overrides,
  };
}

function page(overrides: Partial<ReviewPage> = {}): ReviewPage {
  return {
    task_id: "t1",
    repo: "github.com/example/demo",
    base_branch: "main",
    work_branch: "beacon/t1",
    pr: { number: 7, url: "https://github.com/example/demo/pull/7", state: "open", head_sha: "abcdef1234567" },
    files: [
      {
        path: "src/app.py",
        previous_path: null,
        status: "modified",
        additions: 2,
        deletions: 1,
        patch: PATCH,
        // Line 1 and old line 3 are unchanged: GitHub would refuse them here.
        commentable: { LEFT: [2], RIGHT: [2, 3] },
      },
      {
        path: "logo.png",
        previous_path: null,
        status: "added",
        additions: 0,
        deletions: 0,
        patch: null,
        commentable: { LEFT: [], RIGHT: [] },
      },
    ],
    files_cut: false,
    comments: [],
    reviews: [],
    runs: [],
    consult_session_id: "s9",
    ...overrides,
  };
}

function reviewRecord(overrides: Partial<CodeReview> = {}): CodeReview {
  return {
    review_id: "r1",
    pr_number: 7,
    commit_sha: "abcdef1234567",
    event: "COMMENT",
    body: null,
    state: "submitted",
    github_review_id: 1,
    github_url: "https://github.com/example/demo/pull/7#pullrequestreview-1",
    error: null,
    created_at: "2026-11-21T12:00:00Z",
    submitted_at: "2026-11-21T12:00:00Z",
    ...overrides,
  };
}

function bodyOf(fetchMock: ReturnType<typeof routeFetch>, method: string, url: string): unknown {
  const call = fetchMock.mock.calls.find(([u, init]) => u === url && init?.method === method);
  return call && JSON.parse(String(call[1]?.body));
}

function open(routes: Record<string, () => Response> = {}, current: ReviewPage = page()) {
  const fetchMock = routeFetch({
    "GET /api/tasks/t1": () => json(200, task({ title: "Fix the flaky test" })),
    "GET /api/tasks/t1/review": () => json(200, current),
    ...routes,
  });
  renderWithProviders("/tasks/t1/review");
  return fetchMock;
}

test("shows the header, the files and the selected file's diff as text", async () => {
  open();
  expect(await screen.findByRole("link", { name: /Fix the flaky test/ })).toHaveAttribute(
    "href",
    "/tasks/t1",
  );
  const pr = screen.getByRole("link", { name: "PR #7" });
  expect(pr).toHaveAttribute("href", "https://github.com/example/demo/pull/7");
  expect(pr).toHaveAttribute("target", "_blank");
  expect(pr).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByText("abcdef1")).toBeInTheDocument();

  const files = within(screen.getByRole("navigation", { name: "Changed files" }));
  expect(files.getByText("+2")).toBeInTheDocument();
  expect(files.getByText("−1")).toBeInTheDocument();
  expect(screen.getByText("new two")).toBeInTheDocument();
  expect(screen.getByText("old two")).toBeInTheDocument();
});

test("a file without a patch says to open GitHub", async () => {
  open();
  await userEvent.click(await screen.findByRole("button", { name: /logo\.png/ }));
  expect(screen.getByText(/diff too large or binary/i)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "open on GitHub" })).toHaveAttribute(
    "href",
    "https://github.com/example/demo/pull/7/files",
  );
});

test("only commentable lines get a comment button; saving posts the draft", async () => {
  const fetchMock = open({
    "POST /api/tasks/t1/review/comments": () => json(201, comment({ body: "Rename this" })),
  });
  await screen.findByText("new two");
  expect(screen.queryByRole("button", { name: "Comment on line 1" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Comment on old line 3" })).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Comment on line 2" }));
  const form = screen.getByRole("form", { name: "Draft comment on line 2" });
  await userEvent.type(within(form).getByLabelText("Your comment"), "Rename this");
  await userEvent.click(within(form).getByRole("button", { name: "Save draft" }));

  await waitFor(() =>
    expect(bodyOf(fetchMock, "POST", "/api/tasks/t1/review/comments")).toEqual({
      path: "src/app.py",
      line: 2,
      side: "RIGHT",
      body: "Rename this",
    }),
  );
  // The page is read again after the write.
  await waitFor(() =>
    expect(fetchMock.mock.calls.filter(([u]) => u === "/api/tasks/t1/review").length).toBeGreaterThan(1),
  );
});

test("a removed line is commented on the LEFT side", async () => {
  const fetchMock = open({
    "POST /api/tasks/t1/review/comments": () => json(201, comment({ side: "LEFT" })),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Comment on old line 2" }));
  await userEvent.type(screen.getByLabelText("Your comment"), "Why remove it?");
  await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() =>
    expect(bodyOf(fetchMock, "POST", "/api/tasks/t1/review/comments")).toMatchObject({
      line: 2,
      side: "LEFT",
    }),
  );
});

test("drafts sit under their line, counted per file; model drafts show their quote, outdated ones wait aside", async () => {
  open(
    {},
    page({
      comments: [
        comment({ comment_id: "c1", body: "Human note" }),
        comment({
          comment_id: "c2",
          line: 3,
          body: "Model note",
          author_kind: "reviewer_model",
          run_id: "run1",
          evidence: "new three",
        }),
        comment({ comment_id: "c3", line: 3, body: "Stale note", outdated: true }),
        comment({ comment_id: "c4", line: 3, body: "Sent note", state: "submitted", review_id: "r1" }),
      ],
    }),
  );
  const diff = within(await screen.findByRole("region", { name: "Changes in src/app.py" }));
  expect(diff.getByText("Human note")).toBeInTheDocument();
  expect(diff.getByText("Model note")).toBeInTheDocument();
  expect(diff.getByText("Sent note")).toBeInTheDocument();
  // The model's quote, and who wrote what, in words.
  expect(diff.getByText("Quoted code:").closest("p")).toHaveTextContent("Quoted code: new three");
  expect(diff.getAllByText("review model")).toHaveLength(1);
  // On an older commit: not under today's line, listed apart.
  expect(diff.queryByText("Stale note")).not.toBeInTheDocument();
  const files = within(screen.getByRole("navigation", { name: "Changed files" }));
  expect(files.getByText("1 model")).toBeInTheDocument();
  expect(files.getByText("1 yours")).toBeInTheDocument();

  const form = within(screen.getByRole("form", { name: "Submit review" }));
  expect(form.getByText(/go with it \(1 model, 1 yours\) · 1 outdated stays behind/)).toBeInTheDocument();
  await userEvent.click(form.getByText("Outdated drafts (1)"));
  expect(form.getByText("Stale note")).toBeVisible();
  expect(form.getByText(/outdated: on an older commit/)).toBeInTheDocument();
});

test("a draft can be edited and discarded", async () => {
  const fetchMock = open(
    {
      "PATCH /api/tasks/t1/review/comments/c1": () => json(200, comment({ body: "Better" })),
      "DELETE /api/tasks/t1/review/comments/c1": () => json(204, null),
    },
    page({ comments: [comment()] }),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Edit draft on src/app.py, line 2" }));
  const box = screen.getByLabelText(/Edit comment on/);
  await userEvent.clear(box);
  await userEvent.type(box, "Better");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodyOf(fetchMock, "PATCH", "/api/tasks/t1/review/comments/c1")).toEqual({ body: "Better" }),
  );

  await userEvent.click(await screen.findByRole("button", { name: "Discard draft on src/app.py, line 2" }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([u, i]) => u === "/api/tasks/t1/review/comments/c1" && i?.method === "DELETE",
      ),
    ).toBe(true),
  );
});

test("submit posts the event and body; an empty COMMENT cannot be sent", async () => {
  const fetchMock = open({
    "POST /api/tasks/t1/review/submit": () => json(200, reviewRecord({ event: "REQUEST_CHANGES" })),
  });
  const submit = await screen.findByRole("button", { name: "Submit review" });
  expect(submit).toBeDisabled();

  await userEvent.click(screen.getByRole("radio", { name: "Request changes" }));
  await userEvent.type(screen.getByLabelText("Review body"), "Please fix");
  expect(submit).toBeEnabled();
  await userEvent.click(submit);
  await waitFor(() =>
    expect(bodyOf(fetchMock, "POST", "/api/tasks/t1/review/submit")).toEqual({
      event: "REQUEST_CHANGES",
      body: "Please fix",
    }),
  );
});

test("an approval may be empty", async () => {
  open();
  await userEvent.click(await screen.findByRole("radio", { name: "Approve" }));
  expect(screen.getByRole("button", { name: "Submit review" })).toBeEnabled();
});

test("drafts alone are enough for a COMMENT review", async () => {
  open({}, page({ comments: [comment()] }));
  expect(await screen.findByRole("button", { name: "Submit review" })).toBeEnabled();
});

test("submit is disabled while a review is pending, and past reviews link to GitHub", async () => {
  open(
    {},
    page({
      comments: [comment()],
      reviews: [
        reviewRecord({ review_id: "r2", state: "pending", github_url: null, github_review_id: null }),
        reviewRecord(),
      ],
    }),
  );
  expect(await screen.findByRole("button", { name: "Submit review" })).toBeDisabled();
  expect(screen.getByText(/being submitted/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "open on GitHub" })).toHaveAttribute(
    "href",
    "https://github.com/example/demo/pull/7#pullrequestreview-1",
  );
});

test("a failed submit shows the reason and keeps the form", async () => {
  open(
    { "POST /api/tasks/t1/review/submit": () => json(502, { detail: "GitHub refused the review" }) },
    page({ comments: [comment()] }),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Submit review" }));
  expect(await screen.findByText("GitHub refused the review")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Submit review" })).toBeEnabled();
});

test("no pull request yet is shown as a message", async () => {
  open({ "GET /api/tasks/t1/review": () => json(409, { detail: "no pull request yet" }) });
  expect(await screen.findByRole("alert")).toHaveTextContent("no pull request yet");
  expect(screen.getByRole("link", { name: /Fix the flaky test/ })).toBeInTheDocument();
});

test("a GitHub failure is shown, not thrown", async () => {
  open({ "GET /api/tasks/t1/review": () => json(502, { detail: "GitHub is unreachable" }) });
  expect(await screen.findByRole("alert")).toHaveTextContent("GitHub is unreachable");
});

test("asking the agent posts the question and links the session", async () => {
  const fetchMock = open({
    "POST /api/tasks/t1/review/consult": () => json(201, { session_id: "s9", message_id: "m1" }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Ask the agent about line 3" }));
  const dialog = screen.getByRole("dialog", { name: "Ask the agent about line 3" });
  await userEvent.type(within(dialog).getByLabelText("Question"), "Why two lines?");
  await userEvent.click(within(dialog).getByRole("button", { name: "Send question" }));

  expect(await within(dialog).findByRole("link", { name: "s9" })).toHaveAttribute("href", "/sessions/s9");
  expect(bodyOf(fetchMock, "POST", "/api/tasks/t1/review/consult")).toEqual({
    path: "src/app.py",
    line: 3,
    question: "Why two lines?",
  });
});

test("asking about a whole file sends no line", async () => {
  const fetchMock = open({
    "POST /api/tasks/t1/review/consult": () => json(201, { session_id: "s9", message_id: "m1" }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Ask the agent about this file" }));
  await userEvent.type(screen.getByLabelText("Question"), "Is this file needed?");
  await userEvent.click(screen.getByRole("button", { name: "Send question" }));
  await waitFor(() =>
    expect(bodyOf(fetchMock, "POST", "/api/tasks/t1/review/consult")).toEqual({
      path: "src/app.py",
      line: null,
      question: "Is this file needed?",
    }),
  );
});

function run(overrides: Partial<ReviewRun> = {}): ReviewRun {
  return {
    run_id: "run1",
    pr_number: 7,
    commit_sha: "abcdef1234567",
    model: "deepseek",
    status: "done",
    summary: "<b>Looks fine</b>",
    error: null,
    comment_count: 2,
    created_at: "2026-11-21T12:00:00Z",
    started_at: null,
    finished_at: null,
    units_total: 3,
    units_done: 3,
    unverified_count: 0,
    repeat_count: 0,
    ...overrides,
  };
}

test("the latest run shows its summary as text; the button is disabled when the model is off", async () => {
  open(
    { "POST /api/tasks/t1/review/model-run": () => json(409, { detail: "the review model is not configured" }) },
    page({ runs: [run()] }),
  );
  expect(await screen.findByText("<b>Looks fine</b>")).toBeInTheDocument();
  expect(screen.getByText("deepseek")).toBeInTheDocument();

  const button = screen.getByRole("button", { name: "Run model review" });
  await userEvent.click(button);
  expect(await screen.findByText(/the review model is not configured/)).toBeInTheDocument();
  expect(button).toBeDisabled();
});

test("a finished run counts what it drafted and left out; its reasons unfold; earlier runs fold away", async () => {
  open(
    {},
    page({
      runs: [
        run({
          summary: "Do not merge yet.\n\nThe commit is gone.\n\nNot reviewed: logo.png.",
          comment_count: 5,
          repeat_count: 1,
          unverified_count: 2,
          finished_at: "2026-11-21T12:09:00Z",
        }),
        run({ run_id: "run0", status: "failed", error: "the review model did not answer" }),
      ],
    }),
  );
  const model = within(await screen.findByRole("region", { name: "Model review" }));
  const stat = (label: string) => model.getByText(label).closest("div");
  expect(stat("drafted")).toHaveTextContent("5");
  expect(stat("repeats dropped")).toHaveTextContent("1");
  expect(stat("without proof")).toHaveTextContent("2");
  expect(model.getByText(/took 9 min/)).toBeInTheDocument();
  expect(model.getByText("Do not merge yet.")).toBeVisible();
  expect(model.getByText("The commit is gone.")).not.toBeVisible();
  await userEvent.click(model.getByText("Whole summary"));
  expect(model.getByText("The commit is gone.")).toBeVisible();
  expect(model.getByText("Not reviewed: logo.png.")).toBeVisible();

  await userEvent.click(model.getByText("Earlier runs (1)"));
  expect(model.getByText("the review model did not answer")).toBeVisible();
});

test("a running model review shows which file it reads", async () => {
  const running = run({
    run_id: "run2",
    model: "review",
    status: "running",
    summary: null,
    comment_count: 1,
    started_at: "2026-11-21T12:00:00Z",
    units_total: 4,
    units_done: 1,
  });
  open({}, page({ runs: [running] }));
  expect(await screen.findByText(/Reading file 2 of 3/)).toBeInTheDocument();
  expect(screen.getByText(/1 of 4 steps done/)).toBeInTheDocument();
  // One review at a time: the button waits for this one.
  expect(screen.getByRole("button", { name: "Run model review" })).toBeDisabled();
});

test("the last step of a running review is the summary of the whole pull request", async () => {
  const running = run({
    run_id: "run3",
    model: "review",
    status: "running",
    summary: null,
    comment_count: 4,
    started_at: "2026-11-21T12:00:00Z",
    units_total: 4,
    units_done: 3,
  });
  open({}, page({ runs: [running] }));
  expect(await screen.findByText(/Writing the summary of the whole pull request/)).toBeInTheDocument();
});
