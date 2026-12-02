import { machineState } from "./machines";
import { machine } from "./test/fakes";

const NOW = Date.parse("2026-11-21T12:00:00Z");

test("a machine that reported within the limit is reporting", () => {
  const m = machine({ last_seen_at: "2026-11-21T11:50:00Z" });
  expect(machineState(m, 900, NOW)).toBe("reporting");
});

test("a machine silent for longer than the limit is stale", () => {
  const m = machine({ last_seen_at: "2026-11-21T11:40:00Z" });
  expect(machineState(m, 900, NOW)).toBe("stale");
});

test("a machine that never reported has no report yet", () => {
  expect(machineState(machine({ last_seen_at: null }), 900, NOW)).toBe("no report yet");
});

test("a revoked machine is revoked, however recently it reported", () => {
  const m = machine({ last_seen_at: "2026-11-21T11:59:00Z", revoked_at: "2026-11-21T11:59:30Z" });
  expect(machineState(m, 900, NOW)).toBe("revoked");
});
