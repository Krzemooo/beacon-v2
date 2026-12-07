import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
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
  filterByProject,
  groupByLane,
  NO_PROJECT,
  useNow,
  useTasks,
  waitingOn,
} from "../tasks";

export function TasksView() {
  const navigate = useNavigate();
  const query = useTasks();
  const tasks = query.data ?? [];
  const sessions = new Map(useSessions().data?.map((s) => [s.session_id, s]));
  const projects = useProjects().data ?? [];
  const slugs = new Map(projects.map((p) => [p.project_id, p.slug]));
  const now = useNow();
  const [creating, setCreating] = useState(false);
  const [assigning, setAssigning] = useState<TaskSummary | null>(null);
  const [showOlder, setShowOlder] = useState(false);
  const [params, setParams] = useSearchParams();

  // The filter lives in the URL (?project=<slug> or ?project=_none), so a
  // filtered board can be linked to or reloaded. It offers only projects that
  // have tasks, so choosing one never shows an empty board; an unknown value
  // in the URL is ignored.
  const withTasks = new Set(tasks.map((t) => t.project_id));
  const choices = projects.filter((p) => withTasks.has(p.project_id));
  const hasUnassigned = withTasks.has(null);
  const wanted = params.get("project");
  const chosen = choices.find((p) => p.slug === wanted);
  const filter =
    chosen !== undefined
      ? chosen.project_id
      : wanted === NO_PROJECT && hasUnassigned && choices.length > 0
        ? null
        : undefined;
  const shown = filterByProject(tasks, filter);

  const lanes = groupByLane(shown);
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
      {choices.length > 0 && (
        <div className="board-toolbar">
          <label className="inline-field">
            Project
            <select
              value={filter === undefined ? "" : filter === null ? NO_PROJECT : (chosen?.slug ?? "")}
              onChange={(e) => setParams(e.target.value === "" ? {} : { project: e.target.value })}
            >
              <option value="">All projects</option>
              {choices.map((p) => (
                <option key={p.project_id} value={p.slug}>
                  {p.name}
                </option>
              ))}
              {hasUnassigned && <option value={NO_PROJECT}>No project</option>}
            </select>
          </label>
        </div>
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
