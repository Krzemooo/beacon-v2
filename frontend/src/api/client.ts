import type { components } from "./schema";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type SessionSummary = components["schemas"]["SessionSummary"];
export type SessionStatus = SessionSummary["status"];
export type AuthState = components["schemas"]["AuthState"];
export type MachineSummary = components["schemas"]["MachineSummary"];
export type EnrollmentCreated = components["schemas"]["EnrollmentCreated"];

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    // FastAPI puts the reason in `detail`; fall back to the status line.
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // not JSON: keep the status line
    }
    throw new ApiError(response.status, detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  me: () => request<AuthState>("/api/auth/me"),
  login: (password: string) =>
    request<void>("/api/auth/login", { method: "POST", body: JSON.stringify({ password }) }),
  logout: () => request<void>("/api/auth/logout", { method: "POST" }),
  sessions: () => request<SessionSummary[]>("/api/sessions"),
  ack: (sessionId: string) =>
    request<SessionSummary>(`/api/sessions/${encodeURIComponent(sessionId)}/ack`, {
      method: "POST",
    }),
  machines: () => request<MachineSummary[]>("/api/machines"),
  enroll: () => request<EnrollmentCreated>("/api/enrollments", { method: "POST" }),
  revoke: (machineId: string) =>
    request<MachineSummary>(`/api/machines/${encodeURIComponent(machineId)}/revoke`, {
      method: "POST",
    }),
};
