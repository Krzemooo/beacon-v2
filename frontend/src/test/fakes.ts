import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createElement } from "react";
import { createMemoryRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { vi } from "vitest";
import type {
  Assignment,
  Health,
  MachineSummary,
  Project,
  SessionSummary,
  SessionMessage,
  TaskDetail,
} from "../api/client";
import type { LedgerEntry } from "../api/ledger";
import type { KnowledgeInventory, MemoryChunk } from "../api/kb";
import type { LlmCall, LlmCallDetail, LlmStatus } from "../api/llm";
import { panelRoutes } from "../routes";

/** Stand-in for the browser's EventSource, which jsdom does not provide. */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onerror: (() => void) | null = null;
  closed = false;
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close() {
    this.closed = true;
  }
  /** Deliver a server-sent event to the listeners. */
  emit(type: string, data: unknown) {
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }
  static latest(): FakeEventSource {
    const latest = FakeEventSource.instances.at(-1);
    if (!latest) throw new Error("no EventSource was opened");
    return latest;
  }
}

type Handler = (init?: RequestInit) => Response | Promise<Response>;

/** Stub fetch with one handler per "METHOD /path". Unknown routes are 404. */
export function routeFetch(routes: Record<string, Handler>) {
  const fetchMock = vi.fn((input: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${input}`;
    const handler = routes[key];
    return Promise.resolve(handler ? handler(init) : json(404, { detail: `no route ${key}` }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export function json(status: number, body: unknown): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), { status });
}

export function session(overrides: Partial<SessionSummary> = {}): SessionSummary {
  return {
    session_id: "s1",
    machine: "mac-mini",
    tool: "claude-code",
    project: "beacon",
    cwd: "/home/dev/beacon",
    status: "working",
    last_message: "running the tests",
    last_turn_kind: null,
    last_turn_message: null,
    last_turn_at: null,
    first_seen_at: "2026-11-21T12:00:00Z",
    last_event_at: "2026-11-21T12:00:00Z",
    last_event_received_at: "2026-11-21T12:00:00Z",
    project_id: "p1",
    git_remote: null,
    git_branch: null,
    git_head: null,
    acked_at: null,
    stale: false,
    alerting: false,
    started_by_beacon: false,
    ...overrides,
  };
}

/**
 * Render the panel (layout and routes) at `path`, with a fresh query cache
 * (no retries, so a failing request fails at once) and an in-memory router.
 */
export function renderWithProviders(
  path: string,
  { onLoggedOut = () => {} }: { onLoggedOut?: () => void } = {},
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const router = createMemoryRouter(panelRoutes(onLoggedOut), {
    initialEntries: [path],
  });
  const view = render(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(RouterProvider, { router }),
    ),
  );
  return { ...view, queryClient, router };
}

export function task(overrides: Partial<TaskDetail> = {}): TaskDetail {
  return {
    task_id: "t1",
    title: "Fix the flaky test",
    project_id: null,
    machine: null,
    status: "queued",
    priority: 0,
    depends_on: null,
    attempts: 0,
    max_attempts: 3,
    permitted_tools: null,
    created_at: "2026-11-21T12:00:00Z",
    updated_at: "2026-11-21T12:00:00Z",
    created_by_kind: "human",
    created_by_id: "owner",
    assignment: null,
    brief: "Find out why test_x fails.",
    acceptance: null,
    result: null,
    grants: [],
    repo: null,
    base_branch: null,
    work_branch: null,
    pr_number: null,
    pr_url: null,
    pr_state: null,
    pr_head_sha: null,
    ...overrides,
  };
}

export function lease(overrides: Partial<Assignment> = {}): Assignment {
  return {
    assignment_id: "a1",
    task_id: "t1",
    session_id: "s1",
    machine: "mac-mini",
    claimed_at: "2026-11-21T12:00:00Z",
    delivered_at: null,
    released_at: null,
    outcome: null,
    lease_expires_at: "2026-11-21T12:15:00Z",
    brief_pending: true,
    ...overrides,
  };
}

export function machine(overrides: Partial<MachineSummary> = {}): MachineSummary {
  return {
    machine_id: "m1",
    name: "studio",
    hostname: "studio.local",
    enrolled_at: "2026-11-21T10:00:00Z",
    last_seen_at: null,
    revoked_at: null,
    audience: "cloud",
    agent: { enabled: false, available: true, state: "not_installed" },
    ...overrides,
  };
}

/** GET /api/health of a healthy backend whose worker was never seen. */
export function health(overrides: Partial<Health> = {}): Health {
  return {
    status: "ok",
    database: "ok",
    version: "2.0.0.dev0",
    worker_seen_at: null,
    stale_after_seconds: 900,
    ...overrides,
  };
}

export function project(overrides: Partial<Project> = {}): Project {
  return {
    project_id: "p1",
    slug: "demo",
    name: "Demo",
    kb_path: null,
    created_at: "2026-11-21T12:00:00Z",
    archived_at: null,
    stale_after_seconds: null,
    review_guidelines: null,
    repos: [],
    session_count: 0,
    ...overrides,
  };
}

export function ledgerEntry(overrides: Partial<LedgerEntry> = {}): LedgerEntry {
  return {
    specversion: "1.0",
    id: "01JAAAAAAAAAAAAAAAAAAAAAAA",
    seq: 1,
    project: "demo",
    type: "finding",
    subject: null,
    status: null,
    summary: "The cache key ignores the locale",
    body: [],
    supersedes: [],
    refs: [],
    derived_from: [],
    answers: null,
    covers_until_seq: null,
    confidence: null,
    valid_from: null,
    valid_until: null,
    git: null,
    visibility: "shared",
    source: "beacon://machines/m1/sessions/s1",
    provenance: {
      actor_kind: "session",
      machine: "mac-mini",
      machine_id: "m1",
      agent: "claude-code",
      model: null,
      session: "s1",
      trust: "agent",
      time: "2026-11-21T12:00:00Z",
    },
    expires_at: null,
    retracted: false,
    quarantined: false,
    ...overrides,
  };
}

/** GET /api/llm/status of a reachable Phoenix project. */
export function llmStatus(overrides: Partial<LlmStatus> = {}): LlmStatus {
  return {
    configured: true,
    reachable: true,
    detail: null,
    project: "beacon-demo",
    browse_url: null,
    ...overrides,
  };
}

export function llmCall(overrides: Partial<LlmCall> = {}): LlmCall {
  return {
    span_id: "00f067aa0ba902b7",
    trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
    started_at: "2026-11-21T12:00:00Z",
    duration_ms: 1234,
    model: "orchestrator",
    upstream_model: "provider/model-large",
    status: "ok",
    finish_reason: "stop",
    prompt_tokens: 1200,
    completion_tokens: 85,
    total_tokens: 1285,
    caller: "192.0.2.10",
    route: "/v1/chat/completions",
    content_captured: true,
    url: null,
    ...overrides,
  };
}

export function llmCallDetail(overrides: Partial<LlmCallDetail> = {}): LlmCallDetail {
  return {
    ...llmCall(),
    input: [{ role: "user", text: "Say hello", truncated: false }],
    output: [{ role: "assistant", text: "Hello!", truncated: false }],
    ...overrides,
  };
}

export function sessionMessage(overrides: Partial<SessionMessage> = {}): SessionMessage {
  return {
    message_id: "m1",
    session_id: "s1",
    text: "Use the staging database.",
    status: "pending",
    created_at: "2026-11-21T12:00:00Z",
    delivered_at: null,
    expires_at: "2026-11-21T13:00:00Z",
    created_by: "owner",
    ...overrides,
  };
}

/** A project with nothing kept yet (every count zero, embeddings on). */
export function knowledgeInventory(
  overrides: Partial<KnowledgeInventory> = {},
): KnowledgeInventory {
  return {
    embedding_enabled: true,
    sessions: { total: 0, last_seen_at: null },
    tasks: { by_status: {} },
    ledger: { by_visibility: {}, retracted: 0 },
    kb_pages: { shared: 0, not_shared: 0 },
    memory: [],
    memory_without_project: 0,
    ...overrides,
  };
}

export function memoryChunk(overrides: Partial<MemoryChunk> = {}): MemoryChunk {
  return {
    id: 30,
    kind: "transcript_window",
    source_id: "ev-1",
    chunk_no: 0,
    session_id: "s1",
    visibility: null,
    source_at: "2026-11-28T11:00:00Z",
    embedded: true,
    preview: "ran the migrations",
    excluded: [],
    ...overrides,
  };
}
