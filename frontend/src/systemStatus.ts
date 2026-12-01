import { ApiError, type Health, type MachineSummary } from "./api/client";
import type { AiStatus } from "./api/chat";
import { ago } from "./sessions";

/**
 * One line of the sidebar's "System status": a tone for the icon and colour,
 * and the word that says the same thing (status is never colour alone).
 */
export type Tone = "ok" | "warn" | "bad" | "unknown";
export type StatusLine = { tone: Tone; text: string };

// The worker writes its heartbeat row every 10 s; Docker's healthcheck calls
// a worker silent for 60 s dead. The same limit here, so the two agree.
export const WORKER_SILENT_AFTER_S = 60;

// The server's default staleness threshold (BEACON_STALE_AFTER_SECONDS),
// used until /api/health has answered with the configured one.
export const DEFAULT_STALE_AFTER_S = 900;

const CHECKING: StatusLine = { tone: "unknown", text: "checking" };
const UNKNOWN: StatusLine = { tone: "unknown", text: "unknown" };

/** A failed or pending query, as a status line. */
type Read<T> = { data: T | undefined; error: Error | null };

export function databaseLine({ data, error }: Read<Health>): StatusLine {
  if (data) return data.database === "ok" ? { tone: "ok", text: "ok" } : { tone: "bad", text: "unreachable" };
  // /api/health answers 503 exactly when it cannot reach the database. Any
  // other failure (backend down, proxy error) says nothing about the database.
  if (error instanceof ApiError && error.status === 503) return { tone: "bad", text: "unreachable" };
  return error ? UNKNOWN : CHECKING;
}

export function workerLine({ data, error }: Read<Health>, now: number): StatusLine {
  if (!data) return error ? UNKNOWN : CHECKING;
  const seen = data.worker_seen_at;
  if (!seen) return { tone: "bad", text: "never seen" };
  const silent = (now - Date.parse(seen)) / 1000 > WORKER_SILENT_AFTER_S;
  return { tone: silent ? "warn" : "ok", text: `${ago(seen, now)} ago` };
}

/**
 * Enrolled machines (not revoked) that reported within the staleness
 * threshold, out of all enrolled machines.
 */
export function machineCounts(
  machines: MachineSummary[],
  staleAfterSeconds: number,
  now: number,
): { reporting: number; total: number } {
  const enrolled = machines.filter((m) => !m.revoked_at);
  const reporting = enrolled.filter(
    (m) => m.last_seen_at && (now - Date.parse(m.last_seen_at)) / 1000 <= staleAfterSeconds,
  ).length;
  return { reporting, total: enrolled.length };
}

export function machinesLine(
  { data, error }: Read<MachineSummary[]>,
  staleAfterSeconds: number,
  now: number,
): StatusLine & { reporting: number; total: number } {
  if (!data) return { ...(error ? UNKNOWN : CHECKING), reporting: 0, total: 0 };
  const counts = machineCounts(data, staleAfterSeconds, now);
  if (counts.total === 0) return { tone: "unknown", text: "none", ...counts };
  const tone = counts.reporting === counts.total ? "ok" : counts.reporting === 0 ? "bad" : "warn";
  return { tone, text: `${counts.reporting} / ${counts.total}`, ...counts };
}

export function aiLine({ data, error }: Read<AiStatus>): StatusLine {
  if (!data) return error ? UNKNOWN : CHECKING;
  if (!data.configured) return { tone: "unknown", text: "off" };
  if (data.reachable === true) return { tone: "ok", text: "reachable" };
  if (data.reachable === false) return { tone: "bad", text: "unreachable" };
  // Configured, but the server has not probed it yet.
  return UNKNOWN;
}
