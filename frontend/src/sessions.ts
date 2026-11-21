import type { SessionSummary } from "./api/client";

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

/** "12 s", "4 min", "3 h", "2 d" since an ISO timestamp. */
export function ago(iso: string, now: number = Date.now()): string {
  const seconds = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} d`;
}
