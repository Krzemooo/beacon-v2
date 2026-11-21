import type { SessionSummary } from "./api/client";

/** Newest activity first, the same order the backend returns. */
export function sortSessions(sessions: SessionSummary[]): SessionSummary[] {
  return [...sessions].sort((a, b) =>
    b.last_event_received_at.localeCompare(a.last_event_received_at),
  );
}

/** Replace the session with the same id (or add it), keeping the order. */
export function upsertSession(
  sessions: SessionSummary[],
  updated: SessionSummary,
): SessionSummary[] {
  const others = sessions.filter((s) => s.session_id !== updated.session_id);
  return sortSessions([...others, updated]);
}

/** "12 s", "4 min", "3 h", "2 d" since an ISO timestamp. */
export function ago(iso: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} d`;
}
