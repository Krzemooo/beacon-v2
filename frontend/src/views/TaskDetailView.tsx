import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { ApiError, api, type TaskDetail, type TaskStatus } from "../api/client";
import { AssignDialog } from "../components/AssignDialog";
import { CopyButton, IdLine } from "../components/CopyButton";
import { MarkdownText } from "../components/Markdown";
import { PullRequestLink } from "../components/review/PullRequestLink";
import { StatusPill } from "../components/StatusPill";
import { TaskForm } from "../components/TaskForm";
import { ReplyCard } from "../components/sessions/ReplyCard";
import { sessionPath } from "../components/sessions/SessionBits";
import { TaskStatusChip } from "../components/TaskStatusChip";
import { useProjects, useSessions } from "../queries";
import { ago } from "../sessions";
import {
  MOVES,
  countdown,
  statusLabel,
  useNow,
  useRefreshTasks,
  useTask,
  useTaskAssignments,
} from "../tasks";

/**
 * The reply card for the task's session: the one that holds it, or, once the
 * work is reported (review, done, failed), the session of the latest attempt,
 * which the API lists newest first. A task nobody ever held shows no card.
 */
function TaskReply({ task }: { task: TaskDetail }) {
  const attempts = useTaskAssignments(task.task_id).data;
  const live = task.assignment?.session_id;
  const sessionId = live ?? attempts?.[0]?.session_id;
  const status = useSessions().data?.find(
    (s) => s.session_id === sessionId,
  )?.status;
  if (!sessionId) return null;
  const context = live ? undefined : (
    <>
      Goes to the session of the latest attempt:{" "}
      <Link to={sessionPath(sessionId)}>{sessionId}</Link>.
    </>
  );
  return <ReplyCard sessionId={sessionId} status={status} context={context} />;
}

export function TaskDetailView() {
  const { taskId = "" } = useParams();
  const query = useTask(taskId);
  if (query.error instanceof ApiError && query.error.status === 404) {
    return (
      <section>
        <p className="empty">
          No such task. <Link to="/tasks">Back to tasks</Link>
        </p>
      </section>
    );
  }
  if (query.error) return <p role="alert">{query.error.message}</p>;
  if (!query.data) return <p className="empty">Loading…</p>;
  return <Detail task={query.data} />;
}

function Detail({ task }: { task: TaskDetail }) {
  const [editing, setEditing] = useState(false);
  const slug = useProjects().data?.find(
    (p) => p.project_id === task.project_id,
  )?.slug;

  return (
    <section className="task-page task-detail">
      <Link className="task-back" to="/tasks">
        ← Back to tasks
      </Link>
      <header className={`hero task-hero hero-${task.status}`}>
        <div className="bar">
          <h2>{task.title}</h2>
          <TaskStatusChip status={task.status} />
          <span className="spacer" />
          {!editing && (
            <button type="button" onClick={() => setEditing(true)}>
              Edit
            </button>
          )}
        </div>
        <IdLine label="Task ID" value={task.task_id} />
        <Facts task={task} project={slug} />
      </header>
      {editing && (
        <TaskForm
          task={task}
          onDone={() => setEditing(false)}
          onCancel={() => setEditing(false)}
        />
      )}
      {/* What the task is about on the left, what you can do with it on the right;
          the right column drops below on a narrower screen. */}
      <div className="task-layout">
        <div className="task-main">
          <div className="task-texts">
            <div className="panel task-text task-brief">
              <h2>Brief</h2>
              <MarkdownText text={task.brief} />
              {task.acceptance && (
                <div className="task-acceptance">
                  <h2>Acceptance criteria</h2>
                  <MarkdownText text={task.acceptance} />
                </div>
              )}
            </div>
            {task.result?.trim() && (
              <div className="panel task-text task-result">
                <h2>Result</h2>
                <p className="hint">
                  Written by the session or a human; formatted as Markdown, with
                  the raw text under Show raw text.
                </p>
                <MarkdownText text={task.result} />
              </div>
            )}
          </div>
          <TaskReply task={task} />
        </div>
        <div className="task-side">
          <StatusActions task={task} />
          <Branch task={task} />
          <Lease task={task} />
          <Grants task={task} />
          <History taskId={task.task_id} />
        </div>
      </div>
    </section>
  );
}

