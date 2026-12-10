import type { components } from "./schema";

// Types generated from the backend's OpenAPI schema (`npm run api:types`).
export type SessionSummary = components["schemas"]["SessionSummary"];
export type SessionDetail = components["schemas"]["SessionDetail"];
export type SessionEvent = components["schemas"]["EventSummary"];
export type SessionStatus = SessionSummary["status"];
export type SessionMessage = components["schemas"]["SessionMessage"];
export type MessageStatus = components["schemas"]["MessageStatus"];
export type AuthState = components["schemas"]["AuthState"];
export type MachineSummary = components["schemas"]["MachineSummary"];
// Which ledger entries a machine's agents read: chosen by the operator, never by the machine.
export type MachineAudience = MachineSummary["audience"];
export type EnrollmentCreated = components["schemas"]["EnrollmentCreated"];
export type Project = components["schemas"]["ProjectOut"];
export type UnassignedRepo = components["schemas"]["UnassignedRepo"];
export type AuditRow = components["schemas"]["AuditRow"];
export type TaskSummary = components["schemas"]["TaskSummary"];
export type TaskDetail = components["schemas"]["TaskDetail"];
export type TaskStatus = components["schemas"]["TaskStatus"];
export type TaskSpec = components["schemas"]["TaskSpec"];
export type TaskPatch = components["schemas"]["TaskPatch"];
export type Assignment = components["schemas"]["AssignmentOut"];
export type Grant = components["schemas"]["GrantOut"];
export type ReviewPage = components["schemas"]["ReviewPageOut"];
export type ReviewFile = components["schemas"]["FileOut"];
export type ReviewComment = components["schemas"]["CommentOut"];
export type CodeReview = components["schemas"]["ReviewOut"];
export type ReviewRun = components["schemas"]["RunOut"];
export type ReviewEvent = components["schemas"]["ReviewEvent"];
export type CommentSide = components["schemas"]["CommentSide"];
export type DraftIn = components["schemas"]["DraftIn"];
export type SubmitIn = components["schemas"]["SubmitIn"];
export type ConsultIn = components["schemas"]["ConsultIn"];
export type ConsultOut = components["schemas"]["ConsultOut"];
export type Health = components["schemas"]["HealthResponse"];

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await send(path, init);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/** The response as text, for the plain-text endpoints (the ledger digest). */
export async function requestText(path: string, init?: RequestInit): Promise<string> {
  return (await send(path, init)).text();
}

async function send(path: string, init?: RequestInit): Promise<Response> {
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
  return response;
}

