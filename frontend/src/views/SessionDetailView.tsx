import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, useParams } from "react-router";
import { ApiError, type SessionDetail, type TaskSummary } from "../api/client";
import { CopyButton, IdLine } from "../components/CopyButton";
import { ArrowRightIcon } from "../components/icons";
import { QuarantineButton } from "../components/QuarantineButton";
import { EventTimeline } from "../components/sessions/EventTimeline";
import { LastMessage } from "../components/sessions/LastMessage";
import { ReplyCard } from "../components/sessions/ReplyCard";
import { AckButton, TaskChip, whereLabel } from "../components/sessions/SessionBits";
import { StatusPill } from "../components/StatusPill";
import { TaskStatusChip } from "../components/TaskStatusChip";
import { useProjects, useSessions } from "../queries";
import { sessionKey, useSession } from "../sessionQueries";
import { ago } from "../sessions";
import { tasksBySession, useNow, useTasks } from "../tasks";

const CLOCK_MS = 5_000;
/** A commit is shown by its first characters, as git does; the copy takes it whole. */
const SHORT_SHA = 10;

/** One session: the board row's facts, and the events it sent most recently. */
export function SessionDetailView() {
  const { sessionId = "" } = useParams();
  const query = useSession(sessionId);

  if (query.error instanceof ApiError && query.error.status === 404) {
    return (
      <section>
        <BackLink />
        <p className="empty">No such session. Pick one from the board.</p>
      </section>
    );
  }
  if (query.error) {
    return (
      <section>
        <BackLink />
        <p role="alert">{query.error.message}</p>
      </section>
    );
  }
  if (!query.data) return <p className="empty">Loading…</p>;
  return <Detail session={query.data} />;
}

function BackLink() {
  return (
    <p>
      <Link className="back-link" to="/sessions">
        <ArrowRightIcon />
        Back to sessions
      </Link>
    </p>
  );
}

/**
 * The page: a head card in the colour of the session's status (its ID, its
 * facts as tiles), then what the session said on the left and what you can do
 * about it on the right, like a task's page.
 */
function Detail({ session: s }: { session: SessionDetail }) {
  const queryClient = useQueryClient();
  const now = useNow(CLOCK_MS);

  const slug = useProjects().data?.find((p) => p.project_id === s.project_id)?.slug;
  const task = tasksBySession(useTasks().data ?? []).get(s.session_id);

  // The stream writes a changed session into the ["sessions"] list only (it
  // carries no events). When the list knows a newer event than this page has,
  // re-read the page.
  const listed = useSessions().data?.find((x) => x.session_id === s.session_id);
  const listedAt = listed ? Date.parse(listed.last_event_received_at) : 0;
  const shownAt = Date.parse(s.last_event_received_at);
  useEffect(() => {
    if (listedAt > shownAt) {
      void queryClient.invalidateQueries({ queryKey: sessionKey(s.session_id) });
    }
  }, [listedAt, shownAt, s.session_id, queryClient]);

  // The page knows which hook sent the last message only through the newest
  // event; use it when it is the same text.
  const newest = s.recent_events[0];
  const lastHook = newest && newest.message === s.last_message ? newest.hook_event_name : null;

  return (
    <section className="session-page session-detail">
      <BackLink />
      <header className={`hero session-hero st-${s.status}`}>
        <div className="bar">
          <h2>{whereLabel(s)}</h2>
          <StatusPill status={s.status} />
          {s.stale && <span className="chip chip-stale">stale</span>}
          {s.alerting && <span className="pill pill-accent">needs you</span>}
          <span className="spacer" />
          <div className="actions">
            {s.alerting && <AckButton session={s} />}
            {s.project_id && (
              <QuarantineButton kind="session" id={s.session_id} label={whereLabel(s)} />
            )}
          </div>
        </div>
        <IdLine label="Session ID" value={s.session_id} />
        <Tiles session={s} slug={slug} now={now} />
      </header>

      <div className="session-layout">
        <div className="session-main">
          <div className="card board-card session-last">
            <div className="card-header board-head">
              <h3 className="card-title">Last message</h3>
            </div>
            <div className="session-body">
              <LastMessage session={s} hook={lastHook} />
            </div>
          </div>
          <EventTimeline events={s.recent_events} cwd={s.cwd} />
        </div>
        <div className="session-side">
          {task && <HeldTask task={task} />}
          <Workspace session={s} />
          <ReplyCard sessionId={s.session_id} status={s.status} />
        </div>
      </div>
    </section>
  );
}

