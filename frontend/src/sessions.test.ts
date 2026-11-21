import { ago, sortSessions, upsertSession } from "./sessions";
import { session } from "./test/fakes";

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
