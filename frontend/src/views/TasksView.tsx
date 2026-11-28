import { useState } from "react";
import { Link, useNavigate } from "react-router";
import type { SessionSummary, TaskSummary } from "../api/client";
import { AssignDialog } from "../components/AssignDialog";
import { StatusChip } from "../components/StatusChip";
import { TaskForm } from "../components/TaskForm";
import { TaskStatusChip } from "../components/TaskStatusChip";
import { useProjects, useSessions } from "../queries";
import { COLUMNS, type Column, columnOf, useTasks } from "../tasks";

export function TasksView() {
  const navigate = useNavigate();
  const query = useTasks();
  const tasks = query.data ?? [];
  const sessions = new Map(useSessions().data?.map((s) => [s.session_id, s]));
  const slugs = new Map(useProjects().data?.map((p) => [p.project_id, p.slug]));
  const [creating, setCreating] = useState(false);
  const [assigning, setAssigning] = useState<TaskSummary | null>(null);

  const byColumn = new Map<Column, TaskSummary[]>(COLUMNS.map((c) => [c, []]));
  // The server sends the board in its order (priority, then oldest first);
  // grouping keeps that order inside each column.
  for (const task of tasks) byColumn.get(columnOf(task.status))!.push(task);

  return (
    <section>
      <div className="bar">
        <h2>Tasks</h2>
        <span className="spacer" />
        {!creating && (
          <button type="button" onClick={() => setCreating(true)}>
            New task
          </button>
        )}
      </div>
      {creating && (
        <TaskForm
          onDone={(task) => {
            setCreating(false);
            void navigate(`/tasks/${task.task_id}`);
          }}
          onCancel={() => setCreating(false)}
        />
      )}
      {assigning && <AssignDialog task={assigning} onClose={() => setAssigning(null)} />}
      {query.error && <p role="alert">{query.error.message}</p>}
      {query.data && tasks.length === 0 && !creating && (
        <p className="empty">No tasks yet. Create one and assign it to a running session.</p>
      )}
      {tasks.length > 0 && (
        <div className="columns">
          {COLUMNS.map((column) => {
            const items = byColumn.get(column)!;
            const cards = items.map((task) => (
              <TaskCard
                key={task.task_id}
                task={task}
                session={task.assignment ? sessions.get(task.assignment.session_id) : undefined}
                slug={task.project_id ? slugs.get(task.project_id) : undefined}
                onAssign={() => setAssigning(task)}
              />
            ));
            return (
              <div key={column} className="column" aria-label={column}>
                {column === "closed" ? (
                  // Finished work is collapsed: it is history, not the queue.
                  <details>
                    <summary>
                      <h3>
                        {column} ({items.length})
                      </h3>
                    </summary>
                    {cards}
                  </details>
                ) : (
                  <>
                    <h3>
                      {column} ({items.length})
                    </h3>
                    {cards}
                  </>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function TaskCard({
  task,
  session,
  slug,
  onAssign,
}: {
  task: TaskSummary;
  session: SessionSummary | undefined;
  slug: string | undefined;
  onAssign: () => void;
}) {
  return (
    <article className="card" aria-label={task.title}>
      <div className="card-title">
        <Link to={`/tasks/${task.task_id}`}>{task.title}</Link>
      </div>
      <div className="card-meta">
        <TaskStatusChip status={task.status} />
        {task.priority !== 0 && <span title="priority">p{task.priority}</span>}
        <span title="attempts">
          {task.attempts}/{task.max_attempts}
        </span>
        {slug && <span className="chip chip-project">{slug}</span>}
        {task.machine && <span title="machine">{task.machine}</span>}
      </div>
      {task.assignment && (
        <div className="card-session">
          {/* The session's own status, as its own badge: the two axes never merge. */}
          {session ? (
            <StatusChip status={session.status} />
          ) : (
            <span className="chip chip-stale">unknown</span>
          )}
          {session?.stale && <span className="chip chip-stale">stale</span>}
          <span className="mono">{task.assignment.session_id}</span>
          {task.assignment.brief_pending && <span className="hint"> brief pending</span>}
        </div>
      )}
      {task.status === "queued" && (
        <button type="button" onClick={onAssign}>
          Assign
        </button>
      )}
    </article>
  );
}
