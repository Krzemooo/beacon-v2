import { ApiError } from "./api/client";
import { aiLine, databaseLine, machineCounts, machinesLine, workerLine } from "./systemStatus";
import { health, machine } from "./test/fakes";

const NOW = Date.parse("2026-11-21T12:00:00Z");
const at = (secondsBefore: number) => new Date(NOW - secondsBefore * 1000).toISOString();
const pending = { data: undefined, error: null };

test("the database is ok, unreachable on a 503, unknown on any other failure", () => {
  expect(databaseLine({ data: health(), error: null })).toEqual({ tone: "ok", text: "ok" });
  expect(databaseLine({ data: undefined, error: new ApiError(503, "HTTP 503") })).toEqual({
    tone: "bad",
    text: "unreachable",
  });
  expect(databaseLine({ data: undefined, error: new ApiError(502, "HTTP 502") }).text).toBe("unknown");
  expect(databaseLine(pending).text).toBe("checking");
});

test("the worker is ok while it beats, a warning once silent for a minute", () => {
  expect(workerLine({ data: health({ worker_seen_at: at(6) }), error: null }, NOW)).toEqual({
    tone: "ok",
    text: "6 s ago",
  });
  expect(workerLine({ data: health({ worker_seen_at: at(300) }), error: null }, NOW)).toEqual({
    tone: "warn",
    text: "5 min ago",
  });
  expect(workerLine({ data: health(), error: null }, NOW)).toEqual({ tone: "bad", text: "never seen" });
  expect(workerLine({ data: undefined, error: new Error("down") }, NOW).text).toBe("unknown");
});

test("machines count as reporting within the staleness threshold; revoked ones not at all", () => {
  const machines = [
    machine({ machine_id: "a", last_seen_at: at(60) }),
    machine({ machine_id: "b", last_seen_at: at(901) }),
    machine({ machine_id: "c", last_seen_at: null }),
    machine({ machine_id: "d", last_seen_at: at(10), revoked_at: at(5) }),
  ];
  expect(machineCounts(machines, 900, NOW)).toEqual({ reporting: 1, total: 3 });
  expect(machinesLine({ data: machines, error: null }, 900, NOW)).toMatchObject({
    tone: "warn",
    text: "1 / 3",
  });
  expect(machinesLine({ data: [machine({ last_seen_at: at(1) })], error: null }, 900, NOW).tone).toBe("ok");
  expect(machinesLine({ data: [], error: null }, 900, NOW).text).toBe("none");
});

test("the AI endpoint is off when not configured", () => {
  const ai = (reachable: boolean | null, configured = true) => ({
    data: { configured, reachable, models: [] },
    error: null,
  });
  expect(aiLine(ai(null, false))).toEqual({ tone: "unknown", text: "off" });
  expect(aiLine(ai(true)).text).toBe("reachable");
  expect(aiLine(ai(false))).toEqual({ tone: "bad", text: "unreachable" });
  expect(aiLine(ai(null)).text).toBe("unknown");
});
