import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  api,
  type Assignment,
  type SessionSummary,
  type TaskStatus,
  type TaskSummary,
} from "./api/client";
import { ago } from "./sessions";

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

/** The board's four columns (lanes), left to right. */
export type Column = "queued" | "in progress" | "review" | "closed";

// One entry per TaskStatus: the compiler refuses a status without a column.
const COLUMN_OF: Record<TaskStatus, Column> = {
  queued: "queued",
  assigned: "in progress",
  in_progress: "in progress",
  blocked: "in progress",
  review: "review",
  done: "closed",
  failed: "closed",
  cancelled: "closed",
};

export const LANES: { id: Column; title: string; subtitle: string; empty: string }[] = [
  { id: "queued", title: "Queued", subtitle: "Waiting for a session", empty: "Nothing is waiting." },
  {
    id: "in progress",
    title: "In progress",
    subtitle: "One session each",
    empty: "No session holds a task.",
  },
  {
    id: "review",
    title: "Review",
    subtitle: "A session says done: judge it",
    empty: "Nothing to judge.",
  },
  {
    id: "closed",
    title: "Closed",
    subtitle: "Done, failed or cancelled",
    empty: "Nothing closed yet.",
  },
];

export function columnOf(status: TaskStatus): Column {
  return COLUMN_OF[status];
}

/**
 * The board's tasks by lane. The server sends them in its order (live work by
 * priority then oldest first, finished work newest first); grouping keeps that
 * order inside each lane.
 */
export function groupByLane(tasks: TaskSummary[]): Record<Column, TaskSummary[]> {
  const lanes: Record<Column, TaskSummary[]> = {
    queued: [],
    "in progress": [],
    review: [],
    closed: [],
  };
  for (const task of tasks) lanes[columnOf(task.status)].push(task);
  return lanes;
}

/** The URL value of the "tasks without a project" filter; no slug can look like it. */
export const NO_PROJECT = "_none";

/**
 * The tasks of one project (`projectId`), of none (`null`), or all of them
 * (`undefined`). Order is kept.
 */
export function filterByProject(
  tasks: TaskSummary[],
  projectId: string | null | undefined,
): TaskSummary[] {
  return projectId === undefined ? tasks : tasks.filter((t) => t.project_id === projectId);
}

/** Closed tasks shown before "Show N older". */
export const CLOSED_VISIBLE = 3;

/** "7 done · 1 failed · 1 cancelled": how the given closed tasks ended (zero counts are left out). */
export function closedSummary(closed: TaskSummary[]): string {
  const count = (status: TaskStatus) => closed.filter((t) => t.status === status).length;
  return (["done", "failed", "cancelled"] as const)
    .map((status) => [status, count(status)] as const)
    .filter(([, n]) => n > 0)
    .map(([status, n]) => `${n} ${status}`)
    .join(" · ");
}

/**
 * The task a queued task waits for (its `depends_on`), or null when it waits
 * for nothing: no dependency, not queued, or the dependency is already done.
 * `title` is null when the dependency is not on the board (the list is capped).
 */
export function waitingOn(
  task: TaskSummary,
  byId: ReadonlyMap<string, TaskSummary>,
): { id: string; title: string | null } | null {
  if (task.status !== "queued" || task.depends_on === null) return null;
  const dependency = byId.get(task.depends_on);
  if (dependency?.status === "done") return null;
  return { id: task.depends_on, title: dependency?.title ?? null };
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

/** A clock that ticks every `ms`, for countdowns; the timer stops with the component. */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(timer);
  }, [ms]);
  return now;
}

/**
 * How much of its lease a session has left, 0 to 1, or null when it cannot
 * be told. The server sends only the expiry, which is the later of the claim
 * and the session's last event plus the staleness threshold; so the whole
 * span (the threshold) is that expiry minus the same later instant.
 */
export function leaseFraction(
  lease: Pick<Assignment, "claimed_at" | "lease_expires_at">,
  lastEventAt: string | undefined,
  now: number = Date.now(),
): number | null {
  if (lease.lease_expires_at === null || lastEventAt === undefined) return null;
  const expires = Date.parse(lease.lease_expires_at);
  const start = Math.max(Date.parse(lease.claimed_at), Date.parse(lastEventAt));
  const span = expires - start;
  if (span <= 0) return null;
  return Math.min(1, Math.max(0, (expires - now) / span));
}

/** "4f1c…a2": enough of a session id to tell sessions apart on a card. */
export function shortId(id: string): string {
  return id.length <= 8 ? id : `${id.slice(0, 4)}…${id.slice(-2)}`;
}

/** "Closed 2 h ago", "Closed yesterday". */
export function closedLabel(updatedAt: string, now: number = Date.now()): string {
  const days = Math.floor((now - Date.parse(updatedAt)) / 86_400_000);
  if (days === 1) return "Closed yesterday";
  return `Closed ${ago(updatedAt, now)} ago`;
}
