import {
  ago,
  applySessionUpdate,
  countByStatus,
  describeMessage,
  needsYou,
  quietestMachine,
  shownMessage,
  sortSessions,
  span,
  staleSummary,
  tasksInFlight,
  upsertSession,
} from "./sessions";
import { machine, session, task } from "./test/fakes";

test("newest activity first", () => {
  const old = session({ session_id: "old", last_event_received_at: "2026-11-21T10:00:00Z" });
  const recent = session({ session_id: "new", last_event_received_at: "2026-11-21T11:00:00Z" });
  expect(sortSessions([old, recent]).map((s) => s.session_id)).toEqual(["new", "old"]);
});

test("upsert replaces by id and moves the session to the top", () => {
  const a = session({ session_id: "a", last_event_received_at: "2026-11-21T10:00:00Z" });
  const b = session({ session_id: "b", last_event_received_at: "2026-11-21T11:00:00Z" });
  const aAgain = { ...a, status: "waiting" as const, last_event_received_at: "2026-11-21T12:00:00Z" };

  const result = upsertSession([b, a], aAgain);
  expect(result.map((s) => [s.session_id, s.status])).toEqual([
    ["a", "waiting"],
    ["b", "working"],
  ]);
});

test("upsert adds a new session", () => {
  expect(upsertSession([], session())).toHaveLength(1);
});

test("a session update without a project removes the session from the list", () => {
  const a = session({ session_id: "a" });
  const b = session({ session_id: "b" });

  const result = applySessionUpdate([a, b], { ...a, project_id: null });
  expect(result.map((s) => s.session_id)).toEqual(["b"]);
  // an unlinked session that was never listed does not appear
  expect(applySessionUpdate([b], { ...a, project_id: null })).toEqual([b]);
});

test("a session update with a project upserts like before", () => {
  const a = session({ session_id: "a", last_event_received_at: "2026-11-21T10:00:00Z" });
  const aNewer = { ...a, status: "waiting" as const, last_event_received_at: "2026-11-21T12:00:00Z" };

  expect(applySessionUpdate([a], aNewer).map((s) => s.status)).toEqual(["waiting"]);
  expect(applySessionUpdate([], a)).toHaveLength(1);
});

test("ago is short and human", () => {
  const now = Date.parse("2026-11-21T12:00:00Z");
  expect(ago("2026-11-21T11:59:48Z", now)).toBe("12 s");
  expect(ago("2026-11-21T11:56:00Z", now)).toBe("4 min");
  expect(ago("2026-11-21T09:00:00Z", now)).toBe("3 h");
  expect(ago("2026-11-19T12:00:00Z", now)).toBe("2 d");
  expect(ago("2026-11-21T12:00:05Z", now)).toBe("0 s"); // clock skew, never negative
});

test("in place, an update keeps its row and a new session goes on top", () => {
  const a = session({ session_id: "a", last_event_received_at: "2026-11-21T11:00:00Z" });
  const b = session({ session_id: "b", last_event_received_at: "2026-11-21T10:00:00Z" });
  const bNewer = { ...b, status: "waiting" as const, last_event_received_at: "2026-11-21T12:00:00Z" };
  const c = session({ session_id: "c", last_event_received_at: "2026-11-21T12:30:00Z" });

  const updated = upsertSession([a, b], bNewer, { inPlace: true });
  expect(updated.map((s) => [s.session_id, s.status])).toEqual([
    ["a", "working"],
    ["b", "waiting"],
  ]);
  expect(upsertSession(updated, c, { inPlace: true }).map((s) => s.session_id)).toEqual([
    "c",
    "a",
    "b",
  ]);
});

test("span is the same short form as ago, for a number of seconds", () => {
  expect([span(5), span(900), span(10_800), span(172_800)]).toEqual(["5 s", "15 min", "3 h", "2 d"]);
});

test("sessions are counted per status, every status present", () => {
  const counts = countByStatus([
    session({ status: "working" }),
    session({ status: "working" }),
    session({ status: "error" }),
  ]);
  expect(counts).toEqual({ working: 2, idle: 0, waiting: 0, error: 1, done: 0 });
});

test("needs you is the alerting sessions, longest wait first", () => {
  const recent = session({ session_id: "recent", alerting: true, last_event_received_at: "2026-11-21T12:10:00Z" });
  const quiet = session({ session_id: "quiet", alerting: false, status: "waiting" });
  const long = session({ session_id: "long", alerting: true, last_event_received_at: "2026-11-21T12:00:00Z" });

  expect(needsYou([recent, quiet, long]).map((s) => s.session_id)).toEqual(["long", "recent"]);
});

