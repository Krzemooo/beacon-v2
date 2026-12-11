import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import {
  ApiError,
  api,
  type CodeReview,
  type ReviewComment,
  type ReviewEvent,
  type ReviewFile,
  type ReviewPage,
  type ReviewRun,
} from "../api/client";
import { DiffTable } from "../components/review/DiffTable";
import { DraftItem } from "../components/review/DraftItem";
import { PullRequestLink } from "../components/review/PullRequestLink";
import {
  currentDrafts,
  draftCounts,
  safeHttpUrl,
  splitPath,
  useRefreshReview,
  useReview,
  type DraftCount,
} from "../reviews";
import { ago, span } from "../sessions";
import { useTask } from "../tasks";

export function ReviewView() {
  const { taskId = "" } = useParams();
  const query = useReview(taskId);
  const title = useTask(taskId).data?.title ?? taskId;

  return (
    <section className="task-page code-review">
      <Link className="task-back" to={`/tasks/${encodeURIComponent(taskId)}`}>
        ← {title}
      </Link>
      {query.error && (
        // 409 (GitHub off, no pull request yet, no branch) and 502 (GitHub failed)
        // arrive with a reason written for the operator.
        <p role="alert">
          {query.error instanceof ApiError && query.error.status === 409
            ? query.error.message
            : `Could not load the review: ${query.error.message}`}
        </p>
      )}
      {query.isPending && <p className="empty">Loading the pull request…</p>}
      {query.data && <Review taskId={taskId} page={query.data} />}
    </section>
  );
}

/**
 * The workbench: the changed files on the left, the selected file's diff with
 * its comments in the middle, the model's review and the verdict on the right,
 * always in reach.
 */
function Review({ taskId, page }: { taskId: string; page: ReviewPage }) {
  const [selected, setSelected] = useState<string | null>(null);
  const file = page.files.find((f) => f.path === selected) ?? page.files[0];
  const counts = draftCounts(page.comments);
  const pr = page.pr;
  const added = page.files.reduce((sum, f) => sum + f.additions, 0);
  const removed = page.files.reduce((sum, f) => sum + f.deletions, 0);

  return (
    <>
      <div className="cr-head">
        <h2>Review</h2>
        <PullRequestLink number={pr.number} url={pr.url} state={pr.state} />
        <dl className="cr-facts">
          <dt className="visually-hidden">Repository</dt>
          <dd className="mono">{page.repo}</dd>
          <dt className="visually-hidden">Branch</dt>
          <dd className="mono">
            {page.base_branch} ← {page.work_branch}
          </dd>
          <dt>head</dt>
          <dd className="mono">{pr.head_sha.slice(0, 7)}</dd>
          <dt className="visually-hidden">Changes</dt>
          <dd>
            <span className="cr-plus">+{added}</span> <span className="cr-minus">−{removed}</span> in{" "}
            {page.files.length} {page.files.length === 1 ? "file" : "files"}
          </dd>
        </dl>
      </div>
      {page.files_cut && (
        <p className="hint">
          The pull request has more files than are listed here; open it on GitHub for the rest.
        </p>
      )}
      <div className="cr-bench">
        <nav className="card cr-files" aria-label="Changed files">
          <h3 className="kicker">Files</h3>
          {page.files.length === 0 ? (
            <p className="hint">This pull request changes no files.</p>
          ) : (
            <ul>
              {page.files.map((f) => (
                <li key={f.path}>
                  <FileButton
                    file={f}
                    count={counts.get(f.path)}
                    active={f.path === file?.path}
                    onSelect={() => setSelected(f.path)}
                  />
                </li>
              ))}
            </ul>
          )}
        </nav>
        {file ? (
          <FilePane taskId={taskId} file={file} page={page} />
        ) : (
          <p className="empty">Nothing to read: the pull request changes no files.</p>
        )}
        <aside className="cr-side" aria-label="Model review and verdict">
          <ModelReview taskId={taskId} runs={page.runs} />
          <Submit taskId={taskId} page={page} />
        </aside>
      </div>
    </>
  );
}

function FileButton({
  file,
  count,
  active,
  onSelect,
}: {
  file: ReviewFile;
  count: DraftCount | undefined;
  active: boolean;
  onSelect: () => void;
}) {
  const { dir, name } = splitPath(file.path);
  return (
    <button
      type="button"
      className={active ? "cr-file active" : "cr-file"}
      aria-current={active ? "true" : undefined}
      onClick={onSelect}
    >
      {dir && <span className="mono cr-dir">{dir}</span>}
      <span className="mono cr-name">{name}</span>
      <span className="cr-file-meta">
        {file.status !== "modified" && <span>{file.status}</span>}
        <span className="cr-plus">+{file.additions}</span>
        <span className="cr-minus">−{file.deletions}</span>
        {count && count.model > 0 && <span className="cr-count cr-count-model">{count.model} model</span>}
        {count && count.mine > 0 && <span className="cr-count">{count.mine} yours</span>}
      </span>
    </button>
  );
}

