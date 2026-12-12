import type { ReactNode } from "react";
import { Link } from "react-router";
import type { SessionSummary, TaskSummary } from "../../api/client";
import { ago } from "../../sessions";
import { CopyButton } from "../CopyButton";
import { QuarantineButton } from "../QuarantineButton";
import { StatusPill } from "../StatusPill";
import { MessageLine } from "./MessageLine";
import { AckButton, TaskChip, sessionPath, whereLabel } from "./SessionBits";

/**
 * The session monitor: one row per session, newest activity first (the order
 * of the cache, which the layout keeps). While the pointer is over the table
 * the layout holds the order still, so a row never moves under a click.
 */
export function SessionMonitor({
  sessions,
  tasks,
  slugs,
  now,
  onPointerOver,
  children,
}: {
  sessions: SessionSummary[];
  /** session_id -> the task it holds. */
  tasks: Map<string, TaskSummary>;
  /** project_id -> slug, for the project links. */
  slugs: Map<string, string>;
  now: number;
  /** Called with true when the pointer enters the table and false when it leaves. */
  onPointerOver: (over: boolean) => void;
  /** Shown instead of the table when there are no sessions. */
  children?: ReactNode;
}) {
  return (
    <section className="card board-card" aria-labelledby="monitor-title">
      <div className="card-header board-head">
        <div>
          <h2 id="monitor-title" className="card-title">
            Session monitor
          </h2>
          <p className="meta">
            Newest activity first · updates live · message text is reported by sessions · a row opens
            its session
          </p>
        </div>
      </div>
      {sessions.length === 0 ? (
        children
      ) : (
        <div
          className="table-wrap monitor-wrap"
          onMouseEnter={() => onPointerOver(true)}
          onMouseLeave={() => onPointerOver(false)}
        >
          <table className="monitor">
            <thead>
              <tr>
                <th>State · seen</th>
                <th>Machine · project</th>
                <th>Last message · task</th>
                <th>
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {sessions.map((s) => (
                <SessionRow
                  key={s.session_id}
                  session={s}
                  task={tasks.get(s.session_id)}
                  slug={s.project_id ? slugs.get(s.project_id) : undefined}
                  now={now}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function SessionRow({
  session: s,
  task,
  slug,
  now,
}: {
  session: SessionSummary;
  task: TaskSummary | undefined;
  slug: string | undefined;
  now: number;
}) {
  const classes = ["session-row", `st-${s.status}`, s.alerting && "alerting", s.stale && "stale"];
  return (
    <tr className={classes.filter(Boolean).join(" ")}>
      <td>
        <StatusPill status={s.status} />
        {s.stale && <span className="chip chip-stale">stale</span>}
        <time className="seen mono" dateTime={s.last_event_received_at}>
          {ago(s.last_event_received_at, now)} ago
        </time>
      </td>
      <td title={s.cwd ?? undefined}>
        {/* The link covers the whole row (see .session-link in sessions.css). */}
        <Link
          className="session-link"
          to={sessionPath(s.session_id)}
          aria-label={`${s.machine}, open session`}
        >
          {s.machine}
        </Link>
        <span className="project">
          {slug ? <Link to={`/projects/${encodeURIComponent(slug)}`}>{s.project ?? slug}</Link> : (s.project ?? "—")}
        </span>
      </td>
      <td>
        <MessageLine session={s} />
        {task && <TaskChip task={task} />}
      </td>
      <td className="row-actions">
        {s.alerting && <AckButton session={s} />}
        <CopyButton value={s.session_id} text="Copy ID" what={`of ${whereLabel(s)}`} />
        {s.project_id && (
          <QuarantineButton kind="session" id={s.session_id} label={whereLabel(s)} />
        )}
      </td>
    </tr>
  );
}
