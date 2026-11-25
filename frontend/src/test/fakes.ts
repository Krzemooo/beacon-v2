import { vi } from "vitest";
import type { SessionSummary } from "../api/client";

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
    first_seen_at: "2026-11-21T12:00:00Z",
    last_event_at: "2026-11-21T12:00:00Z",
    last_event_received_at: "2026-11-21T12:00:00Z",
    project_id: null,
    git_remote: null,
    git_branch: null,
    git_head: null,
    acked_at: null,
    stale: false,
    alerting: false,
    ...overrides,
  };
}
