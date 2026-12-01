import { useMutation } from "@tanstack/react-query";
import { api, type TaskSummary } from "../api/client";
import { useSessions } from "../queries";
import { assignableSessions, tasksBySession, useRefreshTasks, useTasks } from "../tasks";
import { StatusPill } from "./StatusPill";

/**
 * Pick the session to lease a queued task to. Only live, non-stale sessions
 * on the task's machine and in its project are listed; one already holding a
 * task is shown but disabled (a session holds one task at a time).
 */
export function AssignDialog({ task, onClose }: { task: TaskSummary; onClose: () => void }) {
  const refresh = useRefreshTasks();
  const sessions = assignableSessions(task, useSessions().data ?? []);
  const held = tasksBySession(useTasks().data ?? []);
  const assign = useMutation({
    mutationFn: (sessionId: string) => api.assignTask(task.task_id, sessionId),
    onSuccess: async () => {
      await refresh();
      onClose();
    },
  });

  return (
    <div className="panel" role="dialog" aria-label={`Assign ${task.title}`}>
      <div className="bar">
        <h2 className="assign-title">Assign “{task.title}”</h2>
        <span className="spacer" />
        <button type="button" className="btn-ghost btn-sm" onClick={onClose}>
          Close
        </button>
      </div>
      {sessions.length === 0 ? (
        <p className="empty">
          No live session matches this task's machine and project. Start one, or edit the task.
        </p>
      ) : (
        <ul className="session-picks">
          {sessions.map((s) => {
            const holding = held.get(s.session_id);
            return (
              <li key={s.session_id}>
                <button
                  type="button"
                  className="btn-sm"
                  disabled={holding !== undefined || assign.isPending}
                  onClick={() => assign.mutate(s.session_id)}
                >
                  Assign
                </button>
                <StatusPill status={s.status} /> {s.machine} ·{" "}
                <span className="mono">{s.session_id}</span>
                {s.project && <> · {s.project}</>}
                {holding && <span className="hint"> holds “{holding.title}”</span>}
                {!holding && s.status === "idle" && (
                  <span className="hint">
                    {" "}
                    idle: the brief arrives at its next SessionStart or Stop
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {assign.error && <p role="alert">{assign.error.message}</p>}
    </div>
  );
}