/** The task's facts as tiles, each in a colour of its own (decoration: every
 * tile says in words what it is). */
function Facts({
  task,
  project,
}: {
  task: TaskDetail;
  project: string | undefined;
}) {
  const spent = task.attempts >= task.max_attempts;
  const share =
    task.max_attempts > 0
      ? Math.min(100, (100 * task.attempts) / task.max_attempts)
      : 0;
  return (
    <dl className="tiles task-stats">
      <div className="stat-project">
        <dt>Project</dt>
        <dd>{project ?? (task.project_id ? task.project_id : "any")}</dd>
      </div>
      <div className="stat-machine">
        <dt>Machine</dt>
        <dd>{task.machine ?? "any"}</dd>
      </div>
      <div className="stat-priority">
        <dt>Priority</dt>
        <dd>{task.priority}</dd>
      </div>
      <div className={spent ? "stat-attempts stat-spent" : "stat-attempts"}>
        <dt>Attempts</dt>
        <dd>
          {task.attempts}/{task.max_attempts}
          <span className="meter">
            <span style={{ width: `${share}%` }} />
          </span>
        </dd>
      </div>
      {task.depends_on && (
        <div className="stat-depends">
          <dt>Depends on</dt>
          <dd>
            <Link to={`/tasks/${encodeURIComponent(task.depends_on)}`}>{task.depends_on}</Link>
            <CopyButton value={task.depends_on} what="ID of the task it depends on" />
          </dd>
        </div>
      )}
      <div className="stat-created">
        <dt>Created</dt>
        <dd>
          {ago(task.created_at)} ago by {task.created_by_kind}
        </dd>
      </div>
    </dl>
  );
}

/** The task's branch and pull request; the way into the review page. */
function Branch({ task }: { task: TaskDetail }) {
  if (!task.work_branch) return null;
  return (
    <div className="panel task-branch">
      <h2>Branch and pull request</h2>
      <dl className="facts">
        <dt>Repository</dt>
        <dd className="mono">{task.repo}</dd>
        <dt>Branch</dt>
        <dd className="mono">
          {task.base_branch} → {task.work_branch}
        </dd>
        <dt>Pull request</dt>
        <dd>
          {task.pr_number === null ? (
            "none yet"
          ) : (
            <PullRequestLink
              number={task.pr_number}
              url={task.pr_url}
              state={task.pr_state}
            />
          )}
        </dd>
      </dl>
      <Link
        className="btn"
        to={`/tasks/${encodeURIComponent(task.task_id)}/review`}
      >
        Review
      </Link>
    </div>
  );
}

function Lease({ task }: { task: TaskDetail }) {
  const refresh = useRefreshTasks();
  const now = useNow();
  const [assigning, setAssigning] = useState(false);
  const session = useSessions().data?.find(
    (s) => s.session_id === task.assignment?.session_id,
  );
  const release = useMutation({
    mutationFn: () => api.releaseTask(task.task_id),
    onSuccess: refresh,
  });
  const lease = task.assignment;

  if (!lease) {
    if (task.status !== "queued") return null;
    return (
      <div className="panel task-lease">
        <h2>Not assigned</h2>
        {assigning ? (
          <AssignDialog task={task} onClose={() => setAssigning(false)} />
        ) : (
          <button
            type="button"
            className="btn-primary"
            onClick={() => setAssigning(true)}
          >
            Assign to a session
          </button>
        )}
      </div>
    );
  }
  return (
    <div className="panel task-lease">
      <h2>Held by a session</h2>
      <p className="held-line">
        {session ? <StatusPill status={session.status} /> : null}
        {session?.stale && <span className="chip chip-stale">stale</span>}
        <span>
          <Link className="mono" to={sessionPath(lease.session_id)}>
            {lease.session_id}
          </Link>{" "}
          <CopyButton value={lease.session_id} what="session ID" /> on {lease.machine}, claimed{" "}
          {ago(lease.claimed_at, now)} ago
        </span>
      </p>
      {lease.brief_pending && (
        <p className="hint">
          Brief pending delivery: it reaches the session at its next
          SessionStart or Stop.
        </p>
      )}
      {lease.delivered_at && (
        <p className="hint">
          Brief delivered {ago(lease.delivered_at, now)} ago.
        </p>
      )}
      {lease.lease_expires_at && (
        <p className="hint">
          Lease runs out in {countdown(lease.lease_expires_at, now)} unless the
          session reports.
        </p>
      )}
      <button
        type="button"
        disabled={release.isPending}
        onClick={() => release.mutate()}
      >
        Release
      </button>
      {release.error && <p role="alert">{release.error.message}</p>}
    </div>
  );
}