export const api = {
  // A 503 (database unreachable) arrives as an ApiError like any other failure.
  health: () => request<Health>("/api/health"),
  me: () => request<AuthState>("/api/auth/me"),
  login: (password: string) =>
    request<void>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  logout: () => request<void>("/api/auth/logout", { method: "POST" }),
  sessions: () => request<SessionSummary[]>("/api/sessions"),
  session: (sessionId: string) =>
    request<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}`),
  projectSessions: (slug: string) =>
    request<SessionSummary[]>(`/api/sessions?project=${encodeURIComponent(slug)}`),
  // `seen` is the last_event_received_at the panel displayed: the server
  // silences only events up to it, never one that arrived meanwhile.
  ack: (sessionId: string, seen: string) =>
    request<SessionSummary>(`/api/sessions/${encodeURIComponent(sessionId)}/ack`, {
      method: "POST",
      body: JSON.stringify({ seen_event_received_at: seen }),
    }),
  // A reply from the operator to a session; it reaches the session with a later hook.
  sessionMessages: (sessionId: string) =>
    request<SessionMessage[]>(`/api/sessions/${encodeURIComponent(sessionId)}/messages`),
  sendSessionMessage: (sessionId: string, text: string) =>
    request<SessionMessage>(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  cancelSessionMessage: (sessionId: string, messageId: string) =>
    request<SessionMessage>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/cancel`,
      { method: "POST" },
    ),
  machines: () => request<MachineSummary[]>("/api/machines"),
  // `baseUrl` is only sent when the user typed one; the server then builds the command for it.
  enroll: (audience: MachineAudience, baseUrl?: string) =>
    request<EnrollmentCreated>("/api/enrollments", {
      method: "POST",
      body: JSON.stringify(baseUrl ? { audience, base_url: baseUrl } : { audience }),
    }),
  revoke: (machineId: string) =>
    request<MachineSummary>(`/api/machines/${encodeURIComponent(machineId)}/revoke`, {
      method: "POST",
    }),
  setMachineAudience: (machineId: string, audience: MachineAudience) =>
    request<MachineSummary>(`/api/machines/${encodeURIComponent(machineId)}`, {
      method: "PATCH",
      body: JSON.stringify({ audience }),
    }),
  projects: () => request<Project[]>("/api/projects"),
  project: (slug: string) => request<Project>(`/api/projects/${encodeURIComponent(slug)}`),
  createProject: (body: { slug: string; name: string; kb_path?: string }) =>
    request<Project>("/api/projects", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  // Only the fields present change; `kb_path: null` clears the path.
  updateProject: (
    slug: string,
    body: { name?: string; kb_path?: string | null; review_guidelines?: string | null },
  ) =>
    request<Project>(`/api/projects/${encodeURIComponent(slug)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  archiveProject: (slug: string) =>
    request<Project>(`/api/projects/${encodeURIComponent(slug)}/archive`, {
      method: "POST",
    }),
  unarchiveProject: (slug: string) =>
    request<Project>(`/api/projects/${encodeURIComponent(slug)}/unarchive`, {
      method: "POST",
    }),
  deleteProject: (slug: string) =>
    request<void>(`/api/projects/${encodeURIComponent(slug)}?confirm=${encodeURIComponent(slug)}`, {
      method: "DELETE",
    }),
  addRepo: (slug: string, remoteUrl: string) =>
    request<Project>(`/api/projects/${encodeURIComponent(slug)}/repos`, {
      method: "POST",
      body: JSON.stringify({ remote_url: remoteUrl }),
    }),
  removeRepo: (slug: string, remote: string) =>
    request<Project>(
      `/api/projects/${encodeURIComponent(slug)}/repos?remote=${encodeURIComponent(remote)}`,
      { method: "DELETE" },
    ),
  unassignedRepos: () => request<UnassignedRepo[]>("/api/repos/unassigned"),
  tasks: () => request<TaskSummary[]>("/api/tasks"),
  task: (taskId: string) => request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}`),
  taskAssignments: (taskId: string) =>
    request<Assignment[]>(`/api/tasks/${encodeURIComponent(taskId)}/assignments`),
  createTask: (body: TaskSpec) =>
    request<TaskDetail>("/api/tasks", { method: "POST", body: JSON.stringify(body) }),
  // Only the fields present change; `null` clears an optional one.
  updateTask: (taskId: string, body: TaskPatch) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  setTaskStatus: (taskId: string, status: TaskStatus, result?: string) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}/status`, {
      method: "POST",
      body: JSON.stringify(result === undefined ? { status } : { status, result }),
    }),
  assignTask: (taskId: string, sessionId: string) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}/assign`, {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId }),
    }),
  releaseTask: (taskId: string) =>
    request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}/release`, { method: "POST" }),
  grantTool: (taskId: string, tool: string) =>
    request<Grant>(`/api/tasks/${encodeURIComponent(taskId)}/grants`, {
      method: "POST",
      body: JSON.stringify({ tool }),
    }),
  revokeGrant: (taskId: string, grantId: string) =>
    request<void>(
      `/api/tasks/${encodeURIComponent(taskId)}/grants/${encodeURIComponent(grantId)}`,
      { method: "DELETE" },
    ),
  // The pull request's files and diff are read from GitHub on every call.
  review: (taskId: string) => request<ReviewPage>(`/api/tasks/${encodeURIComponent(taskId)}/review`),
  addComment: (taskId: string, body: DraftIn) =>
    request<ReviewComment>(`/api/tasks/${encodeURIComponent(taskId)}/review/comments`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  editComment: (taskId: string, commentId: string, body: string) =>
    request<ReviewComment>(
      `/api/tasks/${encodeURIComponent(taskId)}/review/comments/${encodeURIComponent(commentId)}`,
      { method: "PATCH", body: JSON.stringify({ body }) },
    ),
  discardComment: (taskId: string, commentId: string) =>
    request<void>(
      `/api/tasks/${encodeURIComponent(taskId)}/review/comments/${encodeURIComponent(commentId)}`,
      { method: "DELETE" },
    ),
  submitReview: (taskId: string, body: SubmitIn) =>
    request<CodeReview>(`/api/tasks/${encodeURIComponent(taskId)}/review/submit`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  consult: (taskId: string, body: ConsultIn) =>
    request<ConsultOut>(`/api/tasks/${encodeURIComponent(taskId)}/review/consult`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  runModelReview: (taskId: string) =>
    request<ReviewRun>(`/api/tasks/${encodeURIComponent(taskId)}/review/model-run`, {
      method: "POST",
    }),
  audit: (beforeId?: number) =>
    request<AuditRow[]>(
      `/api/audit?limit=${AUDIT_PAGE}${beforeId ? `&before_id=${beforeId}` : ""}`,
    ),
};

export const AUDIT_PAGE = 50;