function FilePane({ taskId, file, page }: { taskId: string; file: ReviewFile; page: ReviewPage }) {
  const link = safeHttpUrl(page.pr.url);
  return (
    <section className="card cr-file-pane" aria-label={`Changes in ${file.path}`}>
      <div className="cr-pane-head">
        <h3 className="mono">
          {file.previous_path ? `${file.previous_path} → ` : ""}
          {file.path}
        </h3>
        <span className="chip">{file.status}</span>
        <span className="spacer" />
        {link && (
          <a className="btn-sm btn-ghost" href={`${link}/files`} target="_blank" rel="noopener noreferrer">
            GitHub ↗
          </a>
        )}
      </div>
      {file.patch === null ? (
        <p className="empty">
          Diff too large or binary —{" "}
          {link ? (
            <a href={`${link}/files`} target="_blank" rel="noopener noreferrer">
              open on GitHub
            </a>
          ) : (
            "open on GitHub"
          )}
        </p>
      ) : (
        <DiffTable taskId={taskId} file={file} comments={page.comments} />
      )}
    </section>
  );
}

/** The latest model review: where it is, what it found, and the way to run another. */
function ModelReview({ taskId, runs }: { taskId: string; runs: ReviewRun[] }) {
  const refresh = useRefreshReview(taskId);
  const start = useMutation({ mutationFn: () => api.runModelReview(taskId), onSuccess: refresh });
  // 409: the review model is not set up on this server. Say so instead of a button that cannot work.
  const unavailable = start.error instanceof ApiError && start.error.status === 409;
  const running = runs.some((r) => r.status === "queued" || r.status === "running");
  // Newest first, as the API lists them.
  const [latest, ...earlier] = runs;

  return (
    <section className="card cr-model" aria-labelledby="cr-model-title">
      <div className="cr-card-title">
        <h2 id="cr-model-title">Model review</h2>
        {latest && <span className="chip">{latest.status}</span>}
      </div>
      {latest ? (
        <LatestRun run={latest} />
      ) : (
        <p className="hint">
          A separate model reads each changed file with the code around it (the whole file, its tests
          and its usages), then the whole pull request, and drafts comments that quote the code they
          rely on. It never submits anything.
        </p>
      )}
      <div className="actions">
        <button
          type="button"
          disabled={start.isPending || running || unavailable}
          onClick={() => start.mutate()}
        >
          Run model review
        </button>
        {latest && !running && <span className="hint">Replaces the drafts you have not touched.</span>}
      </div>
      {unavailable && <p className="hint">Not available: {start.error?.message}</p>}
      {start.error && !unavailable && <p role="alert">{start.error.message}</p>}
      {earlier.length > 0 && (
        <details className="cr-earlier">
          <summary>Earlier runs ({earlier.length})</summary>
          <ul>
            {earlier.map((run) => (
              <li key={run.run_id}>
                <span className="chip">{run.status}</span> {run.comment_count}{" "}
                {run.comment_count === 1 ? "comment" : "comments"} ·{" "}
                <time dateTime={run.created_at}>{ago(run.created_at)} ago</time>
                {run.error && <p role="alert">{run.error}</p>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function LatestRun({ run }: { run: ReviewRun }) {
  const files = run.units_total === null ? null : run.units_total - 1;
  const took =
    run.finished_at === null
      ? null
      : span(Math.max(0, Math.round((Date.parse(run.finished_at) - Date.parse(run.created_at)) / 1000)));
  // The first paragraph is the model's verdict; the rest (its reasons, and what
  // the review could not do) unfolds on demand.
  const [lead, ...rest] = (run.summary ?? "").split("\n\n");
  return (
    <>
      <p className="hint cr-run-line">
        <span className="mono">{run.model}</span>
        {files !== null && ` · ${files} ${files === 1 ? "file" : "files"} + summary`}
        {took && ` · took ${took}`} · <time dateTime={run.created_at}>{ago(run.created_at)} ago</time>
      </p>
      <RunProgress run={run} />
      {run.status === "done" && (
        <dl className="cr-stats">
          <div>
            <dt>drafted</dt>
            <dd>{run.comment_count}</dd>
          </div>
          <div>
            <dt>repeats dropped</dt>
            <dd>{run.repeat_count}</dd>
          </div>
          <div>
            <dt>without proof</dt>
            <dd>{run.unverified_count}</dd>
          </div>
        </dl>
      )}
      {lead && <p className="cr-body">{lead}</p>}
      {rest.length > 0 && (
        <details className="cr-more">
          <summary>Whole summary</summary>
          {rest.map((part, index) => (
            <p key={index} className="cr-body">
              {part}
            </p>
          ))}
        </details>
      )}
      {run.error && <p role="alert">{run.error}</p>}
    </>
  );
}

/**
 * Where a running model review is: it reads one changed file per step, then the whole
 * pull request once (the last step). Its summary only exists once it is done.
 */
function RunProgress({ run }: { run: ReviewRun }) {
  if (run.status !== "running" || !run.units_total) return null;
  const files = run.units_total - 1;
  const step =
    run.units_done < files
      ? `Reading file ${run.units_done + 1} of ${files}`
      : "Writing the summary of the whole pull request";
  return (
    <p className="hint cr-progress">
      {step} · {run.units_done} of {run.units_total} steps done
      <span className="meter" aria-hidden="true">
        <span style={{ width: `${Math.round((100 * run.units_done) / run.units_total)}%` }} />
      </span>
    </p>
  );
}

const EVENTS: { value: ReviewEvent; label: string }[] = [
  { value: "COMMENT", label: "Comment" },
  { value: "REQUEST_CHANGES", label: "Request changes" },
  { value: "APPROVE", label: "Approve" },
];

function Submit({ taskId, page }: { taskId: string; page: ReviewPage }) {
  const refresh = useRefreshReview(taskId);
  const [event, setEvent] = useState<ReviewEvent>("COMMENT");
  const [body, setBody] = useState("");
  const send = useMutation({
    mutationFn: () => api.submitReview(taskId, { event, body: body.trim() ? body : null }),
    onSuccess: async () => {
      setBody("");
      await refresh();
    },
  });
  const drafts = currentDrafts(page.comments);
  const byModel = drafts.filter((c) => c.author_kind === "reviewer_model").length;
  const outdated = page.comments.filter((c) => c.state === "draft" && c.outdated);
  // A review GitHub has not confirmed yet (or one another tab just sent) blocks a second one.
  const inFlight = page.reviews.some((r) => r.state === "pending");
  // An approval may be empty; the other two need something to say.
  const empty = event !== "APPROVE" && !body.trim() && drafts.length === 0;

  return (
    <form
      className="card cr-submit"
      aria-label="Submit review"
      onSubmit={(e) => {
        e.preventDefault();
        send.mutate();
      }}
    >
      <h2>Your verdict</h2>
      <fieldset className="cr-verdict">
        <legend className="visually-hidden">Verdict</legend>
        {EVENTS.map(({ value, label }) => (
          <label key={value} className={`cr-verdict-${value.toLowerCase()}`}>
            <input
              type="radio"
              name="event"
              value={value}
              checked={event === value}
              onChange={() => setEvent(value)}
            />
            {label}
          </label>
        ))}
      </fieldset>
      <label>
        <span className="visually-hidden">Review body</span>
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={3}
          maxLength={10000}
          placeholder="Review body (optional with drafts)"
        />
      </label>
      <p className="hint">
        <strong>
          {drafts.length} {drafts.length === 1 ? "draft" : "drafts"}
        </strong>{" "}
        {drafts.length === 1 ? "goes" : "go"} with it
        {drafts.length > 0 && ` (${byModel} model, ${drafts.length - byModel} yours)`}
        {outdated.length > 0 && ` · ${outdated.length} outdated ${outdated.length === 1 ? "stays" : "stay"} behind`}
      </p>
      {inFlight && <p className="hint">A review is being submitted to GitHub…</p>}
      <button type="submit" className="btn-primary" disabled={send.isPending || inFlight || empty}>
        Submit review
      </button>
      {send.error && <p role="alert">{send.error.message}</p>}
      <Outdated taskId={taskId} drafts={outdated} />
      <PastReviews reviews={page.reviews} />
    </form>
  );
}

/** Drafts made on an older commit: their line may hold other code now, so they are never sent. */
function Outdated({ taskId, drafts }: { taskId: string; drafts: ReviewComment[] }) {
  if (drafts.length === 0) return null;
  return (
    <details className="cr-earlier">
      <summary>Outdated drafts ({drafts.length})</summary>
      {drafts.map((draft) => (
        <div key={draft.comment_id}>
          <p className="mono cr-place">{draft.path}</p>
          <DraftItem taskId={taskId} draft={draft} />
        </div>
      ))}
    </details>
  );
}

function PastReviews({ reviews }: { reviews: CodeReview[] }) {
  if (reviews.length === 0) return <p className="hint">Past reviews: none yet.</p>;
  return (
    <>
      <h3 className="kicker">Past reviews</h3>
      <ul className="cr-past">
        {reviews.map((r) => {
          const href = safeHttpUrl(r.github_url);
          return (
            <li key={r.review_id}>
              <span className="chip">{r.state}</span> {r.event.toLowerCase().replace("_", " ")} ·{" "}
              <time dateTime={r.created_at}>{ago(r.created_at)} ago</time>
              {href && (
                <>
                  {" · "}
                  <a href={href} target="_blank" rel="noopener noreferrer">
                    open on GitHub
                  </a>
                </>
              )}
              {r.body && <p className="cr-body">{r.body}</p>}
              {r.error && <p role="alert">{r.error}</p>}
            </li>
          );
        })}
      </ul>
    </>
  );
}
