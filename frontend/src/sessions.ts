import type { MachineSummary, SessionStatus, SessionSummary, TaskSummary } from "./api/client";
import { columnOf } from "./tasks";

/** Newest activity first, the same order the backend returns. */
export function sortSessions(sessions: SessionSummary[]): SessionSummary[] {
  return [...sessions].sort((a, b) =>
    b.last_event_received_at.localeCompare(a.last_event_received_at),
  );
}

/**
 * Replace the session with the same id, or add it.
 *
 * Normally the list is re-sorted, so the session with the newest activity
 * moves to the top. With `inPlace` (the pointer is over the table) an
 * existing row is updated where it is and a new one goes on top, so a row
 * never moves away from under a click.
 */
export function upsertSession(
  sessions: SessionSummary[],
  updated: SessionSummary,
  { inPlace = false }: { inPlace?: boolean } = {},
): SessionSummary[] {
  const index = sessions.findIndex((s) => s.session_id === updated.session_id);
  if (!inPlace) {
    const others = sessions.filter((s) => s.session_id !== updated.session_id);
    return sortSessions([...others, updated]);
  }
  if (index === -1) return [updated, ...sessions];
  return sessions.map((s, i) => (i === index ? updated : s));
}

/** "12 s", "4 min", "3 h", "2 d" for a number of seconds. */
export function span(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} d`;
}

/** "12 s", "4 min", "3 h", "2 d" since an ISO timestamp. */
export function ago(iso: string, now: number = Date.now()): string {
  return span(Math.max(0, Math.round((now - Date.parse(iso)) / 1000)));
}

// --- the summary strip -------------------------------------------------------

/** The statuses in the order the strip and its legend show them. */
export const STATUS_ORDER: SessionStatus[] = ["working", "idle", "waiting", "error", "done"];

export function countByStatus(sessions: SessionSummary[]): Record<SessionStatus, number> {
  const counts: Record<SessionStatus, number> = { working: 0, idle: 0, waiting: 0, error: 0, done: 0 };
  for (const s of sessions) counts[s.status] += 1;
  return counts;
}

/**
 * The sessions that need a human: the server's `alerting` flag (waiting, error
 * or done, not acknowledged since the last event), longest wait first. The
 * wait is measured from Beacon's receive time, like `stale`.
 */
export function needsYou(sessions: SessionSummary[]): SessionSummary[] {
  return sessions
    .filter((s) => s.alerting)
    .sort((a, b) => Date.parse(a.last_event_received_at) - Date.parse(b.last_event_received_at));
}

/** The sessions that stopped reporting (the server's `stale` flag), and the machines they run on. */
export function staleSummary(sessions: SessionSummary[]): { count: number; machines: string[] } {
  const stale = sessions.filter((s) => s.stale);
  return { count: stale.length, machines: [...new Set(stale.map((s) => s.machine))].sort() };
}

/**
 * Tasks by where they are on the board. `inProgress` is the board's whole
 * "in progress" column (assigned, in progress and blocked); `blocked` is the
 * part of it that is stuck.
 */
export function tasksInFlight(tasks: TaskSummary[]): {
  inProgress: number;
  blocked: number;
  review: number;
  queued: number;
} {
  return {
    inProgress: tasks.filter((t) => columnOf(t.status) === "in progress").length,
    blocked: tasks.filter((t) => t.status === "blocked").length,
    review: tasks.filter((t) => t.status === "review").length,
    queued: tasks.filter((t) => t.status === "queued").length,
  };
}

/**
 * The enrolled machine that has been quiet longest (the sidebar's count of
 * reporting machines is `machineCounts`). One never seen is the quietest.
 */
export function quietestMachine(
  machines: MachineSummary[],
): { name: string; lastSeenAt: string | null } | null {
  const since = (m: MachineSummary) => (m.last_seen_at ? Date.parse(m.last_seen_at) : -Infinity);
  const quiet = machines
    .filter((m) => !m.revoked_at)
    .reduce<MachineSummary | null>((worst, m) => (worst === null || since(m) < since(worst) ? m : worst), null);
  return quiet && { name: quiet.name, lastSeenAt: quiet.last_seen_at };
}

// --- one line of a session's last message ------------------------------------

// The tools the reporter puts in front of a message ("Bash: rm -rf x"). A
// closed list, not "any word and a colon", so a prompt that happens to start
// "Note: ..." is not mistaken for a tool. MCP tools are "mcp__server__tool".
const TOOL_MESSAGE =
  /^(Bash|Read|Edit|MultiEdit|Write|NotebookEdit|Grep|Glob|WebSearch|WebFetch|Task|Agent|TodoWrite|mcp__[A-Za-z0-9_-]+)(?:: ([\s\S]*))?$/;

const WANTS: Record<string, string> = {
  Bash: "wants to run",
  Read: "wants to read",
  Edit: "wants to edit",
  MultiEdit: "wants to edit",
  Write: "wants to edit",
  NotebookEdit: "wants to edit",
};

/** What the panel shows for a session's last message (see `describeMessage`). */
export type MessageParts = {
  /** Small uppercase label for a message that is not a tool call: NOTICE, FINISHED, ENDED, FAILED. */
  kicker: string | null;
  /** The tool the message is about, for the tool chip. */
  tool: string | null;
  /** A phrase in the status colour in front of the text: "wants to run", "failed". */
  verb: string | null;
  /** The message itself, without the tool name. */
  text: string;
  /** True when the text is a command or a path (set in monospace). */
  mono: boolean;
  /** True when the text is the model's own words (shown in quotes). */
  quote: boolean;
};

/**
 * Read a session's last message and status as the reporter wrote them
 * (`build_message` in reporter/beacon_reporter.py): a tool call is
 * "Tool: detail", a Notification is free text, a Stop is the assistant's last
 * words, a SessionEnd has none. The status says which hook it was.
 */
export function describeMessage(status: SessionStatus, message: string | null): MessageParts {
  const text = message?.trim() ?? "";
  const tool = TOOL_MESSAGE.exec(text);
  if (tool) {
    const verb = status === "waiting" ? (WANTS[tool[1]] ?? "wants to use") : status === "error" ? "failed" : null;
    return { kicker: null, tool: tool[1], verb, text: tool[2] ?? "", mono: true, quote: false };
  }
  const prose = { tool: null, verb: null, mono: false, quote: false };
  switch (status) {
    case "waiting":
      return { ...prose, kicker: "Notice", text };
    case "error":
      return { ...prose, kicker: "Failed", text };
    case "idle":
      return { ...prose, kicker: text ? "Finished" : null, text, quote: text !== "" };
    case "done":
      return { ...prose, kicker: "Ended", text: text || "session closed" };
    default:
      return { ...prose, kicker: null, text };
  }
}