test("stale counts the server's stale flag and names each machine once", () => {
  const summary = staleSummary([
    session({ stale: true, machine: "edge-box" }),
    session({ stale: true, machine: "edge-box" }),
    session({ stale: true, machine: "build-box" }),
    session({ stale: false, machine: "mac-mini" }),
  ]);
  expect(summary).toEqual({ count: 3, machines: ["build-box", "edge-box"] });
});

test("tasks in flight follow the board's columns", () => {
  const flight = tasksInFlight([
    task({ status: "assigned" }),
    task({ status: "in_progress" }),
    task({ status: "blocked" }),
    task({ status: "review" }),
    task({ status: "queued" }),
    task({ status: "queued" }),
    task({ status: "done" }),
  ]);
  expect(flight).toEqual({ inProgress: 3, blocked: 1, review: 1, queued: 2 });
});

test("the quietest machine is the one seen longest ago, a never-seen one first", () => {
  const seen = machine({ name: "mac-mini", last_seen_at: "2026-11-21T12:00:00Z" });
  const older = machine({ name: "edge-box", last_seen_at: "2026-11-21T09:00:00Z" });
  const never = machine({ name: "new-box", last_seen_at: null });
  const revoked = machine({ name: "gone", last_seen_at: null, revoked_at: "2026-11-20T00:00:00Z" });

  expect(quietestMachine([seen, older])).toEqual({ name: "edge-box", lastSeenAt: "2026-11-21T09:00:00Z" });
  expect(quietestMachine([seen, never, older, revoked])).toEqual({ name: "new-box", lastSeenAt: null });
  expect(quietestMachine([revoked])).toBeNull();
});

test.each([
  ["a tool the session wants to run", "waiting", "Bash: rm -rf .cache", { tool: "Bash", verb: "wants to run", text: "rm -rf .cache", kicker: null }],
  ["a tool that failed", "error", "Bash: Exit code 1", { tool: "Bash", verb: "failed", text: "Exit code 1", kicker: null }],
  ["a tool in use", "working", "Edit: src/app.tsx", { tool: "Edit", verb: null, text: "src/app.tsx", kicker: null }],
  ["a bare tool name", "working", "Read", { tool: "Read", verb: null, text: "", kicker: null }],
  ["an MCP tool", "working", "mcp__docs__search: caching", { tool: "mcp__docs__search", verb: null, text: "caching", kicker: null }],
  ["a notification", "waiting", "Claude is waiting for your input", { tool: null, verb: null, text: "Claude is waiting for your input", kicker: "Notice" }],
  ["a closed session", "done", null, { tool: null, verb: null, text: "session closed", kicker: "Ended" }],
  ["a failed turn", "error", "rate_limit", { tool: null, verb: null, text: "rate_limit", kicker: "Failed" }],
  ["a prompt that merely starts like a tool", "working", "Note: the cache is cold", { tool: null, verb: null, text: "Note: the cache is cold", kicker: null }],
  ["a prose sentence about a tool", "working", "Read the docs first", { tool: null, verb: null, text: "Read the docs first", kicker: null }],
] as const)("the last message reads as %s", (_name, status, message, expected) => {
  expect(describeMessage(status, message)).toMatchObject(expected);
});

const CURRENT = { source: "current", message: "Bash: rm -rf x" };

test.each([
  ["working", "prompt", "Fix it", { source: "turn", turn: "prompt", message: "Fix it" }],
  ["idle", "finished", "Done.", { source: "turn", turn: "finished", message: "Done." }],
  ["done", "finished", "Done.", { source: "turn", turn: "finished", message: "Done." }],
  // A session that needs the human shows why, not an old turn.
  ["waiting", "finished", "Done.", CURRENT],
  ["error", "prompt", "Fix it", CURRENT],
] as const)("a %s session whose last turn is a %s shows %j", (status, kind, message, expected) => {
  const s = session({ status, last_message: "Bash: rm -rf x", last_turn_kind: kind, last_turn_message: message });
  expect(shownMessage(s)).toEqual(expected);
});

test("a session with no turn shows nothing, or its current message when asked to fall back", () => {
  const s = session({ status: "working", last_message: "Bash: ls", last_turn_kind: null, last_turn_message: null });
  expect(shownMessage(s)).toEqual({ source: "none" });
  expect(shownMessage(s, { fallbackToCurrent: true })).toEqual({ source: "current", message: "Bash: ls" });
});

test("a blank turn message counts as no turn", () => {
  const s = session({ status: "idle", last_turn_kind: "finished", last_turn_message: "  " });
  expect(shownMessage(s)).toEqual({ source: "none" });
});
