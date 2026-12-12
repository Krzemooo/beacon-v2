import { Link } from "react-router";
import type { SessionSummary, TaskSummary } from "../../api/client";
import { HELD, closedLabel } from "../../tasks";
import { ago } from "../../sessions";
import { ArrowRightIcon, ClockIcon, FolderIcon } from "../icons";
import { CopyButton } from "../CopyButton";
import { TaskStatusChip } from "../TaskStatusChip";
import { LeaseBox } from "./LeaseBox";

/**
 * One task on the board. What it shows follows its status: queued cards can
 * be assigned (and say what they wait for), held ones show their lease,
 * review ones link to the judging page, closed ones say when they closed.
 */
export function TaskCard({
  task,
  now,
  session,
  slug,
  waitingOn,
  onAssign,
}: {
  task: TaskSummary;
  now: number;
  session: SessionSummary | undefined;
  slug: string | undefined;
  waitingOn: { id: string; title: string | null } | null;
  onAssign: () => void;
}) {
  const lease = HELD.has(task.status) ? task.assignment : null;
  const tools = task.permitted_tools ?? [];

  return (
    <article className="task-card" aria-label={task.title}>
      <div className="card-title">
        <Link to={`/tasks/${encodeURIComponent(task.task_id)}`}>{task.title}</Link>
      </div>
      <div className="card-meta">
        <TaskStatusChip status={task.status} />
        {slug && (
          <span className="chip chip-project">
            <FolderIcon />
            {slug}
          </span>
        )}
        {task.priority !== 0 && (
          <span>
            priority <strong>{task.priority}</strong>
          </span>
        )}
        {/* A held task shows the machine its session runs on, in the lease. */}
        {!lease && task.machine && <span title="machine">{task.machine}</span>}
        <span>
          attempt{" "}
          <strong>
            {task.attempts}/{task.max_attempts}
          </strong>
        </span>
        <CopyButton value={task.task_id} text="Copy ID" what={`of ${task.title}`} />
      </div>

      {waitingOn && (
        <p className="task-waits">
          <ClockIcon />
          Waits for{" "}
          <Link className="link-accent" to={`/tasks/${encodeURIComponent(waitingOn.id)}`}>
            {waitingOn.title ?? waitingOn.id}
          </Link>
        </p>
      )}

      {lease && <LeaseBox lease={lease} session={session} now={now} />}
      {lease && tools.length > 0 && (
        <div className="lease-tools">
          <span className="kicker">Permitted tools</span>
          {tools.map((tool) => (
            <span key={tool} className="chip chip-tool">
              {tool}
            </span>
          ))}
        </div>
      )}

      {task.status === "queued" && (
        <button type="button" onClick={onAssign}>
          Assign
        </button>
      )}
      {task.status === "review" && (
        <>
          <p className="meta">
            Reported done by a session{task.machine && <> on {task.machine}</>} ·{" "}
            <time dateTime={task.updated_at}>{ago(task.updated_at, now)} ago</time>
          </p>
          <Link className="btn" to={`/tasks/${encodeURIComponent(task.task_id)}`}>
            Judge it
            <ArrowRightIcon />
          </Link>
        </>
      )}
      {(task.status === "done" || task.status === "failed" || task.status === "cancelled") && (
        <p className="meta">
          <time dateTime={task.updated_at}>{closedLabel(task.updated_at, now)}</time>
        </p>
      )}
    </article>
  );
}
