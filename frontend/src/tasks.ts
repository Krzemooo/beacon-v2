import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SessionSummary, type TaskStatus, type TaskSummary } from "./api/client";

// ["tasks"] is the board; ["tasks", id] one task and ["tasks", id,
// "assignments"] its history. Invalidating ["tasks"] (what a `task` frame
// from the stream does) refreshes all of them at once.
export const tasksKey = ["tasks"] as const;
export const taskKey = (taskId: string) => ["tasks", taskId] as const;
export const taskAssignmentsKey = (taskId: string) => ["tasks", taskId, "assignments"] as const;

// Lease expiries and grant countdowns move with nothing happening, so the
// board is also re-read on an interval, like the sessions list.
const REFRESH_MS = 30_000;

export function useTasks() {
  return useQuery({ queryKey: tasksKey, queryFn: api.tasks, refetchInterval: REFRESH_MS });
}

export function useTask(taskId: string) {
  return useQuery({ queryKey: taskKey(taskId), queryFn: () => api.task(taskId) });
}

export function useTaskAssignments(taskId: string) {
  return useQuery({
    queryKey: taskAssignmentsKey(taskId),
    queryFn: () => api.taskAssignments(taskId),
  });
}

/** After any task write: the board, every open task and the audit log. */
export function useRefreshTasks() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: tasksKey }),
      queryClient.invalidateQueries({ queryKey: ["audit"] }),
    ]);
}

export type Column = "queued" | "in progress" | "review" | "closed";
export const COLUMNS: Column[] = ["queued", "in progress", "review", "closed"];

export function columnOf(status: TaskStatus): Column {
  switch (status) {
    case "queued":
      return "queued";
    case "assigned":
    case "in_progress":
    case "blocked":
      return "in progress";
    case "review":
      return "review";
    default:
      return "closed";
  }
}

export const HELD: ReadonlySet<TaskStatus> = new Set(["assigned", "in_progress", "blocked"]);

// The same table as backend/src/beacon/domain/tasks.py, so the detail page
// offers only moves the server accepts (it re-checks every one anyway).
// "assigned" is left out: assigning goes through the Assign dialog.
export const MOVES: Record<TaskStatus, TaskStatus[]> = {
  queued: ["cancelled"],
  assigned: ["in_progress", "blocked", "review", "queued", "failed", "cancelled"],
  in_progress: ["blocked", "review", "done", "queued", "failed", "cancelled"],
  blocked: ["in_progress", "review", "queued", "failed", "cancelled"],
  review: ["done", "queued", "failed", "cancelled"],
  done: [],
  failed: ["queued", "cancelled"],
  cancelled: [],
};

/** "in_progress" -> "in progress". */
export function statusLabel(status: TaskStatus): string {
  return status.replace("_", " ");
}

// Mirrors backend/src/beacon/board/grants.py: one exact tool name, no
// patterns, no "allow everything". The server checks again.
const TOOL_NAME = /^[A-Za-z][A-Za-z0-9_-]{0,127}$/;
const BLANKET = new Set(["*", "all", "any", "everything"]);

/** Why `name` cannot be a permitted tool, or null when it can. */
export function toolProblem(name: string): string | null {
  if (BLANKET.has(name.trim().toLowerCase()))
    return `"${name}" is not a tool: name the tools this task needs`;
  if (!TOOL_NAME.test(name)) return `"${name}" is not a tool name (no patterns or spaces)`;
  return null;
}

/** "4:05" until `iso`, or "expired". */
export function countdown(iso: string, now: number = Date.now()): string {
  const seconds = Math.floor((new Date(iso).getTime() - now) / 1000);
  if (seconds <= 0) return "expired";
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

/**
 * Sessions a task may be assigned to: live, not stale, on the task's
 * machine and in its project (when the task names them). The server checks
 * the same rules.
 */
export function assignableSessions(
  task: Pick<TaskSummary, "machine" | "project_id">,
  sessions: SessionSummary[],
): SessionSummary[] {
  return sessions.filter(
    (s) =>
      s.status !== "done" &&
      !s.stale &&
      (task.machine === null || s.machine === task.machine) &&
      (task.project_id === null || s.project_id === task.project_id),
  );
}

/** session_id -> the task it holds, from the board's live leases. */
export function tasksBySession(tasks: TaskSummary[]): Map<string, TaskSummary> {
  const held = new Map<string, TaskSummary>();
  for (const task of tasks) {
    if (task.assignment) held.set(task.assignment.session_id, task);
  }
  return held;
}