/** The facts to read at a glance, each tile in a colour of its own (decoration: each names itself). */
function Tiles({
  session: s,
  slug,
  now,
}: {
  session: SessionDetail;
  slug: string | undefined;
  now: number;
}) {
  return (
    <dl className="tiles session-stats">
      <div className="stat-machine">
        <dt>Machine</dt>
        <dd>{s.machine}</dd>
      </div>
      <div className="stat-project">
        <dt>Project</dt>
        <dd>
          {slug ? (
            <Link to={`/projects/${encodeURIComponent(slug)}`}>{s.project ?? slug}</Link>
          ) : (
            (s.project ?? "none")
          )}
        </dd>
      </div>
      <div className="stat-tool">
        <dt>Tool</dt>
        <dd>{s.tool}</dd>
      </div>
      {s.git_branch && (
        <div className="stat-branch">
          <dt>Branch</dt>
          <dd className="mono">{s.git_branch}</dd>
        </div>
      )}
      <div className="stat-seen">
        <dt>Last seen</dt>
        <dd>
          <time dateTime={s.last_event_received_at} title={new Date(s.last_event_received_at).toLocaleString()}>
            {ago(s.last_event_received_at, now)} ago
          </time>
        </dd>
      </div>
      <div className="stat-first">
        <dt>First seen</dt>
        <dd>
          <time dateTime={s.first_seen_at} title={new Date(s.first_seen_at).toLocaleString()}>
            {ago(s.first_seen_at, now)} ago
          </time>
        </dd>
      </div>
    </dl>
  );
}

/** The task this session holds: a link to it and its ID to hand to another agent. */
function HeldTask({ task }: { task: TaskSummary }) {
  return (
    <div className="card board-card session-task">
      <div className="card-header board-head">
        <h3 className="card-title">Task</h3>
      </div>
      <div className="session-body session-task-body">
        <div className="actions">
          <TaskStatusChip status={task.status} />
          <TaskChip task={task} />
        </div>
        <IdLine label="Task ID" value={task.task_id} />
      </div>
    </div>
  );
}

/** Where the session works: the directory and the git state its hooks reported. */
function Workspace({ session: s }: { session: SessionDetail }) {
  const empty = !s.cwd && !s.git_remote && !s.git_head && !s.started_by_beacon;
  return (
    <div className="card board-card session-workspace">
      <div className="card-header board-head">
        <h3 className="card-title">Workspace</h3>
      </div>
      {empty ? (
        <p className="empty session-body">The session has not reported a directory or a repository.</p>
      ) : (
        <dl className="facts session-body">
          {s.cwd && (
            <>
              <dt>Directory</dt>
              <dd>
                <code className="copy-value">{s.cwd}</code> <CopyButton value={s.cwd} what="directory" />
              </dd>
            </>
          )}
          {s.git_remote && (
            <>
              <dt>Repository</dt>
              <dd className="mono">{s.git_remote}</dd>
            </>
          )}
          {s.git_head && (
            <>
              <dt>Commit</dt>
              <dd>
                <code title={s.git_head}>{s.git_head.slice(0, SHORT_SHA)}</code>{" "}
                <CopyButton value={s.git_head} what="commit hash" />
              </dd>
            </>
          )}
          {s.started_by_beacon && (
            <>
              <dt>Started by</dt>
              <dd>Beacon</dd>
            </>
          )}
        </dl>
      )}
    </div>
  );
}
