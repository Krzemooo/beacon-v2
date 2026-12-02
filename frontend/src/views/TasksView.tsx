import { useState } from "react";
import { useNavigate } from "react-router";
import type { TaskSummary } from "../api/client";
import { AssignDialog } from "../components/AssignDialog";
import { ChevronDownIcon, PlusIcon } from "../components/icons";
import { TaskCard } from "../components/tasks/TaskCard";
import { TaskLane } from "../components/tasks/TaskLane";
import { TaskForm } from "../components/TaskForm";
import { TopbarActions } from "../components/TopbarActions";
import { useProjects, useSessions } from "../queries";
import {
  CLOSED_VISIBLE,
  LANES,
  closedSummary,
  groupByLane,
  useNow,
  useTasks,
  waitingOn,
} from "../tasks";

export function TasksView() {
  const navigate = useNavigate();
  const query = useTasks();
  const tasks = query.data ?? [];
  const sessions = new Map(useSessions().data?.map((s) => [s.session_id, s]));
  const slugs = new Map(useProjects().data?.map((p) => [p.project_id, p.slug]));
  const now = useNow();
  const [creating, setCreating] = useState(false);
  const [assigning, setAssigning] = useState<TaskSummary | null>(null);
  const [showOlder, setShowOlder] = useState(false);

  const lanes = groupByLane(tasks);
  const byId = new Map(tasks.map((t) => [t.task_id, t]));
  const blocked = lanes["in progress"].filter((t) => t.status === "blocked").length;
  // The server lists closed work newest first: the first few stay in view and
  // the rest hide behind "Show N older".
  const olderClosed = lanes.closed.slice(CLOSED_VISIBLE);
  const closedShown = showOlder ? lanes.closed : lanes.closed.slice(0, CLOSED_VISIBLE);

  return (
    <section>
      <TopbarActions>
        <button type="button" className="btn-primary" onClick={() => setCreating(true)}>
          <PlusIcon />
          New task
        </button>
      </TopbarActions>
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
      {query.isPending && <p className="empty">Loading tasks…</p>}
      {query.data && tasks.length === 0 && !creating && (
        <p className="empty">No tasks yet. Create one and assign it to a running session.</p>
      )}
      {tasks.length > 0 && (
        <div className="lanes">
          {LANES.map(({ id, title, subtitle, empty }) => {
            const items = id === "closed" ? closedShown : lanes[id];
            return (
              <TaskLane
                key={id}
                lane={id}
                title={title}
                subtitle={id === "in progress" && blocked > 0 ? `${subtitle} · ${blocked} blocked` : subtitle}
                count={lanes[id].length}
                empty={empty}
                footer={
                  id === "closed" && olderClosed.length > 0 ? (
                    <div className="lane-footer">
                      <p className="meta">{closedSummary(olderClosed)}</p>
                      <button
                        type="button"
                        className="btn-link"
                        aria-expanded={showOlder}
                        onClick={() => setShowOlder(!showOlder)}
                      >
                        {showOlder ? "Hide" : "Show"} {olderClosed.length} older
                        <ChevronDownIcon className={showOlder ? "flipped" : undefined} />
                      </button>
                    </div>
                  ) : undefined
                }
              >
                {items.map((task) => (
                  <TaskCard
                    key={task.task_id}
                    task={task}
                    now={now}
                    session={task.assignment ? sessions.get(task.assignment.session_id) : undefined}
                    slug={task.project_id ? slugs.get(task.project_id) : undefined}
                    waitingOn={waitingOn(task, byId)}
                    onAssign={() => setAssigning(task)}
                  />
                ))}
              </TaskLane>
            );
          })}
        </div>
      )}
    </section>
  );
}
