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
import { CommentLabels, commentPlace } from "../components/review/CommentBits";
import { DiffTable } from "../components/review/DiffTable";
import { PullRequestLink } from "../components/review/PullRequestLink";
import { currentDrafts, safeHttpUrl, useRefreshReview, useReview } from "../reviews";
import { ago } from "../sessions";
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

function Review({ taskId, page }: { taskId: string; page: ReviewPage }) {
  const [selected, setSelected] = useState<string | null>(null);
  const file = page.files.find((f) => f.path === selected) ?? page.files[0];
  const pr = page.pr;

  return (
    <>
      <div className="bar">
        <h2>Review</h2>
        <PullRequestLink number={pr.number} url={pr.url} state={pr.state} />
      </div>
      <dl className="facts task-facts">
        <dt>Repository</dt>
        <dd className="mono">{page.repo}</dd>
        <dt>Branch</dt>
        <dd className="mono">
          {page.base_branch} ← {page.work_branch}
        </dd>
        <dt>Head commit</dt>
        <dd className="mono">{pr.head_sha.slice(0, 7)}</dd>
      </dl>
      {page.files_cut && (
        <p className="hint">
          The pull request has more files than are listed here; open it on GitHub for the rest.
        </p>
      )}
      {page.files.length === 0 ? (
        <p className="empty">This pull request changes no files.</p>
      ) : (
        <div className="cr-layout">
          <nav aria-label="Changed files">
            <ul className="cr-files">
              {page.files.map((f) => (
                <li key={f.path}>
                  <button
                    type="button"
                    className={f.path === file?.path ? "cr-file active" : "cr-file"}
                    aria-current={f.path === file?.path ? "true" : undefined}
                    onClick={() => setSelected(f.path)}
                  >
                    <span className="mono cr-path">{f.path}</span>
                    <span className="meta">
                      {f.status}
                      <span className="cr-plus"> +{f.additions}</span>
                      <span className="cr-minus"> −{f.deletions}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          {file && <FilePane taskId={taskId} file={file} page={page} />}
        </div>
      )}
      <Drafts taskId={taskId} comments={page.comments} />
      <Runs taskId={taskId} runs={page.runs} />
      <Submit taskId={taskId} page={page} />
    </>
  );
}

function FilePane({ taskId, file, page }: { taskId: string; file: ReviewFile; page: ReviewPage }) {
  const link = safeHttpUrl(page.pr.url);
  return (
    <div className="cr-file-pane">
      <h3 className="mono">
        {file.previous_path ? `${file.previous_path} → ` : ""}
        {file.path}
      </h3>
      {file.patch === null ? (
        <p className="empty">
          Diff too large or binary — {link ? <a href={`${link}/files`} target="_blank" rel="noopener noreferrer">open on GitHub</a> : "open on GitHub"}
        </p>
      ) : (
        <DiffTable taskId={taskId} file={file} comments={page.comments} />
      )}
    </div>
  );
}

/** Every draft with its place, to edit or discard in one list. */
function Drafts({ taskId, comments }: { taskId: string; comments: ReviewComment[] }) {
  const drafts = comments.filter((c) => c.state === "draft");
  return (
    <div className="panel">
      <h2>Drafts</h2>
      {drafts.length === 0 ? (
        <p className="empty">No drafts yet. Click a changed line to write one.</p>
      ) : (
        <ul className="cr-drafts">
          {drafts.map((d) => (
            <DraftItem key={d.comment_id} taskId={taskId} draft={d} />
          ))}
        </ul>
      )}
    </div>
  );
}

function DraftItem({ taskId, draft }: { taskId: string; draft: ReviewComment }) {
  const refresh = useRefreshReview(taskId);
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState(draft.body);
  const save = useMutation({
    mutationFn: () => api.editComment(taskId, draft.comment_id, body),
    onSuccess: async () => {
      await refresh();
      setEditing(false);
    },
  });
  const discard = useMutation({
    mutationFn: () => api.discardComment(taskId, draft.comment_id),
    onSuccess: refresh,
  });
  const place = commentPlace(draft);
  return (
    <li>
      <p className="mono">{place}</p>
      <CommentLabels comment={draft} />
      {editing ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          <label>
            Edit comment on {place}
            <textarea
              value={body}
              onChange={(e) => setBody(e.target.value)}
              rows={3}
              maxLength={10000}
              required
            />
          </label>
          <div className="actions">
            <button type="submit" className="btn-sm" disabled={save.isPending || !body.trim()}>
              Save
            </button>
            <button
              type="button"
              className="btn-sm"
              onClick={() => {
                setBody(draft.body);
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="cr-body">{draft.body}</p>
          <div className="actions">
            <button
              type="button"
              className="btn-sm"
              aria-label={`Edit draft on ${place}`}
              onClick={() => {
                setBody(draft.body);
                setEditing(true);
              }}
            >
              Edit
            </button>
            <button
              type="button"
              className="btn-sm btn-danger"
              aria-label={`Discard draft on ${place}`}
              disabled={discard.isPending}
              onClick={() => discard.mutate()}
            >
              Discard
            </button>
          </div>
        </>
      )}
      {(save.error ?? discard.error) && <p role="alert">{(save.error ?? discard.error)?.message}</p>}
    </li>
  );
}

function Runs({ taskId, runs }: { taskId: string; runs: ReviewRun[] }) {
  const refresh = useRefreshReview(taskId);
  const start = useMutation({ mutationFn: () => api.runModelReview(taskId), onSuccess: refresh });
  // 409: the review model is not set up on this server. Say so instead of a button that cannot work.
  const unavailable = start.error instanceof ApiError && start.error.status === 409;
  const running = runs.some((r) => r.status === "queued" || r.status === "running");
  return (
    <div className="panel">
      <h2>Model review</h2>
      <p className="hint">
        A separate model reads each changed file with the code around it (the whole file, its
        tests and its usages), then the whole pull request, and drafts comments that quote the
        code they rely on. It never submits anything.
      </p>
      <div className="actions">
        <button
          type="button"
          disabled={start.isPending || running || unavailable}
          onClick={() => start.mutate()}
        >
          Run model review
        </button>
      </div>
      {unavailable && <p className="hint">Not available: {start.error?.message}</p>}
      {start.error && !unavailable && <p role="alert">{start.error.message}</p>}
      {runs.length === 0 ? (
        <p className="empty">No model review has run on this pull request.</p>
      ) : (
        <ul className="cr-runs">
          {runs.map((run) => (
            <li key={run.run_id}>
              <span className="chip">{run.status}</span> <span className="mono">{run.model}</span>
              {" · "}
              {run.comment_count} {run.comment_count === 1 ? "comment" : "comments"} ·{" "}
              <time dateTime={run.created_at}>{ago(run.created_at)} ago</time>
              <RunProgress run={run} />
              {run.summary && <p className="cr-body">{run.summary}</p>}
              {run.error && <p role="alert">{run.error}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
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
  const outdated = page.comments.filter((c) => c.state === "draft" && c.outdated).length;
  // A review GitHub has not confirmed yet (or one another tab just sent) blocks a second one.
  const inFlight = page.reviews.some((r) => r.state === "pending");
  // An approval may be empty; the other two need something to say.
  const empty = event !== "APPROVE" && !body.trim() && drafts.length === 0;

  return (
    <form
      className="panel"
      aria-label="Submit review"
      onSubmit={(e) => {
        e.preventDefault();
        send.mutate();
      }}
    >
      <h2>Submit review</h2>
      <fieldset className="cr-events">
        <legend>Verdict</legend>
        {EVENTS.map(({ value, label }) => (
          <label key={value} className="inline-field">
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
        Review body
        <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={4} maxLength={10000} />
      </label>
      <p className="hint">
        {drafts.length} {drafts.length === 1 ? "draft" : "drafts"} will be submitted
        {outdated > 0 && `; ${outdated} outdated (on an older commit) will not`}.
      </p>
      {inFlight && <p className="hint">A review is being submitted to GitHub…</p>}
      <div className="actions">
        <button type="submit" className="btn-primary" disabled={send.isPending || inFlight || empty}>
          Submit review
        </button>
      </div>
      {send.error && <p role="alert">{send.error.message}</p>}
      <PastReviews reviews={page.reviews} />
    </form>
  );
}

function PastReviews({ reviews }: { reviews: CodeReview[] }) {
  if (reviews.length === 0) return null;
  return (
    <>
      <h3>Past reviews</h3>
      <ul className="cr-runs">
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