function Grants({ task }: { task: TaskDetail }) {
  const refresh = useRefreshTasks();
  const now = useNow();
  const tools = task.permitted_tools ?? [];
  const [tool, setTool] = useState(tools[0] ?? "");
  const grant = useMutation({
    mutationFn: () => api.grantTool(task.task_id, tool),
    onSuccess: refresh,
  });
  const revoke = useMutation({
    mutationFn: (grantId: string) => api.revokeGrant(task.task_id, grantId),
    onSuccess: refresh,
  });
  if (!task.assignment || tools.length === 0) return null;
  const error = grant.error ?? revoke.error;

  return (
    <div className="panel task-grants">
      <h2>Tool grants</h2>
      {task.grants.length === 0 ? (
        <p className="empty">
          No live grants: the session asks before using any tool.
        </p>
      ) : (
        <ul className="grant-list">
          {task.grants.map((g) => (
            <li key={g.grant_id}>
              <span className="chip chip-tool">{g.tool}</span>{" "}
              {countdown(g.expires_at, now)} left (
              {g.reason === "assignment" ? "made at assign" : "answered by you"}
              ){" "}
              <button
                type="button"
                className="btn-sm btn-ghost"
                aria-label={`Revoke ${g.tool}`}
                onClick={() => revoke.mutate(g.grant_id)}
              >
                Revoke
              </button>
            </li>
          ))}
        </ul>
      )}
      <form
        className="row-form"
        onSubmit={(event) => {
          event.preventDefault();
          grant.mutate();
        }}
      >
        <label>
          Allow
          <select value={tool} onChange={(e) => setTool(e.target.value)}>
            {tools.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={!tool || grant.isPending}>
          Allow for a while
        </button>
        <span className="hint">
          Lets the session's next requests for this tool through, not a prompt
          already on its screen.
        </span>
      </form>
      {error && <p role="alert">{error.message}</p>}
    </div>
  );
}

function StatusActions({ task }: { task: TaskDetail }) {
  const refresh = useRefreshTasks();
  const [note, setNote] = useState("");
  const move = useMutation({
    mutationFn: (status: TaskStatus) =>
      api.setTaskStatus(task.task_id, status, note.trim() ? note : undefined),
    onSuccess: async () => {
      setNote("");
      await refresh();
    },
  });
  const moves = MOVES[task.status];
  if (moves.length === 0) return null;

  return (
    <div className="panel task-move">
      <h2>Move</h2>
      <div className="row-form">
        <label>
          Result note (optional)
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            maxLength={8000}
          />
        </label>
        {moves.map((status) => (
          <button
            key={status}
            type="button"
            className={
              status === "cancelled" || status === "failed"
                ? "btn-danger"
                : status === "done"
                  ? "btn-primary"
                  : undefined
            }
            disabled={move.isPending}
            onClick={() => move.mutate(status)}
          >
            {status === "queued" ? "back to queue" : statusLabel(status)}
          </button>
        ))}
      </div>
      {move.error && <p role="alert">{move.error.message}</p>}
    </div>
  );
}

function History({ taskId }: { taskId: string }) {
  const query = useTaskAssignments(taskId);
  const rows = query.data ?? [];
  if (rows.length === 0) return null;
  return (
    <div className="panel task-attempts">
      <h2>Attempts</h2>
      <ol className="attempt-list">
        {rows.map((a, index) => {
          const outcome = a.outcome ?? "live";
          return (
            <li key={a.assignment_id}>
              <span className={`chip attempt-chip attempt-${outcome}`}>
                {outcome.replace("_", " ")}
              </span>
              <Link className="mono" to={sessionPath(a.session_id)}>
                {a.session_id}
              </Link>
              <CopyButton value={a.session_id} what={`session ID of attempt ${rows.length - index}`} />
              <span className="meta">
                {a.machine} · {ago(a.claimed_at)} ago
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
